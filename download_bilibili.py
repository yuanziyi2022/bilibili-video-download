import asyncio
import os
import subprocess
import tkinter as tk
from pathlib import Path
from tkinter import filedialog

import httpx
from bilibili_api import video, Credential
from bilibili_api.exceptions import ApiException

from login import get_credential, CREDENTIAL_FILE


async def download_file(url: str, dest: Path, retries: int = 3) -> bool:
    """
    下载文件，支持自动重试。
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Referer": "https://www.bilibili.com/",
        "Origin": "https://www.bilibili.com",
    }
    timeout = httpx.Timeout(10.0, read=60.0)
    
    for attempt in range(1, retries + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                async with client.stream("GET", url, headers=headers) as resp:
                    resp.raise_for_status()
                    total = int(resp.headers.get("content-length", 0))
                    with open(dest, "wb") as f:
                        downloaded = 0
                        async for chunk in resp.aiter_bytes(chunk_size=8192):
                            f.write(chunk)
                            downloaded += len(chunk)
                            if total > 0:
                                percent = (downloaded / total) * 100
                                print(f"\r下载进度: {percent:.1f}%", end="")
                    print()
                    return True
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.NetworkError) as e:
            print(f"[警告] 下载失败 (尝试 {attempt}/{retries}): {e}")
            if attempt < retries:
                await asyncio.sleep(2)
            else:
                print(f"[错误] 所有重试均失败: {e}")
                return False
        except Exception as e:
            print(f"[错误] 下载时发生未知错误: {e}")
            return False
    return False


def display_streams(streams, stream_type="视频"):
    """展示流列表并让用户选择，返回选择的索引"""
    if not streams:
        print(f"没有可用的{stream_type}流。")
        return None

    print(f"\n可用的{stream_type}流：")
    for idx, s in enumerate(streams):
        desc = ""
        if stream_type == "视频":
            width = s.get("width", 0)
            height = s.get("height", 0)
            codecs = s.get("codecs", "")
            frame_rate = s.get("frame_rate", "")
            desc = f"{width}x{height}, 编码: {codecs}, 帧率: {frame_rate}"
        else:  # 音频
            codecs = s.get("codecs", "")
            sample_rate = s.get("sample_rate") or s.get("samplerate", "")
            bitrate = s.get("bandwidth", 0)
            desc = f"编码: {codecs}, 采样率: {sample_rate}Hz, 码率: {bitrate//1000}kbps"
            if "flac" in codecs.lower():
                desc += " [无损]"
        print(f"[{idx}] {desc}")

    if len(streams) == 1:
        print("只有一个流，自动选择。")
        return 0

    while True:
        try:
            choice = input(f"请选择{stream_type}流的序号 (0-{len(streams)-1}): ").strip()
            idx = int(choice)
            if 0 <= idx < len(streams):
                return idx
            else:
                print(f"请输入 0 到 {len(streams)-1} 之间的数字。")
        except ValueError:
            print("请输入有效的数字。")


def select_directory() -> Path:
    """弹出文件夹选择对话框"""
    root = tk.Tk()
    root.withdraw()
    root.attributes('-topmost', True)
    dir_path = filedialog.askdirectory(title="选择视频保存目录")
    root.destroy()
    if dir_path:
        return Path(dir_path).resolve()
    else:
        return Path.cwd()


async def download_video(bvid: str, credential: Credential, output_dir: Path):
    print(f"\n正在获取视频信息: {bvid}")
    v = video.Video(bvid=bvid, credential=credential)

    try:
        info = await v.get_info()
        title = info.get("title", bvid)
        safe_title = "".join(c for c in title if c.isalnum() or c in " -_").strip()
        print(f"视频标题: {title}")

        pages = info.get("pages", [])
        if not pages:
            print("未找到视频分页信息。")
            return
        cid = pages[0].get("cid")
        if not cid:
            print("无法获取视频 cid。")
            return
        print(f"使用 cid: {cid}")

        download_info = await v.get_download_url(cid=cid)
        dash = download_info.get("dash", {})
        video_list = dash.get("video", [])
        audio_list = dash.get("audio", [])

        if not video_list or not audio_list:
            print("未找到可用的音视频流，可能需登录或会员。")
            return

        # 选择视频流
        video_idx = display_streams(video_list, "视频")
        if video_idx is None:
            return
        video_stream = video_list[video_idx]
        video_url = video_stream.get("baseUrl")
        if not video_url:
            print("视频流缺少下载链接。")
            return

        # 选择音频流（用户首选）
        audio_idx = display_streams(audio_list, "音频")
        if audio_idx is None:
            return

        # 构建音频候选列表：首选 + 其他（按原顺序）
        audio_candidates = [audio_list[audio_idx]] + [s for i, s in enumerate(audio_list) if i != audio_idx]

        temp_dir = Path("./temp_download")
        temp_dir.mkdir(exist_ok=True)
        video_file = temp_dir / f"{safe_title}_video.mp4"
        audio_file = temp_dir / f"{safe_title}_audio.m4a"
        output_file = output_dir / f"{safe_title}.mp4"
        output_dir.mkdir(parents=True, exist_ok=True)

        print(f"\n开始下载视频...")
        if not await download_file(video_url, video_file):
            return

        # 尝试下载音频流，依次尝试候选列表
        audio_downloaded = False
        for idx, audio_stream in enumerate(audio_candidates):
            audio_url = audio_stream.get("baseUrl")
            if not audio_url:
                continue
            print(f"\n尝试音频流 {idx+1}/{len(audio_candidates)} (码率: {audio_stream.get('bandwidth', 0)//1000}kbps)")
            if await download_file(audio_url, audio_file):
                audio_downloaded = True
                break
            else:
                # 删除可能产生的空文件
                if audio_file.exists():
                    audio_file.unlink()
                print(f"音频流 {idx+1} 下载失败，尝试下一个...")

        if not audio_downloaded:
            print("[错误] 所有音频流均下载失败，请检查网络。")
            # 清理视频临时文件
            if video_file.exists():
                video_file.unlink()
            return

        print("\n正在使用 ffmpeg 合并音视频...")
        try:
            cmd = [
                "ffmpeg",
                "-i", str(video_file),
                "-i", str(audio_file),
                "-c", "copy",
                "-y",
                str(output_file)
            ]
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8"
            )
            if result.returncode != 0:
                print(f"ffmpeg 合并失败: {result.stderr}")
                return
            print(f"合并成功！文件已保存为: {output_file.absolute()}")
        except FileNotFoundError:
            print("错误: 未找到 ffmpeg，请确保已安装并添加到系统 PATH。")
            return
        except Exception as e:
            print(f"合并时出错: {e}")
            return

        try:
            video_file.unlink()
            audio_file.unlink()
            temp_dir.rmdir()
            print("临时文件已清理。")
        except:
            pass

    except ApiException as e:
        print(f"API 请求失败: {e}")
    except Exception as e:
        print(f"发生未知错误: {e}")


async def main():
    print("\n=== B站视频下载器 ===\n")
    print(f"[调试] 当前工作目录: {os.getcwd()}")
    print(f"[调试] 凭证文件路径: {CREDENTIAL_FILE}")
    print(f"[调试] 文件是否存在: {os.path.exists(CREDENTIAL_FILE)}")

    try:
        credential = await get_credential()
    except Exception as e:
        print(f"获取凭证失败: {e}")
        return

    output_dir = select_directory()
    print(f"使用输出目录: {output_dir}")

    bvid = input("\n请输入视频的 BV 号（例如 BV1uv411q7Mv）: ").strip()
    if not bvid:
        print("未输入 BV 号，程序退出。")
        return

    await download_video(bvid, credential, output_dir)


if __name__ == "__main__":
    asyncio.run(main())
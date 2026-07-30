# ============================================================
# B站视频下载模块
# ============================================================

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import httpx
from bilibili_api import video, Credential
from bilibili_api.exceptions import ApiException

# 导入日志工具
try:
    from utils import log_to_file
except ImportError:
    def log_to_file(module, msg):
        pass


def log(msg: str):
    """日志输出（同时输出到控制台和文件）"""
    print(msg)
    sys.stdout.flush()
    log_to_file("DOWNLOADER", msg)


# ---------- ffmpeg 校验 ----------
def check_ffmpeg():
    import shutil as shutil_check
    if shutil_check.which("ffmpeg") is None:
        log("[错误] ffmpeg 未找到")
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "错误",
            "未找到 ffmpeg，请确认其已添加进入环境变量，\n或放置在与该程序相同目录下。"
        )
        root.destroy()
        return False
    log("[校验] ffmpeg 可用")
    return True


# ---------- 字幕处理 ----------
def convert_json_to_srt(json_data: dict) -> str:
    body = json_data.get('body', [])
    if not body:
        return ""
    srt_lines = []
    for i, item in enumerate(body, 1):
        start = item.get('from')
        end = item.get('to')
        content = item.get('content', '').strip()
        if start is None or end is None or not content:
            continue
        start_time = _format_time_srt(start)
        end_time = _format_time_srt(end)
        srt_lines.append(f"{i}\n{start_time} --> {end_time}\n{content}\n")
    return "\n".join(srt_lines)


def _format_time_srt(seconds: float) -> str:
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int((seconds % 1) * 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


async def download_subtitle(bvid: str, credential: Credential, output_dir: Path, cid: int = None) -> Path | None:
    """
    下载视频的字幕，保存为 .srt 文件，返回文件路径；若无字幕则返回 None
    """
    log(f"[字幕] 开始获取字幕...")
    try:
        v = video.Video(bvid=bvid, credential=credential)
        info = await v.get_info()
        # 获取字幕数据（需要传入 aid 或 cid）
        # 注意：get_subtitle 需要传入视频的 aid，而不是整个 info 字典
        aid = info.get('aid')
        if not aid:
            log("[字幕] 无法获取视频 aid")
            return None
        
        # 如果传入了 cid，优先使用 cid 获取字幕
        if cid:
            subtitles = await v.get_subtitle(cid=cid)
        else:
            subtitles = await v.get_subtitle(aid=aid)
        
        if not subtitles:
            log("[字幕] 该视频无字幕")
            return None

        # 优先选择中文字幕
        selected_sub = None
        for sub in subtitles:
            lang = sub.get('lan', '') or sub.get('lang', '')
            # 优先选择人工字幕或 AI 中文字幕
            if 'zh' in lang.lower() and not selected_sub:
                selected_sub = sub
                # 如果有 ai-zh（AI生成）但没有人工中文，继续遍历找更好的
                if sub.get('type') == 0:  # 人工字幕
                    break
        if not selected_sub:
            # 如果没有中文，取第一个
            selected_sub = subtitles[0]
            log(f"[字幕] 未找到中文字幕，选择第一个字幕 (语言: {selected_sub.get('lan', '未知')})")

        subtitle_url = selected_sub.get('subtitle_url')
        if not subtitle_url:
            log("[字幕] 字幕 URL 无效")
            return None

        # 下载字幕 JSON 数据
        async with httpx.AsyncClient() as client:
            resp = await client.get(subtitle_url)
            resp.raise_for_status()
            subtitle_data = resp.json()

        srt_content = convert_json_to_srt(subtitle_data)
        if not srt_content:
            log("[字幕] 转换失败，内容为空")
            return None

        srt_filename = f"{bvid}.srt"
        srt_path = output_dir / srt_filename
        with open(srt_path, 'w', encoding='utf-8') as f:
            f.write(srt_content)

        log(f"[字幕] 字幕已保存: {srt_path}")
        return srt_path

    except Exception as e:
        log(f"[字幕] 下载失败: {e}")
        return None


# ---------- 下载辅助函数 ----------
async def download_file_parallel(
    url: str,
    dest: Path,
    num_chunks: int = 6,
    max_workers: int = 3,
) -> bool:
    log(f"[下载] 开始分块并行下载: {dest.name}")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Referer": "https://www.bilibili.com/",
        "Origin": "https://www.bilibili.com",
    }

    # 获取文件大小
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=10.0)) as client:
            head_resp = await client.head(url, headers=headers)
            head_resp.raise_for_status()
            total_size = int(head_resp.headers.get("content-length", 0))
            if total_size == 0:
                log("[警告] 文件大小为 0，降级为普通下载")
                return await download_file_single(url, dest)
            if total_size < 10 * 1024 * 1024:
                log(f"[信息] 文件小于 10MB，使用单线程下载")
                return await download_file_single(url, dest)
    except Exception as e:
        log(f"[警告] HEAD 请求失败: {e}，降级为普通下载")
        return await download_file_single(url, dest)

    log(f"[信息] 文件大小: {total_size / (1024**2):.2f} MB，分 {num_chunks} 块并发下载")

    # 创建空文件
    try:
        with open(dest, "wb") as f:
            f.truncate(total_size)
    except Exception as e:
        log(f"[错误] 创建文件失败: {e}")
        return False

    chunk_size = total_size // num_chunks
    chunks = []
    for i in range(num_chunks):
        start = i * chunk_size
        end = start + chunk_size - 1 if i < num_chunks - 1 else total_size - 1
        chunks.append((start, end))

    semaphore = asyncio.Semaphore(max_workers)
    downloaded = 0
    lock = asyncio.Lock()
    last_logged_percent = -1

    async def download_chunk(chunk_id, start, end):
        nonlocal downloaded, last_logged_percent
        async with semaphore:
            range_headers = headers.copy()
            range_headers["Range"] = f"bytes={start}-{end}"
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
                    async with client.stream("GET", url, headers=range_headers) as resp:
                        resp.raise_for_status()
                        with open(dest, "r+b") as f:
                            f.seek(start)
                            async for data in resp.aiter_bytes(chunk_size=65536):
                                f.write(data)
                async with lock:
                    downloaded += (end - start + 1)
                    progress = downloaded / total_size * 100
                    # 每 5% 输出一次
                    if int(progress) // 5 > last_logged_percent // 5:
                        last_logged_percent = int(progress)
                        log(f"[进度] 总体下载: {int(progress)}%")
                return True
            except Exception as e:
                log(f"[分块 {chunk_id}] 下载失败: {e}")
                return False

    tasks = [download_chunk(i, s, e) for i, (s, e) in enumerate(chunks)]
    results = await asyncio.gather(*tasks)

    if all(results):
        log("[成功] 所有分块下载完成")
        return True
    else:
        log("[错误] 部分分块失败，降级为单线程重试...")
        if dest.exists():
            dest.unlink()
        return await download_file_single(url, dest)


async def download_file_single(url: str, dest: Path) -> bool:
    log(f"[下载] 开始单线程下载: {dest.name}")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Referer": "https://www.bilibili.com/",
        "Origin": "https://www.bilibili.com",
    }

    max_retries = 2
    last_logged_percent = -1
    for attempt in range(1, max_retries + 1):
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0)) as client:
                async with client.stream("GET", url, headers=headers) as resp:
                    resp.raise_for_status()
                    total = int(resp.headers.get("content-length", 0))
                    with open(dest, "wb") as f:
                        downloaded = 0
                        async for chunk in resp.aiter_bytes(chunk_size=8192):
                            f.write(chunk)
                            downloaded += len(chunk)
                            if total > 0:
                                percent = int((downloaded / total) * 100)
                                # 每 5% 且百分比变化时才输出
                                if percent % 5 == 0 and percent != last_logged_percent:
                                    last_logged_percent = percent
                                    log(f"[进度] 单线程下载: {percent}%")
                    log("[成功] 单线程下载完成")
                    return True
        except Exception as e:
            log(f"[错误] 单线程下载尝试 {attempt}/{max_retries} 失败: {e}")
            if attempt < max_retries:
                await asyncio.sleep(2)
    return False


# ---------- 主下载函数 ----------
async def download_video(
    bvid: str,
    credential: Credential,
    output_dir: Path,
    video_idx: int = None,
    audio_idx: int = None,
    mode: str = "both",
    download_sub: bool = True,
):
    log(f"========== 开始处理视频 BV号: {bvid}，模式: {mode} ==========")
    v = video.Video(bvid=bvid, credential=credential)

    try:
        log("[步骤] 获取视频基本信息...")
        info = await v.get_info()
        title = info.get("title", bvid)
        safe_title = "".join(c for c in title if c.isalnum() or c in " -_").strip()
        log(f"[信息] 视频标题: {title}")

        log("[步骤] 获取视频分页信息...")
        pages = info.get("pages", [])
        if not pages:
            log("[错误] 未找到视频分页信息。")
            return
        cid = pages[0].get("cid")
        if not cid:
            log("[错误] 无法获取视频 cid。")
            return
        log(f"[信息] 使用 cid: {cid}")

        log("[步骤] 获取音视频下载链接...")
        download_info = await v.get_download_url(cid=cid)
        dash = download_info.get("dash", {})
        video_list = dash.get("video", [])
        audio_list = dash.get("audio", [])

        if not video_list or not audio_list:
            log("[错误] 未找到可用的音视频流，可能需登录或会员。")
            return

        # ---- 选择视频流 ----
        if video_idx is not None:
            if video_idx < 0 or video_idx >= len(video_list):
                log(f"[错误] 视频流索引 {video_idx} 超出范围")
                return
            video_stream = video_list[video_idx]
            video_url = video_stream.get("baseUrl")
            if not video_url:
                log("[错误] 视频流缺少下载链接。")
                return
            log(f"[信息] 使用视频流索引 {video_idx}")
        else:
            video_stream = video_list[0]
            video_url = video_stream.get("baseUrl")
            log("[信息] 自动选择最高画质")

        # ---- 选择音频流 ----
        if audio_idx is not None:
            if audio_idx < 0 or audio_idx >= len(audio_list):
                log(f"[错误] 音频流索引 {audio_idx} 超出范围")
                return
            audio_stream = audio_list[audio_idx]
            audio_url = audio_stream.get("baseUrl")
            if not audio_url:
                log("[错误] 音频流缺少下载链接。")
                return
            log(f"[信息] 使用音频流索引 {audio_idx}")
        else:
            audio_stream = audio_list[0]
            audio_url = audio_stream.get("baseUrl")
            log("[信息] 自动选择最高音质")

        # ---- 准备临时文件 ----
        log("[步骤] 创建临时目录...")
        temp_dir = Path("./temp_download")
        temp_dir.mkdir(exist_ok=True)

        video_file = temp_dir / f"{safe_title}_video.mp4"
        audio_file = temp_dir / f"{safe_title}_audio.m4a"

        if mode == "audio":
            output_file = output_dir / f"{safe_title}.m4a"
        else:
            output_file = output_dir / f"{safe_title}.mp4"

        output_dir.mkdir(parents=True, exist_ok=True)
        log(f"[信息] 临时文件: {video_file}, {audio_file}")
        log(f"[信息] 最终输出: {output_file}")

        # ---- 下载 ----
        video_ok = False
        audio_ok = False

        if mode in ("video", "both"):
            log("[步骤] 开始下载视频...")
            video_ok = await download_file_parallel(video_url, video_file, num_chunks=6, max_workers=3)
            if not video_ok:
                log("[错误] 视频下载失败")
                return

        if mode in ("audio", "both"):
            log("[步骤] 开始下载音频...")
            audio_ok = await download_file_parallel(audio_url, audio_file, num_chunks=4, max_workers=2)
            if not audio_ok:
                log("[错误] 音频下载失败")
                if video_file.exists():
                    video_file.unlink()
                return

        # ---- 字幕 ----
        srt_path = None
        if download_sub and mode != "audio":
            log("[步骤] 尝试下载字幕...")
            srt_path = await download_subtitle(bvid, credential, output_dir, cid=cid)
            if srt_path:
                log(f"[字幕] 字幕文件已下载: {srt_path}")
            else:
                log("[字幕] 该视频无可用字幕或下载失败")

        # ---- 处理输出 ----
        if mode == "audio":
            if audio_ok and audio_file.exists():
                shutil.move(str(audio_file), str(output_file))
                log(f"[成功] 音频文件已保存至: {output_file.absolute()}")
            else:
                log("[错误] 音频文件不存在或下载失败")
                return
        elif mode == "video":
            if video_ok and video_file.exists():
                shutil.move(str(video_file), str(output_file))
                log(f"[成功] 视频文件已保存至: {output_file.absolute()}")
            else:
                log("[错误] 视频文件不存在或下载失败")
                return
        else:  # both
            if not video_ok or not audio_ok:
                log("[错误] 缺少音视频文件，无法合并")
                return

            log("[步骤] 开始合并音视频 (使用 ffmpeg)...")
            cmd = [
                "ffmpeg",
                "-i", str(video_file),
                "-i", str(audio_file),
                "-c", "copy",
                "-y",
                str(output_file)
            ]
            if srt_path and srt_path.exists():
                cmd.insert(-1, "-i")
                cmd.insert(-1, str(srt_path))
                cmd.insert(-1, "-c:s")
                cmd.insert(-1, "mov_text")
                log("[字幕] 将字幕作为独立轨道嵌入（软字幕）")

            try:
                result = subprocess.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8"
                )
                if result.returncode != 0:
                    log(f"[错误] ffmpeg 合并失败: {result.stderr}")
                    return
                log(f"[成功] 合并完成！文件已保存至: {output_file.absolute()}")
            except FileNotFoundError:
                log("[错误] 未找到 ffmpeg，请确保已安装并添加到系统 PATH。")
                return
            except Exception as e:
                log(f"[错误] 合并时出错: {e}")
                return

        # ---- 清理 ----
        log("[步骤] 清理临时文件...")
        try:
            if video_file.exists():
                video_file.unlink()
            if audio_file.exists():
                audio_file.unlink()
            if temp_dir.exists() and not any(temp_dir.iterdir()):
                temp_dir.rmdir()
            log("[信息] 临时文件已清理。")
        except Exception as e:
            log(f"[警告] 清理临时文件时出现错误: {e}")

        log("[完成] 视频处理全部完成！")

    except ApiException as e:
        log(f"[API错误] {e}")
    except Exception as e:
        log(f"[未知错误] {e}")


# ---------- 命令行入口 ----------
async def main():
    from login import get_credential
    credential = await get_credential()
    bvid = input("请输入 BV 号: ").strip()
    if not bvid:
        return
    output_dir = Path("./downloads")
    await download_video(bvid, credential, output_dir, download_sub=True)


if __name__ == "__main__":
    asyncio.run(main())
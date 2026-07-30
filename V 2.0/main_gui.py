import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext
from pathlib import Path
import threading
import asyncio
import os
import sys
import json
import re
from datetime import datetime
import shutil
import atexit
import httpx
from PIL import Image, ImageTk
from fake_useragent import UserAgent
from io import BytesIO

from login import get_credential, CREDENTIAL_FILE
from downloader import download_video
from searcher import search_up_videos_with_callback, _search_uid, load_cache
from cache_manager import delete_cache
from page_fetcher import PageFetcher
from utils import set_debug_mode, init_log_file, close_log_file, log_to_file
from bilibili_api import video, Credential

# 常量
DEFAULT_BVID = ""


class StdoutRedirector:
    def __init__(self, text_widget, progress_video_cb=None, progress_audio_cb=None):
        self.text_widget = text_widget
        self.progress_video_cb = progress_video_cb
        self.progress_audio_cb = progress_audio_cb
        try:
            self._root = text_widget.winfo_toplevel()
        except:
            self._root = None

    def write(self, message):

        def _insert():
            try:
                self.text_widget.config(state='normal')
                self.text_widget.insert(tk.END, message.rstrip('\n') + "\n")
                self.text_widget.see(tk.END)
                self.text_widget.config(state='disabled')
            except:
                pass

        if threading.current_thread() is threading.main_thread():
            _insert()
        else:
            if self._root:
                self._root.after(0, _insert)
            else:
                _insert()

    def flush(self):
        pass


class VideoSelectorWindow:
    def __init__(self, parent, fetcher, credential, callback, total_pages, total_count, uid, current_page=1, log_callback=None):
        self.parent = parent
        self.fetcher = fetcher
        self.credential = credential
        self.callback = callback
        self.selected_bvids = []
        self.total_pages = total_pages
        self.total_count = total_count
        self.uid = uid
        self.current_page = current_page
        self.log_callback = log_callback

        self.window = tk.Toplevel(parent)
        self.window.title("选择要下载的视频（单击标题预览封面）")
        self.window.geometry("800x650")
        self.window.transient(parent)
        self.window.grab_set()
        self.row_vars = []
        self.inner_frame = None
        self.create_widgets()
        self.window.protocol("WM_DELETE_WINDOW", self.on_close)

    def create_widgets(self):
        frame = ttk.Frame(self.window, padding="10")
        frame.pack(fill=tk.BOTH, expand=True)

        header_frame = ttk.Frame(frame)
        header_frame.pack(fill=tk.X, pady=(0, 5))
        ttk.Label(header_frame, text="选择", width=6).pack(side=tk.LEFT)
        ttk.Label(header_frame, text="标题（单击预览封面）", width=50, anchor=tk.W).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(header_frame, text="BV号", width=15).pack(side=tk.LEFT)
        ttk.Label(header_frame, text="发布时间", width=18).pack(side=tk.LEFT)

        list_frame = ttk.Frame(frame)
        list_frame.pack(fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(list_frame, highlightthickness=0)
        scrollbar = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=canvas.yview)
        self.inner_frame = ttk.Frame(canvas)
        self.inner_frame.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=self.inner_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        def _on_mousewheel(event):
            canvas.yview_scroll(int(-1*(event.delta/120)), "units")
        canvas.bind_all("<MouseWheel>", _on_mousewheel)
        canvas.bind_all("<Button-4>", lambda e: canvas.yview_scroll(-1, "units"))
        canvas.bind_all("<Button-5>", lambda e: canvas.yview_scroll(1, "units"))

        pager_frame = ttk.Frame(frame)
        pager_frame.pack(fill=tk.X, pady=10)
        ttk.Label(pager_frame, text=f"共 {self.total_pages} 页 / {self.total_count} 个视频").pack(side=tk.LEFT, padx=5)
        self.prev_btn = ttk.Button(pager_frame, text="上一页", command=self.prev_page, state=tk.DISABLED if self.current_page <= 1 else tk.NORMAL)
        self.prev_btn.pack(side=tk.LEFT, padx=5)
        self.page_label = ttk.Label(pager_frame, text=f"第 {self.current_page} 页")
        self.page_label.pack(side=tk.LEFT, padx=5)
        self.next_btn = ttk.Button(pager_frame, text="下一页", command=self.next_page, state=tk.DISABLED if self.current_page >= self.total_pages else tk.NORMAL)
        self.next_btn.pack(side=tk.LEFT, padx=5)
        ttk.Label(pager_frame, text="跳至第").pack(side=tk.LEFT, padx=(10, 0))
        self.jump_entry = ttk.Entry(pager_frame, width=6)
        self.jump_entry.pack(side=tk.LEFT, padx=2)
        ttk.Label(pager_frame, text="页").pack(side=tk.LEFT, padx=2)
        self.jump_btn = ttk.Button(pager_frame, text="跳转", command=self.jump_to_page)
        self.jump_btn.pack(side=tk.LEFT, padx=5)

        btn_frame = ttk.Frame(frame)
        btn_frame.pack(fill=tk.X, pady=5)
        ttk.Button(btn_frame, text="全选", command=self.select_all).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="取消全选", command=self.deselect_all).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="确定下载选中", command=self.confirm).pack(side=tk.RIGHT, padx=5)
        ttk.Button(btn_frame, text="取消", command=self.on_close).pack(side=tk.RIGHT, padx=5)

        self.populate_page(self.current_page)

    def populate_page(self, page):
        for widget in self.inner_frame.winfo_children():
            widget.destroy()
        self.row_vars.clear()
        try:
            videos = self.fetcher.fetch_page(page)
        except Exception as e:
            messagebox.showerror("错误", f"获取第 {page} 页失败: {e}")
            return
        for idx, video in enumerate(videos):
            var = tk.BooleanVar(value=False)
            self.row_vars.append(var)
            row_frame = ttk.Frame(self.inner_frame)
            row_frame.pack(fill=tk.X, pady=2)
            ttk.Checkbutton(row_frame, variable=var).pack(side=tk.LEFT, padx=5)
            title_label = ttk.Label(row_frame, text=video['title'], anchor=tk.W, foreground="blue", cursor="hand2")
            title_label.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
            title_label.bind("<Button-1>", lambda e, bvid=video['bvid']: self.show_cover(bvid))
            title_label.bind("<Double-Button-1>", lambda e, v=var: v.set(not v.get()))
            ttk.Label(row_frame, text=video['bvid'], width=15).pack(side=tk.LEFT, padx=5)
            pubdate = datetime.fromtimestamp(video['pubdate']).strftime("%Y-%m-%d %H:%M")
            ttk.Label(row_frame, text=pubdate, width=18).pack(side=tk.LEFT, padx=5)
        self.current_page = page
        self.page_label.config(text=f"第 {page} 页")
        self.prev_btn.config(state=tk.DISABLED if page <= 1 else tk.NORMAL)
        self.next_btn.config(state=tk.DISABLED if page >= self.total_pages else tk.NORMAL)
        self.jump_entry.delete(0, tk.END)

    def prev_page(self):
        if self.current_page > 1:
            self.populate_page(self.current_page - 1)

    def next_page(self):
        if self.current_page < self.total_pages:
            self.populate_page(self.current_page + 1)

    def jump_to_page(self):
        try:
            page = int(self.jump_entry.get().strip())
        except ValueError:
            messagebox.showerror("错误", "请输入有效页码")
            return
        if page < 1 or page > self.total_pages:
            messagebox.showerror("错误", f"页码必须在 1 到 {self.total_pages} 之间")
            return
        self.populate_page(page)

    def select_all(self):
        for var in self.row_vars:
            var.set(True)

    def deselect_all(self):
        for var in self.row_vars:
            var.set(False)

    def confirm(self):
        self.selected_bvids = []
        for idx, var in enumerate(self.row_vars):
            if var.get():
                videos = self.fetcher.get_current_page_videos()
                if idx < len(videos):
                    self.selected_bvids.append(videos[idx]['bvid'])
        if not self.selected_bvids:
            messagebox.showwarning("提示", "请至少选择一个视频")
            return
        if self.log_callback:
            delete_cache(self.uid, log_callback=self.log_callback)
        else:
            delete_cache(self.uid)
        self.window.destroy()
        self.callback(self.selected_bvids)

    def on_close(self):
        if self.log_callback:
            delete_cache(self.uid, log_callback=self.log_callback)
        else:
            delete_cache(self.uid)
        self.window.destroy()
        self.callback([])

    def show_cover(self, bvid):
        cover_win = tk.Toplevel(self.window)
        cover_win.title(f"封面 - {bvid}")
        cover_win.geometry("400x300")
        cover_win.transient(self.window)
        cover_win.grab_set()
        label = ttk.Label(cover_win, text="加载中...")
        label.pack(expand=True)

        def fetch_cover():
            try:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                v = video.Video(bvid=bvid, credential=self.credential)
                info = loop.run_until_complete(v.get_info())
                pic_url = info.get("pic", "")
                loop.close()
                if not pic_url:
                    self.window.after(0, lambda: label.config(text="该视频无封面"))
                    return
                with httpx.Client(timeout=10.0) as client:
                    resp = client.get(pic_url)
                    resp.raise_for_status()
                    img_data = resp.content
                img = Image.open(BytesIO(img_data))
                img.thumbnail((380, 280), Image.LANCZOS)
                photo = ImageTk.PhotoImage(img)
                self.window.after(0, lambda: self.update_cover_window(cover_win, label, photo))
            except Exception as e:
                self.window.after(0, lambda: label.config(text=f"获取失败: {e}"))
        threading.Thread(target=fetch_cover, daemon=True).start()

    def update_cover_window(self, win, label, photo):
        label.config(image=photo, text="")
        label.image = photo


class BilibiliDownloaderGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("B站视频下载器")
        self.root.geometry("1000x850")
        self.root.resizable(True, True)

        self.output_dir = tk.StringVar(value=os.path.join(os.path.expanduser("~"), "Desktop"))
        self.bvid = tk.StringVar(value=DEFAULT_BVID)
        self.mode = tk.StringVar(value="both")
        self.credential = None
        self.is_downloading = False
        self.video_streams = []
        self.audio_streams = []
        self.cover_image = None

        self.video_progress = tk.StringVar(value="等待中")
        self.audio_progress = tk.StringVar(value="等待中")
        self.status_var = tk.StringVar(value="就绪")

        self.selected_bvids = []
        self._fetcher = None
        self._last_uid = None

        self.create_widgets()
        self.root.after(100, self.load_credential)
        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)

    def create_widgets(self):
        main_frame = ttk.Frame(self.root, padding="10")
        main_frame.pack(fill=tk.BOTH, expand=True)

        row1 = ttk.Frame(main_frame)
        row1.pack(fill=tk.X, pady=5)
        ttk.Label(row1, text="BV号 / UP主：").pack(side=tk.LEFT)
        self.bvid_entry = ttk.Entry(row1, textvariable=self.bvid, width=50)
        self.bvid_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)

        row2 = ttk.Frame(main_frame)
        row2.pack(fill=tk.X, pady=5)
        ttk.Label(row2, text="输出目录：").pack(side=tk.LEFT)
        self.dir_label = ttk.Label(row2, textvariable=self.output_dir, relief=tk.SUNKEN, anchor=tk.W)
        self.dir_label.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        ttk.Button(row2, text="选择目录", command=self.select_dir).pack(side=tk.RIGHT)

        info_frame = ttk.Frame(main_frame)
        info_frame.pack(fill=tk.X, pady=10)

        self.cover_frame = tk.Frame(info_frame, width=300, height=200, relief=tk.SUNKEN, bd=2, bg='#f0f0f0')
        self.cover_frame.pack(side=tk.LEFT, padx=5)
        self.cover_frame.pack_propagate(False)
        self.cover_label = tk.Label(self.cover_frame, text="封面预览", bg='#f0f0f0', anchor='center')
        self.cover_label.pack(fill=tk.BOTH, expand=True)

        title_frame = ttk.Frame(info_frame)
        title_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=10)
        ttk.Label(title_frame, text="视频标题：").pack(anchor=tk.W)
        self.title_label = ttk.Label(title_frame, text="", wraplength=400, justify=tk.LEFT, font=("Microsoft YaHei", 10))
        self.title_label.pack(anchor=tk.W, fill=tk.X, pady=5)

        row4 = ttk.Frame(main_frame)
        row4.pack(fill=tk.X, pady=5)
        ttk.Label(row4, text="下载模式：").pack(side=tk.LEFT)
        ttk.Radiobutton(row4, text="音视频", variable=self.mode, value="both").pack(side=tk.LEFT, padx=5)
        ttk.Radiobutton(row4, text="仅视频", variable=self.mode, value="video").pack(side=tk.LEFT, padx=5)
        ttk.Radiobutton(row4, text="仅音频", variable=self.mode, value="audio").pack(side=tk.LEFT, padx=5)

        row5 = ttk.Frame(main_frame)
        row5.pack(fill=tk.X, pady=5)
        ttk.Label(row5, text="视频流：").pack(side=tk.LEFT)
        self.video_combo = ttk.Combobox(row5, state="readonly", width=40)
        self.video_combo.pack(side=tk.LEFT, padx=5)
        ttk.Label(row5, text="音频流：").pack(side=tk.LEFT, padx=(20, 0))
        self.audio_combo = ttk.Combobox(row5, state="readonly", width=40)
        self.audio_combo.pack(side=tk.LEFT, padx=5)

        row6 = ttk.Frame(main_frame)
        row6.pack(fill=tk.X, pady=10)
        self.get_info_btn = ttk.Button(row6, text="获取视频信息 / 搜索UP主", command=self.get_video_info_or_search)
        self.get_info_btn.pack(side=tk.LEFT, padx=5)
        self.download_btn = ttk.Button(row6, text="开始下载", command=self.start_download, state=tk.DISABLED)
        self.download_btn.pack(side=tk.LEFT, padx=5)
        ttk.Button(row6, text="退出", command=self.root.quit).pack(side=tk.RIGHT, padx=5)


        self.log_text = scrolledtext.ScrolledText(
            main_frame, height=15, state='disabled', wrap=tk.WORD,
            font=("Consolas", 10)
        )
        self.log_text.pack(fill=tk.BOTH, expand=True, pady=5)

        ttk.Label(main_frame, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W).pack(fill=tk.X)

    def log(self, msg):
        """线程安全日志输出"""
        def _insert():
            try:
                self.log_text.config(state='normal')
                self.log_text.insert(tk.END, msg + "\n")
                self.log_text.see(tk.END)
                self.log_text.config(state='disabled')
            except:
                pass
        if threading.current_thread() is threading.main_thread():
            _insert()
        else:
            self.root.after(0, _insert)

    def load_credential(self):
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self.credential = loop.run_until_complete(get_credential())
            self.log("凭证加载成功")
            self.status_var.set("凭证已加载")
        except Exception as e:
            self.log(f"凭证加载失败: {e}")
            self.status_var.set("凭证无效，请重启程序")
            self.credential = None

    async def refresh_credential(self):
        self.log("尝试重新登录...")
        try:
            new_cred = await get_credential()
            self.credential = new_cred
            self.log("重新登录成功")
            self.status_var.set("凭证已刷新")
            return True
        except Exception as e:
            self.log(f"重新登录失败: {e}")
            self.status_var.set("凭证刷新失败")
            return False

    def select_dir(self):
        dir_path = filedialog.askdirectory(title="选择视频保存目录")
        if dir_path:
            self.output_dir.set(dir_path)

    def get_video_info_or_search(self):
        input_text = self.bvid.get().strip()
        if not input_text:
            messagebox.showerror("错误", "请输入BV号或UP主昵称/UID")
            return
        if not self.credential:
            messagebox.showerror("错误", "凭证未加载")
            return

        if input_text.upper().startswith("BV"):
            self.get_single_video_info(input_text)
        else:
            self.search_up_videos(input_text)

    def get_single_video_info(self, bvid):
        self.log(f"开始获取视频信息: {bvid}")
        self.status_var.set("获取视频信息...")
        self.get_info_btn.config(state=tk.DISABLED)
        self.download_btn.config(state=tk.DISABLED)
        self.cover_label.config(image='', text="加载中...")
        self.title_label.config(text="")
        self.cover_image = None
        self.video_progress.set("等待中")
        self.audio_progress.set("等待中")

        def fetch():
            try:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                v = video.Video(bvid=bvid, credential=self.credential)
                info = loop.run_until_complete(v.get_info())
                title = info.get("title", "未知标题")
                pic_url = info.get("pic", "")
                pages = info.get("pages", [])
                if not pages:
                    raise Exception("未找到视频分页")
                cid = pages[0].get("cid")
                download_info = loop.run_until_complete(v.get_download_url(cid=cid))
                dash = download_info.get("dash", {})
                self.video_streams = dash.get("video", [])
                self.audio_streams = dash.get("audio", [])
                if not self.video_streams or not self.audio_streams:
                    raise Exception("未找到音视频流")

                self.root.after(0, lambda: self.title_label.config(text=title))

                if pic_url:
                    with httpx.Client(timeout=10.0) as client:
                        resp = client.get(pic_url)
                        resp.raise_for_status()
                        img_data = resp.content
                    img = Image.open(BytesIO(img_data))
                    img.thumbnail((300, 200), Image.LANCZOS)
                    photo = ImageTk.PhotoImage(img)
                    self.cover_image = photo
                    self.root.after(0, lambda: self.cover_label.config(image=photo, text=""))
                else:
                    self.root.after(0, lambda: self.cover_label.config(text="无封面", image=''))

                video_display = []
                for idx, s in enumerate(self.video_streams):
                    w = s.get("width", 0)
                    h = s.get("height", 0)
                    codec = s.get("codecs", "")
                    fps = s.get("frame_rate", "")
                    video_display.append(f"{w}x{h} {codec} {fps}")

                audio_display = []
                for idx, s in enumerate(self.audio_streams):
                    codec = s.get("codecs", "")
                    br = s.get("bandwidth", 0) // 1000
                    audio_display.append(f"{codec} {br}kbps")

                self.root.after(0, lambda: self.update_streams_ui(video_display, audio_display))
                self.root.after(0, lambda: self.status_var.set("信息获取成功，请选择流"))
                self.root.after(0, lambda: self.download_btn.config(state=tk.NORMAL))
                self.root.after(0, lambda: self.get_info_btn.config(state=tk.NORMAL))

            except Exception as e:
                error_msg = str(e)
                self.log(f"获取失败: {error_msg}")
                if "权限不足" in error_msg or "-403" in error_msg:
                    self.root.after(0, lambda: self.handle_permission_error("get_single_video_info"))
                else:
                    self.root.after(0, lambda: messagebox.showerror("错误", error_msg))
                    self.root.after(0, lambda: self.status_var.set("获取信息失败"))
                    self.root.after(0, lambda: self.get_info_btn.config(state=tk.NORMAL))
                    self.root.after(0, lambda: self.cover_label.config(text="获取失败", image=''))

        threading.Thread(target=fetch, daemon=True).start()

    def handle_permission_error(self, operation_type):
        result = messagebox.askyesno("凭证过期", "当前凭证已失效，是否重新登录？")
        if result:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            success = loop.run_until_complete(self.refresh_credential())
            loop.close()
            if success:
                if operation_type == "get_single_video_info":
                    bvid = self.bvid.get().strip()
                    if bvid:
                        self.get_single_video_info(bvid)
                elif operation_type == "search_up_videos":
                    identifier = self.bvid.get().strip()
                    if identifier:
                        self.search_up_videos(identifier)
            else:
                self.log("重新登录失败，请手动重启程序")
                self.status_var.set("凭证刷新失败")
        else:
            self.log("用户取消重新登录")
            self.status_var.set("操作取消")
            self.get_info_btn.config(state=tk.NORMAL)

    def update_streams_ui(self, video_display, audio_display):
        self.video_combo['values'] = video_display
        self.video_combo.current(0)
        self.audio_combo['values'] = audio_display
        self.audio_combo.current(0)

    def search_up_videos(self, identifier):
        self.log(f"开始搜索: {identifier}")
        self.status_var.set("正在搜索UP主视频...")
        self.get_info_btn.config(state=tk.DISABLED)

        # 用于存储第一页数据
        first_page_ready = threading.Event()
        first_page_data = {}
        uid = None

        def on_page(page_num, videos, total_pages, total_count):
            nonlocal uid, first_page_ready, first_page_data
            self.log(f"收到第 {page_num} 页，共 {len(videos)} 个视频")
            if page_num == 1 and not first_page_ready.is_set():
                # 第一页到达，立即显示窗口
                uid = self._last_uid
                first_page_data = {
                    'videos': videos,
                    'total_pages': total_pages,
                    'total_count': total_count,
                    'uid': uid
                }
                first_page_ready.set()
                # 在主线程中显示窗口
                self.root.after(0, lambda: self._show_first_page(first_page_data))

        def _show_first_page(data):
            try:
                uid = data['uid']
                fetcher = PageFetcher(uid, self.credential, self.log)
                fetcher.total_pages = data['total_pages']
                fetcher.total_count = data['total_count']
                fetcher.cached_pages[1] = data['videos']
                self._fetcher = fetcher
                self._last_uid = uid
                self.show_video_selector(fetcher, data['total_pages'], data['total_count'], uid, current_page=1)
                self.status_var.set("已获取第一页，后台加载中...")
            except Exception as e:
                self.log(f"显示第一页失败: {e}")
                self.root.after(0, lambda: messagebox.showerror("错误", f"显示第一页失败: {e}"))

        # 使用带回调的搜索函数
        try:
            # 先获取 UID（同步部分）
            if identifier.isdigit():
                uid = int(identifier)
            else:
                uid = _search_uid(identifier, self.credential, log_callback=self.log)
            self._last_uid = uid

            # 调用流式搜索
            search_up_videos_with_callback(
                identifier, self.credential,
                log_callback=self.log,
                page_callback=on_page
            )
        except Exception as e:
            self.log(f"搜索异常: {e}")
            self.root.after(0, lambda: messagebox.showerror("搜索失败", str(e)))
            self.root.after(0, lambda: self.status_var.set("搜索失败"))
        finally:
            self.root.after(0, lambda: self.get_info_btn.config(state=tk.NORMAL))

    def _show_first_page(self, data):
        # 实际显示逻辑
        try:
            uid = data['uid']
            fetcher = PageFetcher(uid, self.credential, self.log)
            fetcher.total_pages = data['total_pages']
            fetcher.total_count = data['total_count']
            fetcher.cached_pages[1] = data['videos']
            self._fetcher = fetcher
            self._last_uid = uid
            self.show_video_selector(fetcher, data['total_pages'], data['total_count'], uid, current_page=1)
            self.status_var.set("已获取第一页，后台加载中...")
        except Exception as e:
            self.log(f"显示第一页失败: {e}")
            self.root.after(0, lambda: messagebox.showerror("错误", f"显示第一页失败: {e}"))

    def show_video_selector(self, fetcher, total_pages, total_count, uid, current_page=1):
        def callback(selected_bvids):
            if selected_bvids:
                self.selected_bvids = selected_bvids
                self.status_var.set(f"已选择 {len(selected_bvids)} 个视频，点击开始下载")
                self.download_btn.config(state=tk.NORMAL)
                self.cover_label.config(image='', text="多视频模式")
                self.title_label.config(text=f"已选择 {len(selected_bvids)} 个视频")
                self.video_combo.set('')
                self.audio_combo.set('')
                self.video_streams = []
                self.audio_streams = []
                delete_cache(uid, log_callback=self.log)
            else:
                self.status_var.set("未选择任何视频")
                self.download_btn.config(state=tk.DISABLED)
            self.get_info_btn.config(state=tk.NORMAL)

        VideoSelectorWindow(
            self.root, fetcher, self.credential, callback,
            total_pages, total_count, uid, current_page,
            log_callback=self.log
        )

    def start_download(self):
        if self.is_downloading:
            return

        if hasattr(self, 'selected_bvids') and self.selected_bvids:
            self.start_batch_download()
            return

        bvid = self.bvid.get().strip()
        if not bvid:
            messagebox.showerror("错误", "请输入BV号")
            return
        if not self.video_streams or not self.audio_streams:
            messagebox.showerror("错误", "请先获取视频信息")
            return

        selected_video = self.video_combo.current()
        selected_audio = self.audio_combo.current()
        mode = self.mode.get()
        output_dir = self.output_dir.get()
        if not output_dir:
            messagebox.showerror("错误", "请选择输出目录")
            return

        self.is_downloading = True
        self.download_btn.config(state=tk.DISABLED)
        self.get_info_btn.config(state=tk.DISABLED)
        self.log_text.config(state='normal')
        self.log_text.delete(1.0, tk.END)
        self.log_text.config(state='disabled')
        self.status_var.set(f"下载中 ({mode})...")
        self.video_progress.set("0%")
        self.audio_progress.set("0%")

        sys.stdout = StdoutRedirector(
            self.log_text,
            progress_video_cb=lambda p: self.root.after(0, lambda: self.video_progress.set(f"{p}%")),
            progress_audio_cb=lambda p: self.root.after(0, lambda: self.audio_progress.set(f"{p}%"))
        )

        def task():
            try:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                loop.run_until_complete(
                    download_video(
                        bvid,
                        self.credential,
                        Path(output_dir),
                        video_idx=selected_video,
                        audio_idx=selected_audio,
                        mode=mode
                    )
                )
            except Exception as e:
                self.log(f"下载出错: {e}")
            finally:
                sys.stdout = sys.__stdout__
                self.root.after(0, self.download_finish)

        threading.Thread(target=task, daemon=True).start()

    def start_batch_download(self):
        if not hasattr(self, 'selected_bvids') or not self.selected_bvids:
            return
        output_dir = self.output_dir.get()
        if not output_dir:
            messagebox.showerror("错误", "请选择输出目录")
            return

        self.is_downloading = True
        self.download_btn.config(state=tk.DISABLED)
        self.get_info_btn.config(state=tk.DISABLED)
        self.log_text.config(state='normal')
        self.log_text.delete(1.0, tk.END)
        self.log_text.config(state='disabled')
        self.video_progress.set("0%")
        self.audio_progress.set("0%")

        sys.stdout = StdoutRedirector(
            self.log_text,
            progress_video_cb=lambda p: self.root.after(0, lambda: self.video_progress.set(f"{p}%")),
            progress_audio_cb=lambda p: self.root.after(0, lambda: self.audio_progress.set(f"{p}%"))
        )

        bvid_list = self.selected_bvids[:]

        def task():
            total = len(bvid_list)
            for idx, bvid in enumerate(bvid_list, 1):
                self.root.after(0, lambda i=idx, t=total: self.status_var.set(f"正在下载第 {i}/{t} 个视频..."))
                try:
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    loop.run_until_complete(
                        download_video(
                            bvid,
                            self.credential,
                            Path(output_dir),
                            video_idx=0,
                            audio_idx=0,
                            mode="both"
                        )
                    )
                    self.log(f"第 {idx} 个视频下载完成")
                except Exception as e:
                    self.log(f"第 {idx} 个视频下载失败: {e}")
            self.root.after(0, lambda: self.status_var.set("所有视频下载完成"))
            self.root.after(0, self.download_finish)

        threading.Thread(target=task, daemon=True).start()

    def download_finish(self):
        self.is_downloading = False
        self.download_btn.config(state=tk.NORMAL)
        self.get_info_btn.config(state=tk.NORMAL)
        self.status_var.set("下载完成")
        self.video_progress.set("完成")
        self.audio_progress.set("完成")
        if hasattr(self, 'selected_bvids'):
            del self.selected_bvids

    def on_closing(self):
        # 删除所有缓存文件
        cache_dir = Path(CREDENTIAL_FILE).parent
        for cache_file in cache_dir.glob("bilibili_cache_*.json"):
            try:
                cache_file.unlink()
                self.log(f"已删除缓存: {cache_file}")
            except:
                pass
        close_log_file()
        cleanup_pycache()
        self.root.destroy()


def cleanup_pycache():
    try:
        cache_dir = Path(os.path.abspath(__file__)).parent / "__pycache__"
        if cache_dir.exists():
            shutil.rmtree(cache_dir)
    except Exception:
        pass


if __name__ == "__main__":
    debug_mode = False
    for arg in sys.argv:
        if arg.startswith('--debug='):
            try:
                debug_mode = arg.split('=')[1].lower() == 'true'
            except:
                pass
    set_debug_mode(debug_mode)

    if debug_mode:
        cred_dir = Path(CREDENTIAL_FILE).parent
        init_log_file(cred_dir, clear_existing=True)
        print(f"Debug 模式已开启，日志文件: {cred_dir / 'debug.log'}")

    atexit.register(cleanup_pycache)
    atexit.register(close_log_file)

    root = tk.Tk()
    app = BilibiliDownloaderGUI(root)
    root.mainloop()
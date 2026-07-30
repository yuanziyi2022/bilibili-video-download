# ============================================================
# 通用工具模块
# ============================================================

import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
import os

# ---------- Debug 模式全局变量 ----------
DEBUG_MODE = False  # 默认关闭

def set_debug_mode(mode: bool):
    """设置调试模式"""
    global DEBUG_MODE
    DEBUG_MODE = mode

# ---------- 日志文件路径（与凭证同目录） ----------
_log_file_path = None
_log_file_handle = None

def init_log_file(credential_dir: Path, clear_existing: bool = False):
    """
    在凭证文件所在目录初始化日志文件
    Args:
        credential_dir: 凭证目录
        clear_existing: 是否清空已有日志文件（debug模式建议True）
    """
    global _log_file_path, _log_file_handle
    if _log_file_handle:
        _log_file_handle.close()
    _log_file_path = credential_dir / "debug.log"
    # 如果 clear_existing 为 True，删除旧文件
    if clear_existing and _log_file_path.exists():
        try:
            _log_file_path.unlink()
        except:
            pass
    try:
        _log_file_handle = open(_log_file_path, 'a', encoding='utf-8')
        return True
    except Exception:
        _log_file_handle = None
        return False

def log_to_file(module: str, msg: str):
    """写入日志文件（仅当 DEBUG_MODE=True）"""
    if not DEBUG_MODE:
        return
    if not _log_file_handle:
        return
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    try:
        _log_file_handle.write(f"[{timestamp}] [{module}] {msg}\n")
        _log_file_handle.flush()
    except:
        pass

def close_log_file():
    """关闭日志文件"""
    global _log_file_handle
    if _log_file_handle:
        try:
            _log_file_handle.close()
        except:
            pass
        _log_file_handle = None

# ---------- GUI 日志（线程安全，供 main_gui 使用） ----------
def safe_log(text_widget, msg):
    def _insert():
        try:
            text_widget.config(state='normal')
            text_widget.insert(tk.END, msg + "\n")
            text_widget.see(tk.END)
            text_widget.config(state='disabled')
            text_widget.update_idletasks()
        except:
            pass

    if threading.current_thread() is threading.main_thread():
        _insert()
    else:
        try:
            root = text_widget.winfo_toplevel()
            if root:
                root.after(0, _insert)
            else:
                _insert()
        except:
            _insert()
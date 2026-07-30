import asyncio
import json
import os
import sys
import io
import configparser
from pathlib import Path

import tkinter as tk
from tkinter import filedialog

from cryptography.fernet import Fernet
from playwright.async_api import async_playwright
from bilibili_api import Credential, user
from bilibili_api.exceptions import LoginError

# ---------- 导入日志工具 ----------
from utils import log_to_file

# 修复 Windows 控制台编码（仅在标准输出存在时）
if sys.platform == 'win32' and sys.stdout is not None:
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    except AttributeError:
        pass

# ---------- 路径管理 ----------
# 判断是否打包成 exe
if getattr(sys, 'frozen', False):
    EXE_DIR = Path(sys.executable).resolve().parent
else:
    EXE_DIR = Path(__file__).resolve().parent

CONFIG_FILE = EXE_DIR / "config.ini"
CREDENTIAL_DIR = None  # 将在下面初始化

def get_credential_directory():
    """
    获取凭证存储目录，如果不存在则让用户选择。
    优先读取 config.ini，若没有则检查 exe 同目录，若还没有则弹窗让用户选择。
    返回 Path
    """
    global CREDENTIAL_DIR
    config = configparser.ConfigParser()
    
    # 1. 尝试读取配置文件
    if CONFIG_FILE.exists():
        try:
            config.read(CONFIG_FILE, encoding='utf-8')
            if 'settings' in config and 'credential_dir' in config['settings']:
                dir_path = Path(config['settings']['credential_dir'])
                if dir_path.exists():
                    CREDENTIAL_DIR = dir_path
                    log_to_file("LOGIN", f"从配置文件读取凭证目录: {CREDENTIAL_DIR}")
                    return CREDENTIAL_DIR
        except Exception as e:
            log_to_file("LOGIN", f"读取配置文件失败: {e}")

    # 2. 检查 exe 同目录是否有凭证文件
    if (EXE_DIR / "bilibili_credential.enc").exists():
        CREDENTIAL_DIR = EXE_DIR
        # 保存配置
        config['settings'] = {'credential_dir': str(EXE_DIR)}
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            config.write(f)
        log_to_file("LOGIN", f"使用 exe 同目录作为凭证目录: {CREDENTIAL_DIR}")
        return CREDENTIAL_DIR

    # 3. 弹窗让用户选择
    log_to_file("LOGIN", "凭证目录不存在，弹出选择对话框")
    root = tk.Tk()
    root.withdraw()
    root.attributes('-topmost', True)
    dir_path = filedialog.askdirectory(title="请选择凭证和密钥的存放目录")
    root.destroy()
    
    if dir_path:
        dir_path = Path(dir_path).resolve()
        CREDENTIAL_DIR = dir_path
        log_to_file("LOGIN", f"用户选择凭证目录: {CREDENTIAL_DIR}")
    else:
        # 用户取消，则使用 exe 同目录
        CREDENTIAL_DIR = EXE_DIR
        log_to_file("LOGIN", f"用户取消选择，使用 exe 同目录: {CREDENTIAL_DIR}")

    # 保存配置
    config['settings'] = {'credential_dir': str(CREDENTIAL_DIR)}
    with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
        config.write(f)
    return CREDENTIAL_DIR

# 初始化凭证目录
CREDENTIAL_DIR = get_credential_directory()
KEY_FILE = CREDENTIAL_DIR / "secret.key"
CREDENTIAL_FILE = CREDENTIAL_DIR / "bilibili_credential.enc"

# ---------- 加密相关 ----------
def generate_key():
    """生成并保存加密密钥"""
    key = Fernet.generate_key()
    with open(KEY_FILE, "wb") as f:
        f.write(key)
    msg = f"[安全] 密钥已生成并保存至: {KEY_FILE}"
    print(msg)
    log_to_file("LOGIN", msg)

def load_key():
    """加载加密密钥，若不存在则自动生成"""
    if not KEY_FILE.exists():
        generate_key()
    with open(KEY_FILE, "rb") as f:
        return f.read()

def encrypt_data(data: dict) -> bytes:
    """将字典加密为字节串"""
    key = load_key()
    cipher = Fernet(key)
    json_str = json.dumps(data, ensure_ascii=False).encode("utf-8")
    return cipher.encrypt(json_str)

def decrypt_data(encrypted: bytes) -> dict:
    """解密字节串为字典"""
    key = load_key()
    cipher = Fernet(key)
    json_str = cipher.decrypt(encrypted).decode("utf-8")
    return json.loads(json_str)

# ---------- 验证与文件操作 ----------
async def validate_credential(credential: Credential) -> bool:
    try:
        my_user = await user.get_self_info(credential=credential)
        msg = f"[成功] 凭证有效，当前用户: {my_user.get('name')}"
        print(msg)
        log_to_file("LOGIN", msg)
        return True
    except LoginError:
        msg = "[错误] 凭证无效（已过期或被吊销）"
        print(msg)
        log_to_file("LOGIN", msg)
        return False
    except Exception as e:
        msg = f"[警告] 验证失败: {e}"
        print(msg)
        log_to_file("LOGIN", msg)
        return False

def save_credential(credential: Credential):
    """将凭证加密保存"""
    data = {
        "sessdata": credential.sessdata,
        "bili_jct": credential.bili_jct,
        "buvid3": credential.buvid3,
    }
    encrypted = encrypt_data(data)
    with open(CREDENTIAL_FILE, "wb") as f:
        f.write(encrypted)
    msg = f"[成功] 凭证已加密保存到 {CREDENTIAL_FILE}"
    print(msg)
    log_to_file("LOGIN", msg)

def load_credential_from_file() -> Credential | None:
    """从加密文件加载凭证"""
    if not CREDENTIAL_FILE.exists():
        msg = f"[提示] 加密凭证文件不存在: {CREDENTIAL_FILE}"
        print(msg)
        log_to_file("LOGIN", msg)
        return None
    try:
        with open(CREDENTIAL_FILE, "rb") as f:
            encrypted = f.read()
        data = decrypt_data(encrypted)
        credential = Credential(
            sessdata=data.get("sessdata", ""),
            bili_jct=data.get("bili_jct", ""),
            buvid3=data.get("buvid3", ""),
        )
        msg = f"[成功] 从加密文件加载凭证成功: {CREDENTIAL_FILE}"
        print(msg)
        log_to_file("LOGIN", msg)
        return credential
    except Exception as e:
        msg = f"[警告] 加载凭证失败: {e}"
        print(msg)
        log_to_file("LOGIN", msg)
        return None

# ---------- 浏览器登录（基于 Cookie 检测）----------
async def login_via_system_browser() -> Credential:
    msg = "[启动] 正在尝试启动系统浏览器..."
    print(msg)
    log_to_file("LOGIN", msg)
    async with async_playwright() as p:
        browser = None
        for channel in ["chrome", "msedge"]:
            try:
                browser = await p.chromium.launch(headless=False, channel=channel)
                msg = f"[成功] 已启动 {channel}"
                print(msg)
                log_to_file("LOGIN", msg)
                break
            except Exception as e:
                msg = f"[警告] 启动 {channel} 失败: {e}"
                print(msg)
                log_to_file("LOGIN", msg)
        if browser is None:
            raise RuntimeError("未找到 Chrome 或 Edge，请安装其中之一。")

        context = await browser.new_context()
        page = await context.new_page()
        await page.goto("https://www.bilibili.com/")
        msg = "[提示] 请在浏览器中完成登录（扫码或账号密码）。"
        print(msg)
        log_to_file("LOGIN", msg)
        msg = "[提示] 登录成功后程序会自动检测，请勿关闭浏览器。"
        print(msg)
        log_to_file("LOGIN", msg)

        detected = False
        for _ in range(120):
            await asyncio.sleep(1)
            try:
                cookies = await context.cookies()
                sessdata = next((c for c in cookies if c['name'] == 'SESSDATA'), None)
                if sessdata and sessdata['value']:
                    detected = True
                    msg = "[成功] 检测到登录凭证 (SESSDATA)"
                    print(msg)
                    log_to_file("LOGIN", msg)
                    break
            except Exception as e:
                msg = f"[错误] 浏览器已关闭或出现异常: {e}"
                print(msg)
                log_to_file("LOGIN", msg)
                break

        if not detected:
            await browser.close()
            raise RuntimeError("登录超时或浏览器已关闭，请重新运行。")

        cookies = await context.cookies()
        credential_data = {}
        for cookie in cookies:
            if cookie['name'] in ['SESSDATA', 'bili_jct', 'buvid3']:
                credential_data[cookie['name']] = cookie['value']

        required = ['SESSDATA', 'bili_jct', 'buvid3']
        if not all(k in credential_data for k in required):
            missing = [k for k in required if k not in credential_data]
            msg = f"[警告] Cookie 不完整，缺少: {missing}"
            print(msg)
            log_to_file("LOGIN", msg)
            await browser.close()
            raise RuntimeError("凭证不完整，请重试。")

        credential = Credential(
            sessdata=credential_data['SESSDATA'],
            bili_jct=credential_data['bili_jct'],
            buvid3=credential_data['buvid3'],
        )
        await browser.close()
        return credential

# ---------- 统一入口 ----------
async def get_credential(force_login: bool = False) -> Credential:
    if not force_login:
        cred = load_credential_from_file()
        if cred and await validate_credential(cred):
            return cred
        else:
            msg = "[提示] 本地凭证无效，需重新登录。"
            print(msg)
            log_to_file("LOGIN", msg)

    cred = await login_via_system_browser()
    if await validate_credential(cred):
        save_credential(cred)
        return cred
    else:
        raise RuntimeError("登录成功但凭证验证失败，请重试。")

# ---------- 示例（独立运行） ----------
async def main():
    credential = await get_credential()
    msg = "\n[完成] 凭证已就绪！"
    print(msg)
    log_to_file("LOGIN", msg)

if __name__ == "__main__":
    asyncio.run(main())
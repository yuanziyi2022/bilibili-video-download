# ============================================================
# 缓存管理模
# ============================================================

import json
from pathlib import Path
from login import CREDENTIAL_FILE
from utils import log_to_file

def get_cache_file_path(uid):
    cache_dir = Path(CREDENTIAL_FILE).parent
    return cache_dir / f"bilibili_cache_{uid}.json"

def save_cache(uid, all_pages, total_pages, total_count, log_callback=None):
    """
    保存缓存，格式：
    {
        "uid": uid,
        "total_pages": total_pages,
        "total_count": total_count,
        "pages": [
            {"page": 1, "videos": [...]},
            {"page": 2, "videos": [...]},
            ...
        ]
    }
    """
    cache_file = get_cache_file_path(uid)
    pages_data = []
    for i, videos in enumerate(all_pages, 1):
        pages_data.append({
            "page": i,
            "videos": videos
        })
    data = {
        "uid": uid,
        "total_pages": total_pages,
        "total_count": total_count,
        "pages": pages_data
    }
    try:
        with open(cache_file, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        log_to_file("CACHE", f"缓存已保存: {cache_file}")
        if log_callback:
            log_callback(f"缓存已保存: {cache_file}")
        return True
    except Exception as e:
        log_to_file("CACHE", f"保存缓存失败: {e}")
        if log_callback:
            log_callback(f"保存缓存失败: {e}")
        return False

def load_cache(uid, log_callback=None):
    """
    从缓存文件加载，返回 (all_pages, total_pages, total_count)
    """
    cache_file = get_cache_file_path(uid)
    if not cache_file.exists():
        return None
    try:
        with open(cache_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
        # 验证 UID
        if data.get('uid') != uid:
            return None
        pages = data.get('pages', [])
        all_pages = []
        for page_data in pages:
            all_pages.append(page_data.get('videos', []))
        total_pages = data.get('total_pages', len(all_pages))
        total_count = data.get('total_count', sum(len(v) for v in all_pages))
        log_to_file("CACHE", f"从缓存加载成功: {cache_file}，共 {len(all_pages)} 页")
        if log_callback:
            log_callback(f"从缓存加载成功: {cache_file}，共 {len(all_pages)} 页")
        return all_pages, total_pages, total_count
    except Exception as e:
        log_to_file("CACHE", f"加载缓存失败: {e}")
        if log_callback:
            log_callback(f"加载缓存失败: {e}")
        return None

def delete_cache(uid, log_callback=None):
    cache_file = get_cache_file_path(uid)
    if cache_file.exists():
        try:
            cache_file.unlink()
            log_to_file("CACHE", f"缓存已删除: {cache_file}")
            if log_callback:
                log_callback(f"缓存已删除: {cache_file}")
            return True
        except Exception as e:
            log_to_file("CACHE", f"删除缓存失败: {e}")
            if log_callback:
                log_callback(f"删除缓存失败: {e}")
    return False
# ============================================================
# 翻页管理模块
# ============================================================

from cache_manager import load_cache

class PageFetcher:
    def __init__(self, uid, credential, log_callback=None):
        self.uid = uid
        self.credential = credential
        self.log_callback = log_callback
        self.total_pages = 1
        self.total_count = 0
        self.cached_pages = {}
        self.current_page = 1
        # 初始从缓存加载
        self._load_cache()

    def _load_cache(self):
        """从文件加载缓存并更新内存"""
        cached = load_cache(self.uid, self.log_callback)
        if cached:
            all_pages, total_pages, total_count = cached
            self.total_pages = total_pages
            self.total_count = total_count
            for i, videos in enumerate(all_pages, 1):
                if videos:
                    self.cached_pages[i] = videos
            self._log(f"缓存已加载，共 {len(self.cached_pages)} 页")
        else:
            self._log("无缓存或加载失败")

    def _log(self, msg):
        if self.log_callback:
            self.log_callback(msg)

    def fetch_page(self, page_num):
        """获取指定页，若内存无则尝试从文件重新加载"""
        # 1. 检查内存
        if page_num in self.cached_pages:
            self._log(f"从内存缓存获取第 {page_num} 页")
            return self.cached_pages[page_num]

        # 2. 内存没有，尝试从文件重新加载（可能后台已更新）
        self._log(f"内存无第 {page_num} 页，尝试从文件重新加载缓存...")
        self._load_cache()  # 重新加载

        # 3. 再次检查
        if page_num in self.cached_pages:
            self._log(f"从文件重新加载后，获取第 {page_num} 页")
            return self.cached_pages[page_num]

        self._log(f"第 {page_num} 页不在缓存中，返回空列表")
        return []

    def get_current_page_videos(self):
        return self.cached_pages.get(self.current_page, [])

    def get_total_pages(self):
        return self.total_pages

    def get_total_count(self):
        return self.total_count

    def save_cache_to_file(self):
        # 缓存保存由 searcher 负责，此处无需操作
        pass

    def jump_to_page(self, page_num):
        self.current_page = page_num
        return self.fetch_page(page_num)
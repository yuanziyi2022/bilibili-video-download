# ============================================================
# UP主搜索 + 视频列表获取模块
# ============================================================

import time
import random
import re
import uuid
import httpx
import asyncio
import threading
from fake_useragent import UserAgent
from playwright.async_api import async_playwright
from bilibili_api import Credential, sync, search
from cache_manager import load_cache, save_cache
from utils import log_to_file

_ua = UserAgent()


def log(module, msg):
    log_to_file(module, msg)


def generate_buvid4():
    return str(uuid.uuid4()).replace('-', '').upper()


def _build_cookies(credential, buvid4=None):
    cookies = {
        'SESSDATA': credential.sessdata,
        'bili_jct': credential.bili_jct,
        'buvid3': credential.buvid3,
    }
    if buvid4:
        cookies['buvid4'] = buvid4
    else:
        cookies['buvid4'] = generate_buvid4()
    if hasattr(credential, 'dedeuserid') and credential.dedeuserid:
        cookies['DedeUserID'] = str(credential.dedeuserid)
    return cookies


async def _ensure_video_tab(page, log_callback):
    try:
        tab_selector = '.nav-tab__item:has-text("投稿")'
        tab = await page.query_selector(tab_selector)
        if tab:
            is_active = await tab.get_attribute('class')
            if 'active' not in str(is_active):
                if log_callback:
                    log_callback("点击“投稿”标签...")
                await tab.click()
                await page.wait_for_timeout(3000)
                return True
            else:
                if log_callback:
                    log_callback("已在“投稿”标签页")
                return True
        else:
            video_tab = await page.query_selector('a[href*="/video"]')
            if video_tab:
                if log_callback:
                    log_callback("通过 href 找到视频标签，点击...")
                await video_tab.click()
                await page.wait_for_timeout(3000)
                return True
            else:
                if log_callback:
                    log_callback("未找到“投稿”标签，可能已是视频列表页")
                return True
    except Exception as e:
        if log_callback:
            log_callback(f"切换标签失败: {e}")
        return False


async def _parse_current_page(page, log_callback):
    await _ensure_video_tab(page, log_callback)

    for _ in range(5):
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await page.wait_for_timeout(1500)

    # 尝试从 __INITIAL_STATE__ 解析
    try:
        initial_state = await page.evaluate("() => window.__INITIAL_STATE__")
        if initial_state:
            vlist = None
            if 'videoData' in initial_state:
                vlist = initial_state['videoData'].get('list', {}).get('vlist', [])
            if not vlist and 'vlist' in initial_state:
                vlist = initial_state['vlist']
            if vlist:
                videos = []
                for v in vlist:
                    videos.append({
                        'title': v['title'],
                        'bvid': v['bvid'],
                        'pubdate': v['created']
                    })
                total_pages = initial_state.get('videoData', {}).get('page', {}).get('count', 1)
                total_count = initial_state.get('videoData', {}).get('page', {}).get('total', len(videos))
                if log_callback:
                    log_callback(f"从 __INITIAL_STATE__ 解析到 {len(videos)} 个视频")
                return videos, total_pages, total_count
    except Exception as e:
        if log_callback:
            log_callback(f"解析 __INITIAL_STATE__ 失败: {e}")

    # DOM 解析
    selectors = ['.upload-video-card', '.bili-video-card__wrap', '.video-item', '.bili-video-card', 'a[href*="/video/BV"]']
    found = False
    for selector in selectors:
        try:
            await page.wait_for_selector(selector, timeout=5000)
            found = True
            if log_callback:
                log_callback(f"选择器 {selector} 生效")
            break
        except:
            continue
    if not found:
        try:
            await page.screenshot(path="debug_screenshot.png")
            if log_callback:
                log_callback("未找到视频卡片，已保存截图 debug_screenshot.png")
        except:
            pass
        raise Exception("未能找到视频卡片")

    all_videos = []
    items = await page.query_selector_all('.upload-video-card')
    if not items:
        items = await page.query_selector_all('.bili-video-card__wrap')
    if not items:
        items = await page.query_selector_all('.video-item')
    if not items:
        items = await page.query_selector_all('.bili-video-card')
    if not items:
        items = await page.query_selector_all('a[href*="/video/BV"]')

    if not items:
        raise Exception("DOM 解析未找到任何视频元素")

    for item in items:
        try:
            if await item.get_attribute('href') and '/video/BV' in (await item.get_attribute('href') or ''):
                title_elem = item
                href = await title_elem.get_attribute('href')
                title = await title_elem.inner_text()
            else:
                title_elem = await item.query_selector('.bili-video-card__title a')
                if not title_elem:
                    title_elem = await item.query_selector('.title a')
                if not title_elem:
                    continue
                title = (await title_elem.inner_text()).strip()
                href = await title_elem.get_attribute('href')
            if not href:
                continue
            bvid_match = re.search(r'BV[A-Za-z0-9]+', href)
            if not bvid_match:
                continue
            bvid = bvid_match.group(0)
            all_videos.append({
                'title': title,
                'bvid': bvid,
                'pubdate': int(time.time())
            })
        except:
            continue

    if not all_videos:
        raise Exception("未找到视频卡片")

    total_pages = 1
    total_count = len(all_videos)
    try:
        count_elem = await page.query_selector('.vui_pagenation-go__count')
        if count_elem:
            text = await count_elem.inner_text()
            match = re.search(r'共\s*(\d+)\s*页\s*/\s*(\d+)\s*个', text)
            if match:
                total_pages = int(match.group(1))
                total_count = int(match.group(2))
    except:
        pass

    if log_callback:
        log_callback(f"DOM 解析到 {len(all_videos)} 个视频")
    return all_videos, total_pages, total_count


async def _get_all_pages_streaming(uid, credential, log_callback=None, page_callback=None):
    """流式获取所有页面，每获取一页调用 page_callback"""
    if log_callback:
        log_callback(f"启动浏览器获取 UID {uid} 的所有视频...")
    log("SEARCHER", f"启动浏览器获取 UID {uid} 的所有视频")

    async with async_playwright() as p:
        browser = None
        for channel in ["chrome", "msedge", None]:
            try:
                browser = await p.chromium.launch(
                    headless=True,
                    channel=channel if channel else None,
                    timeout=15000
                )
                if log_callback:
                    log_callback(f"启动成功: {channel or 'chromium'}")
                log("SEARCHER", f"启动浏览器成功: {channel or 'chromium'}")
                break
            except Exception as e:
                if log_callback:
                    log_callback(f"启动失败: {e}")
                log("SEARCHER", f"启动 {channel} 失败: {e}")
                continue
        if not browser:
            raise Exception("所有浏览器启动失败")

        # 固定桌面 User-Agent，避免被识别为移动端
        context = await browser.new_context(
            user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            viewport={'width': 1920, 'height': 1080}
        )
        context.set_default_timeout(15000)
        page = await context.new_page()

        cookies = []
        for k, v in _build_cookies(credential).items():
            cookies.append({'name': k, 'value': v, 'domain': '.bilibili.com', 'path': '/'})
        await context.add_cookies(cookies)

        space_url = f"https://space.bilibili.com/{uid}"
        if log_callback:
            log_callback(f"访问主页: {space_url}")
        log("SEARCHER", f"访问主页: {space_url}")

        try:
            await page.goto(space_url, wait_until="networkidle", timeout=20000)
        except:
            await page.goto(space_url, wait_until="domcontentloaded", timeout=15000)

        await _ensure_video_tab(page, log_callback)

        # 获取第一页
        first_page_videos, total_pages, total_count = await _parse_current_page(page, log_callback)
        if log_callback:
            log_callback(f"第一页获取成功，共 {len(first_page_videos)} 个视频，总页数 {total_pages}")
        if page_callback:
            page_callback(1, first_page_videos, total_pages, total_count)
        all_pages = [first_page_videos]

        # 循环获取后续页面
        for page_num in range(2, total_pages + 1):
            try:
                # 使用输入框跳转
                input_selector = '.vui_input__input.vui_input__input-resizable'
                input_elem = await page.query_selector(input_selector)
                if input_elem:
                    await input_elem.fill(str(page_num))
                    await input_elem.press("Enter")
                    await page.wait_for_timeout(3000)
                    current_page_label = await page.text_content('.vui_pagenation--btn-num.vui_button--active')
                    if current_page_label and str(page_num) in current_page_label:
                        if log_callback:
                            log_callback(f"输入框跳转到第 {page_num} 页成功")
                    else:
                        # 降级：逐页点击
                        if log_callback:
                            log_callback(f"输入框跳转失败，使用逐页点击到第 {page_num} 页")
                        current = 1
                        while current < page_num:
                            next_btn = await page.query_selector('.vui_pagenation--btn-side:has-text("下一页")')
                            if not next_btn:
                                raise Exception(f"无法找到下一页按钮，当前页 {current}")
                            is_disabled = await next_btn.get_attribute('disabled')
                            if is_disabled is not None:
                                raise Exception(f"下一页按钮已禁用，无法到达第 {page_num} 页")
                            async with page.expect_navigation(wait_until="networkidle"):
                                await next_btn.click()
                            await page.wait_for_timeout(2000)
                            current += 1
                else:
                    # 找不到输入框，使用逐页点击
                    if log_callback:
                        log_callback(f"未找到输入框，使用逐页点击到第 {page_num} 页")
                    current = 1
                    while current < page_num:
                        next_btn = await page.query_selector('.vui_pagenation--btn-side:has-text("下一页")')
                        if not next_btn:
                            raise Exception(f"无法找到下一页按钮，当前页 {current}")
                        is_disabled = await next_btn.get_attribute('disabled')
                        if is_disabled is not None:
                            raise Exception(f"下一页按钮已禁用，无法到达第 {page_num} 页")
                        async with page.expect_navigation(wait_until="networkidle"):
                            await next_btn.click()
                        await page.wait_for_timeout(2000)
                        current += 1

                # 解析当前页
                videos, _, _ = await _parse_current_page(page, log_callback)
                all_pages.append(videos)
                if log_callback:
                    log_callback(f"第 {page_num} 页获取成功，共 {len(videos)} 个视频")
                if page_callback:
                    page_callback(page_num, videos, total_pages, total_count)
            except Exception as e:
                if log_callback:
                    log_callback(f"获取第 {page_num} 页失败: {e}")
                break

        await browser.close()
        return all_pages, total_pages, total_count


# ---------- 搜索 UID 的策略 ----------
def _search_uid(identifier, credential, log_callback=None):
    strategies = [
        _search_user_via_httpx,
        _search_user_via_bilibili_api,
    ]
    for strategy in strategies:
        try:
            log("SEARCHER", f"尝试策略: {strategy.__name__}")
            if log_callback:
                log_callback(f"尝试策略: {strategy.__name__}...")
            uid = strategy(identifier, credential, log_callback)
            if uid:
                log("SEARCHER", f"策略 {strategy.__name__} 成功，获取到 UID: {uid}")
                if log_callback:
                    log_callback(f"策略 {strategy.__name__} 成功，获取到 UID: {uid}")
                return uid
        except Exception as e:
            log("SEARCHER", f"策略 {strategy.__name__} 失败: {e}")
            if log_callback:
                log_callback(f"策略 {strategy.__name__} 失败: {e}")
            if "412" in str(e):
                if log_callback:
                    log_callback("触发风控，尝试下一个策略...")
                continue
    return None


def _search_user_via_httpx(identifier, credential, log_callback=None):
    buvid4 = generate_buvid4()
    cookies = _build_cookies(credential, buvid4)
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Referer': 'https://search.bilibili.com/',
        'Origin': 'https://search.bilibili.com',
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Accept-Encoding': 'gzip, deflate, br',
        'Sec-Ch-Ua': '"Not;A=Brand";v="8", "Chromium";v="120", "Google Chrome";v="120"',
        'Sec-Ch-Ua-Mobile': '?0',
        'Sec-Ch-Ua-Platform': '"Windows"',
        'Sec-Fetch-Dest': 'empty',
        'Sec-Fetch-Mode': 'cors',
        'Sec-Fetch-Site': 'same-site',
        'Pragma': 'no-cache',
        'Cache-Control': 'no-cache',
    }

    max_retries = 5
    for attempt in range(max_retries):
        try:
            search_url = 'https://api.bilibili.com/x/web-interface/search/type'
            params = {
                'search_type': 'bili_user',
                'keyword': identifier,
                'page': 1,
                'order': 'fans',
            }
            with httpx.Client(timeout=15.0, cookies=cookies, headers=headers) as client:
                resp = client.get(search_url, params=params)
                if resp.status_code == 412:
                    raise Exception("412 风控拦截")
                resp.raise_for_status()
                data = resp.json()
                if data['code'] != 0:
                    raise Exception(f"API错误: {data.get('message', '未知错误')} (code={data['code']})")
                result_list = data.get('data', {}).get('result', [])
                if not result_list:
                    raise Exception("未找到该UP主")
                return result_list[0]['mid']
        except Exception as e:
            log("SEARCHER", f"httpx 搜索尝试 {attempt+1} 失败: {e}")
            if attempt < max_retries - 1:
                wait = 5 + attempt * 3 + random.uniform(0, 2)
                time.sleep(wait)
                headers['User-Agent'] = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
                cookies['buvid4'] = generate_buvid4()
                continue
            else:
                raise Exception(f"搜索用户失败（尝试 {max_retries} 次）: {e}")


def _search_user_via_bilibili_api(identifier, credential, log_callback=None):
    try:
        result = sync(
            search.search_by_type(
                keyword=identifier,
                search_type=search.SearchObjectType.USER,
                page=1,
                credential=credential
            )
        )
    except TypeError:
        result = sync(
            search.search_by_type(
                keyword=identifier,
                search_type=search.SearchObjectType.USER,
                page=1
            )
        )
    except Exception as e:
        raise Exception(f"搜索用户失败: {e}")
    if not result.get('result'):
        raise Exception("未找到该UP主")
    return result['result'][0]['mid']


# ---------- 公共 API：带回调的搜索 ----------
def search_up_videos_with_callback(identifier, credential, log_callback=None, page_callback=None):
    """
    搜索UP主并获取所有页面，每获取一页调用 page_callback(page_num, videos, total_pages, total_count)
    此函数立即返回，实际获取在后台线程进行。
    """
    log("SEARCHER", f"开始搜索: {identifier}")
    if log_callback:
        log_callback(f"开始搜索: {identifier}")

    uid = None
    if identifier.isdigit():
        uid = int(identifier)
        log("SEARCHER", f"检测到 UID: {uid}")
        if log_callback:
            log_callback(f"检测到 UID: {uid}")
    else:
        uid = _search_uid(identifier, credential, log_callback)
        if not uid:
            raise Exception("无法获取UP主UID")

    log("SEARCHER", f"获取到 UID: {uid}")
    if log_callback:
        log_callback(f"获取到 UID: {uid}")

    # 尝试从缓存加载（如果有完整的缓存，直接返回全部）
    cached = load_cache(uid, log_callback)
    if cached:
        all_pages, total_pages, total_count = cached
        log("SEARCHER", f"从缓存加载成功，共 {total_pages} 页")
        if log_callback:
            log_callback(f"从缓存加载成功，共 {total_pages} 页")
        # 如果有回调，模拟逐页返回
        if page_callback:
            for i, videos in enumerate(all_pages, 1):
                page_callback(i, videos, total_pages, total_count)
        return all_pages, total_pages, total_count, uid

    # 启动后台线程获取所有页面（流式）
    def run_streaming():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            all_pages, total_pages, total_count = loop.run_until_complete(
                _get_all_pages_streaming(uid, credential, log_callback, page_callback)
            )
            # 全部获取完成后保存缓存
            save_cache(uid, all_pages, total_pages, total_count, log_callback)
            log("SEARCHER", f"流式获取完成，共 {len(all_pages)} 页，{total_count} 个视频")
            if log_callback:
                log_callback(f"流式获取完成，共 {len(all_pages)} 页，{total_count} 个视频")
        finally:
            loop.close()

    threading.Thread(target=run_streaming, daemon=True).start()

    # 返回空占位（实际数据通过回调传递），调用者应使用回调
    return [], 1, 0, uid


# ---------- 向后兼容的同步 API ----------
def search_up_videos(identifier, credential, log_callback=None):
    """
    同步获取所有页面（保持原有接口）
    """
    log("SEARCHER", f"开始搜索: {identifier}")
    if log_callback:
        log_callback(f"开始搜索: {identifier}")

    uid = None
    if identifier.isdigit():
        uid = int(identifier)
        log("SEARCHER", f"检测到 UID: {uid}")
        if log_callback:
            log_callback(f"检测到 UID: {uid}")
    else:
        uid = _search_uid(identifier, credential, log_callback)
        if not uid:
            raise Exception("无法获取UP主UID")

    log("SEARCHER", f"获取到 UID: {uid}")
    if log_callback:
        log_callback(f"获取到 UID: {uid}")

    cached = load_cache(uid, log_callback)
    if cached:
        all_pages, total_pages, total_count = cached
        log("SEARCHER", f"从缓存加载成功，共 {total_pages} 页")
        if log_callback:
            log_callback(f"从缓存加载成功，共 {total_pages} 页")
        return all_pages, total_pages, total_count, uid

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        all_pages, total_pages, total_count = loop.run_until_complete(
            _get_all_pages_streaming(uid, credential, log_callback, None)
        )
    finally:
        loop.close()

    if not all_pages:
        raise Exception("未获取到任何视频")

    save_cache(uid, all_pages, total_pages, total_count, log_callback)
    log("SEARCHER", f"获取完成，共 {len(all_pages)} 页，{total_count} 个视频")
    if log_callback:
        log_callback(f"获取完成，共 {len(all_pages)} 页，{total_count} 个视频")
    return all_pages, total_pages, total_count, uid
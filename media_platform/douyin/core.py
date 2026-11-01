# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/media_platform/douyin/core.py
# GitHub: https://github.com/NanmiCoder
# Licensed under NON-COMMERCIAL LEARNING LICENSE 1.1
#

# 声明：本代码仅供学习和研究目的使用。使用者应遵守以下原则：
# 1. 不得用于任何商业用途。
# 2. 使用时应遵守目标平台的使用条款和robots.txt规则。
# 3. 不得进行大规模爬取或对平台造成运营干扰。
# 4. 应合理控制请求频率，避免给目标平台带来不必要的负担。
# 5. 不得用于任何非法或不当的用途。
#
# 详细许可条款请参阅项目根目录下的LICENSE文件。
# 使用本代码即表示您同意遵守上述原则和LICENSE中的所有条款。

import asyncio
import os
import random
from asyncio import Task
from typing import Any, Dict, List, Optional, Tuple

from playwright.async_api import (
    BrowserContext,
    BrowserType,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

import config
from base.base_crawler import AbstractCrawler
from media_downloader import MediaDownloader
from proxy.proxy_ip_pool import IpInfoModel, create_ip_pool
from store import douyin as douyin_store
from tools import utils
from tools.box_contract import BoxCliError
from tools.app_paths import get_writable_root, resolve_resource
from tools.cdp_browser import CDPBrowserManager
from var import crawler_type_var, source_keyword_var

from . import media as douyin_media
from .client import DouYinClient
from .exception import DataFetchError
from .field import PublishTimeType
from .help import parse_video_info_from_url, parse_creator_info_from_url
from .login import DouYinLogin
from . import session_store


class DouYinCrawler(AbstractCrawler):
    context_page: Page
    dy_client: DouYinClient
    browser_context: BrowserContext
    cdp_manager: Optional[CDPBrowserManager]

    def __init__(self) -> None:
        self.index_url = "https://www.douyin.com"
        self.cookie_urls = [
            "https://douyin.com",
            self.index_url,
            "https://creator.douyin.com",
            "https://douhot.douyin.com",
            "https://live.douyin.com",
        ]
        self.cdp_manager = None
        self.ip_proxy_pool = None  # Proxy IP pool for automatic proxy refresh
        self._media_downloader: Optional[MediaDownloader] = None
        self.browser_runtime = None

    async def _manual_handoff(self, error):
        import sys
        if not config.DY_MANUAL_WAIT or not sys.stdin.isatty():
            return False
        print(f"{error}\n采集已暂停。请在当前抖音 Chrome 中手动处理；完成后回此终端按回车继续，输入 q 停止。", file=sys.stderr)
        try:
            answer = await asyncio.to_thread(input)
        except EOFError:
            return False
        if answer.strip().lower() == 'q':
            return False
        if not await self.dy_client.pong(self.browser_context):
            raise DataFetchError('人工处理后仍缺少有效登录标记和会话 Cookie；已停止', code='auth_required')
        await session_store.save(self.browser_context)
        await self.dy_client.update_cookies(self.browser_context)
        return True

    async def _browser_collect(self, kind, identity):
        from .browser import DouyinBrowserCollector
        collector = DouyinBrowserCollector(
            self.context_page, max_requests=config.DY_MAX_REQUESTS,
            max_request_count=config.DY_MAX_REQUEST_COUNT,
            handoff=self._manual_handoff,
        )
        try:
            async for batch in collector.collect(
                kind, identity, config.CRAWLER_MAX_NOTES_COUNT,
                publish_time=config.PUBLISH_TIME_TYPE,
                start_page=max(1, config.START_PAGE) if kind == "search" else 1,
            ):
                for aweme in batch:
                    await douyin_store.update_douyin_aweme(aweme_item=aweme)
                    await self.download_media(aweme_item=aweme)
                await self.batch_get_note_comments([a["aweme_id"] for a in batch])
            await session_store.save(self.browser_context)
        except DataFetchError:
            self.preserve_browser = True
            if self.cdp_manager:
                self.cdp_manager.preserve_browser = True
            utils.logger.error("抖音采集已停止；保留浏览器窗口供人工检查/验证，不会自动重试或回退 API")
            raise

    async def start(self) -> None:
        try:
            await self._start()
        finally:
            if self.browser_runtime:
                self.browser_runtime.release()

    async def _start(self) -> None:
        if config.DY_REQUEST_MODE == "browser" and config.CRAWLER_TYPE in ("search", "creator", "detail"):
            # CDP Chrome survives Playwright disconnection on an actionable error.
            config.ENABLE_CDP_MODE = True
            config.HEADLESS = config.CDP_HEADLESS = False
            if not config.SAVE_DATA_PATH:
                config.SAVE_DATA_PATH = os.path.expanduser('~/.mediacrawler/data')
        playwright_proxy_format, httpx_proxy_format = None, None
        if config.ENABLE_IP_PROXY:
            self.ip_proxy_pool = await create_ip_pool(config.IP_PROXY_POOL_COUNT, enable_validate_ip=True)
            ip_proxy_info: IpInfoModel = await self.ip_proxy_pool.get_proxy()
            playwright_proxy_format, httpx_proxy_format = utils.format_proxy_info(ip_proxy_info)

        async with async_playwright() as playwright:
            # Select startup mode based on configuration
            if config.ENABLE_CDP_MODE:
                utils.logger.info("[DouYinCrawler] 使用CDP模式启动浏览器")
                self.browser_context = await self.launch_browser_with_cdp(
                    playwright,
                    playwright_proxy_format,
                    None,
                    headless=config.CDP_HEADLESS,
                )
            else:
                utils.logger.info("[DouYinCrawler] 使用标准模式启动浏览器")
                # Launch a browser context.
                chromium = playwright.chromium
                self.browser_context = await self.launch_browser(
                    chromium,
                    playwright_proxy_format,
                    user_agent=None,
                    headless=config.HEADLESS,
                )
                # stealth.min.js is a js script to prevent the website from detecting the crawler.
                await self.browser_context.add_init_script(path=resolve_resource("libs/stealth.min.js"))

            await session_store.restore(self.browser_context)
            pages = getattr(self.browser_context, 'pages', [])
            self.context_page = next((p for p in pages if p.url.startswith('https://www.douyin.com/')), None)
            if self.context_page is None:
                self.context_page = await self.browser_context.new_page()
                # Douyin homepage often never fires 'load'; DOM ready is enough for cookies/API.
                try:
                    await self.context_page.goto(
                        self.index_url,
                        wait_until="domcontentloaded",
                        timeout=30000,
                    )
                except PlaywrightTimeoutError:
                    utils.logger.warning(
                        "[DouYinCrawler] 抖音首页导航超时；页面可能已可用，继续执行"
                    )
            if hasattr(self.context_page, 'bring_to_front'):
                await self.context_page.bring_to_front()

            self.dy_client = await self.create_douyin_client(httpx_proxy_format)
            if not await self.dy_client.pong(browser_context=self.browser_context):
                if config.CRAWLER_TYPE != "login":
                    error = DataFetchError('抖音需要登录；请在当前专用 Chrome 中手动登录，或运行 mediacrawler login --platform dy', code='auth_required')
                    if not await self._manual_handoff(error):
                        raise error
                if config.CRAWLER_TYPE == "login":
                    login_obj = DouYinLogin(
                        login_type=config.LOGIN_TYPE,
                        login_phone="",  # you phone number
                        browser_context=self.browser_context,
                        context_page=self.context_page,
                        cookie_str=config.COOKIES,
                    )
                    await login_obj.begin()
                await self.dy_client.update_cookies(
                    browser_context=self.browser_context,
                    urls=self.cookie_urls,
                )
            crawler_type_var.set(config.CRAWLER_TYPE)
            if config.CRAWLER_TYPE == "login":
                # pong needs a live page/context; start() disconnects on return.
                self.login_verified = await self.dy_client.pong(
                    browser_context=self.browser_context,
                )
                if self.login_verified:
                    if self.browser_runtime:
                        await session_store.save(self.browser_context)
                    else:
                        await session_store.finish_login(self.browser_context, self.close)
            if config.CRAWLER_TYPE == "search":
                # Search for notes and retrieve their comment information.
                await self.search()
            elif config.CRAWLER_TYPE == "detail":
                # Get the information and comments of the specified post
                await self.get_specified_awemes()
            elif config.CRAWLER_TYPE == "creator":
                # Get the information and comments of the specified creator
                await self.get_creators_and_videos()

            utils.logger.info("[DouYinCrawler.start] Douyin Crawler finished ...")

    async def search(self) -> None:
        utils.logger.info("[DouYinCrawler.search] Begin search douyin keywords")
        if config.DY_REQUEST_MODE == "browser":
            for keyword in config.KEYWORDS.split(","):
                source_keyword_var.set(keyword)
                await self._browser_collect("search", keyword)
            return
        dy_limit_count = 10
        start_page = max(1, config.START_PAGE)
        max_count = config.CRAWLER_MAX_NOTES_COUNT
        if max_count < 1:
            raise BoxCliError("invalid_input", "crawler_max_notes_count must be positive")
        for keyword in config.KEYWORDS.split(","):
            source_keyword_var.set(keyword)
            aweme_list: List[str] = []
            page = start_page
            dy_search_id = ""
            while len(aweme_list) < max_count:
                posts_res = await self.dy_client.search_info_by_keyword(
                    keyword=keyword,
                    offset=(page - 1) * dy_limit_count,
                    publish_time=PublishTimeType(config.PUBLISH_TIME_TYPE),
                    search_id=dy_search_id,
                    count=min(dy_limit_count, max_count - len(aweme_list)),
                )
                posts = posts_res.get("data")
                if not isinstance(posts, list):
                    raise DataFetchError("Douyin search returned missing/null/non-list data")
                if not posts:
                    if not aweme_list:
                        raise DataFetchError("Douyin search returned empty data on the first requested page", code="empty_data")
                    break
                dy_search_id = (posts_res.get("extra") or {}).get("logid", "")
                page_aweme_list = []
                for post_item in posts:
                    if not isinstance(post_item, dict):
                        continue
                    aweme_info = post_item.get("aweme_info")
                    if not aweme_info:
                        mix_items = (post_item.get("aweme_mix_info") or {}).get("mix_items") or []
                        aweme_info = mix_items[0] if mix_items else None
                    if not isinstance(aweme_info, dict) or not aweme_info.get("aweme_id"):
                        continue
                    aweme_id = aweme_info["aweme_id"]
                    if aweme_id in aweme_list:
                        continue
                    aweme_list.append(aweme_id)
                    page_aweme_list.append(aweme_id)
                    await douyin_store.update_douyin_aweme(aweme_item=aweme_info)
                    await self.download_media(aweme_item=aweme_info)
                    if len(aweme_list) >= max_count:
                        break
                if not page_aweme_list:
                    raise DataFetchError("Douyin search returned no usable new aweme records; possible response schema change")
                await self.batch_get_note_comments(page_aweme_list)
                if len(aweme_list) >= max_count or not posts_res.get("has_more", False):
                    break
                page += 1
                await asyncio.sleep(config.CRAWLER_MAX_SLEEP_SEC)
            utils.logger.info(f"[DouYinCrawler.search] keyword:{keyword}, aweme_list:{aweme_list}")

    async def get_specified_awemes(self):
        """Get the information and comments of the specified post from URLs or IDs"""
        utils.logger.info("[DouYinCrawler.get_specified_awemes] Parsing video URLs...")
        aweme_id_list = []
        for video_url in config.DY_SPECIFIED_ID_LIST:
            try:
                video_info = parse_video_info_from_url(video_url)

                # Handling short links
                if video_info.url_type == "short":
                    utils.logger.info(f"[DouYinCrawler.get_specified_awemes] Resolving short link: {video_url}")
                    resolved_url = await self.dy_client.resolve_short_url(video_url)
                    if resolved_url:
                        # Extract video ID from parsed URL
                        video_info = parse_video_info_from_url(resolved_url)
                        utils.logger.info(f"[DouYinCrawler.get_specified_awemes] Short link resolved to aweme ID: {video_info.aweme_id}")
                    else:
                        utils.logger.error(f"[DouYinCrawler.get_specified_awemes] Failed to resolve short link: {video_url}")
                        continue

                aweme_id_list.append(video_info.aweme_id)
                utils.logger.info(f"[DouYinCrawler.get_specified_awemes] Parsed aweme ID: {video_info.aweme_id} from {video_url}")
            except ValueError as e:
                utils.logger.error(f"[DouYinCrawler.get_specified_awemes] Failed to parse video URL: {e}")
                continue

        semaphore = asyncio.Semaphore(config.MAX_CONCURRENCY_NUM)
        task_list = [self.get_aweme_detail(aweme_id=aweme_id, semaphore=semaphore) for aweme_id in aweme_id_list]
        aweme_details = await asyncio.gather(*task_list)
        for aweme_detail in aweme_details:
            if aweme_detail is not None:
                await douyin_store.update_douyin_aweme(aweme_item=aweme_detail)
                await self.download_media(aweme_item=aweme_detail)
        await self.batch_get_note_comments(aweme_id_list)

    async def get_aweme_detail(self, aweme_id: str, semaphore: asyncio.Semaphore) -> Any:
        """Get note detail"""
        async with semaphore:
            try:
                result = await self.dy_client.get_video_by_id(aweme_id)
                # Sleep after fetching aweme detail
                await asyncio.sleep(config.CRAWLER_MAX_SLEEP_SEC)
                utils.logger.info(f"[DouYinCrawler.get_aweme_detail] Sleeping for {config.CRAWLER_MAX_SLEEP_SEC} seconds after fetching aweme {aweme_id}")
                return result
            except DataFetchError as ex:
                utils.logger.error(f"[DouYinCrawler.get_aweme_detail] Get aweme detail error: {ex}")
                return None
            except KeyError as ex:
                utils.logger.error(f"[DouYinCrawler.get_aweme_detail] have not fund note detail aweme_id:{aweme_id}, err: {ex}")
                return None

    async def batch_get_note_comments(self, aweme_list: List[str]) -> None:
        """
        Batch get note comments
        """
        if not config.ENABLE_GET_COMMENTS:
            utils.logger.info(f"[DouYinCrawler.batch_get_note_comments] Crawling comment mode is not enabled")
            return

        task_list: List[Task] = []
        semaphore = asyncio.Semaphore(config.MAX_CONCURRENCY_NUM)
        for aweme_id in aweme_list:
            task = asyncio.create_task(self.get_comments(aweme_id, semaphore), name=aweme_id)
            task_list.append(task)
        if len(task_list) > 0:
            await asyncio.wait(task_list)

    async def get_comments(self, aweme_id: str, semaphore: asyncio.Semaphore) -> None:
        async with semaphore:
            try:
                # Pass the list of keywords to the get_aweme_all_comments method
                # Use fixed crawling interval
                crawl_interval = config.CRAWLER_MAX_SLEEP_SEC
                await self.dy_client.get_aweme_all_comments(
                    aweme_id=aweme_id,
                    crawl_interval=crawl_interval,
                    is_fetch_sub_comments=config.ENABLE_GET_SUB_COMMENTS,
                    callback=douyin_store.batch_update_dy_aweme_comments,
                    max_count=config.CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES,
                )
                # Sleep after fetching comments
                await asyncio.sleep(crawl_interval)
                utils.logger.info(f"[DouYinCrawler.get_comments] Sleeping for {crawl_interval} seconds after fetching comments for aweme {aweme_id}")
                utils.logger.info(f"[DouYinCrawler.get_comments] aweme_id: {aweme_id} comments have all been obtained and filtered ...")
            except DataFetchError as e:
                utils.logger.error(f"[DouYinCrawler.get_comments] aweme_id: {aweme_id} get comments failed, error: {e}")

    async def get_creators_and_videos(self) -> None:
        """
        Get the information and videos of the specified creator from URLs or IDs
        """
        utils.logger.info("[DouYinCrawler.get_creators_and_videos] Begin get douyin creators")
        if config.DY_REQUEST_MODE == "browser":
            for creator_url in config.DY_CREATOR_ID_LIST:
                identity = parse_creator_info_from_url(creator_url).sec_user_id
                # Native aweme/post already contains full works; no detail API fan-out.
                await self._browser_collect("creator", identity)
            return
        utils.logger.info("[DouYinCrawler.get_creators_and_videos] Parsing creator URLs...")

        for creator_url in config.DY_CREATOR_ID_LIST:
            try:
                creator_info_parsed = parse_creator_info_from_url(creator_url)
                user_id = creator_info_parsed.sec_user_id
                utils.logger.info(f"[DouYinCrawler.get_creators_and_videos] Parsed sec_user_id: {user_id} from {creator_url}")
            except ValueError as e:
                utils.logger.error(f"[DouYinCrawler.get_creators_and_videos] Failed to parse creator URL: {e}")
                continue

            creator_info: Dict = await self.dy_client.get_user_info(user_id)
            if user_id.isdigit():
                user_id = (creator_info.get("user") or {}).get("sec_uid") or (creator_info.get("user") or {}).get("sec_user_id")
                if not user_id:
                    raise DataFetchError("Creator uid could not be resolved to sec_uid; use a creator homepage URL")
            if creator_info:
                await douyin_store.save_creator(user_id, creator=creator_info)

            # Get all video information of the creator
            all_video_list = await self.dy_client.get_all_user_aweme_posts(sec_user_id=user_id, callback=self.fetch_creator_video_detail)

            video_ids = [video_item.get("aweme_id") for video_item in all_video_list]
            await self.batch_get_note_comments(video_ids)

    async def fetch_creator_video_detail(self, video_list: List[Dict]):
        """
        Concurrently obtain the specified post list and save the data
        """
        semaphore = asyncio.Semaphore(config.MAX_CONCURRENCY_NUM)
        task_list = [self.get_aweme_detail(post_item.get("aweme_id"), semaphore) for post_item in video_list]

        note_details = await asyncio.gather(*task_list)
        for aweme_item in note_details:
            if aweme_item is not None:
                await douyin_store.update_douyin_aweme(aweme_item=aweme_item)
                await self.download_media(aweme_item=aweme_item)

    async def create_douyin_client(self, httpx_proxy: Optional[str]) -> DouYinClient:
        """Create douyin client"""
        cookie_str, cookie_dict = await utils.convert_browser_context_cookies(
            self.browser_context,
            urls=self.cookie_urls,
        )  # type: ignore
        douyin_client = DouYinClient(
            proxy=httpx_proxy,
            headers={
                "User-Agent": await self.context_page.evaluate("() => navigator.userAgent"),
                "Cookie": cookie_str,
                "Host": "www.douyin.com",
                "Origin": "https://www.douyin.com/",
                "Referer": "https://www.douyin.com/",
                "Content-Type": "application/json;charset=UTF-8",
            },
            playwright_page=self.context_page,
            cookie_dict=cookie_dict,
            proxy_ip_pool=self.ip_proxy_pool,  # Pass proxy pool for automatic refresh
        )
        return douyin_client

    async def launch_browser(
        self,
        chromium: BrowserType,
        playwright_proxy: Optional[Dict],
        user_agent: Optional[str],
        headless: bool = True,
    ) -> BrowserContext:
        """Launch browser and create browser context"""
        if config.SAVE_LOGIN_STATE:
            user_data_dir = str(session_store.profile_path())
            browser_context = await chromium.launch_persistent_context(
                user_data_dir=user_data_dir,
                accept_downloads=True,
                headless=headless,
                proxy=playwright_proxy,  # type: ignore
                viewport={
                    "width": 1920,
                    "height": 1080
                },
                user_agent=user_agent,
            )  # type: ignore
            return browser_context
        else:
            browser = await chromium.launch(headless=headless, proxy=playwright_proxy)  # type: ignore
            browser_context = await browser.new_context(viewport={"width": 1920, "height": 1080}, user_agent=user_agent)
            return browser_context

    async def launch_browser_with_cdp(
        self,
        playwright: Playwright,
        playwright_proxy: Optional[Dict],
        user_agent: Optional[str],
        headless: bool = True,
    ) -> BrowserContext:
        """
        使用CDP模式启动浏览器
        """
        try:
            if config.DY_REQUEST_MODE == 'browser' and config.CRAWLER_TYPE in ('search', 'creator', 'detail', 'verify', 'login'):
                from .runtime import DouyinBrowserRuntime
                self.browser_runtime = DouyinBrowserRuntime()
                self.cdp_manager = await self.browser_runtime.connect(playwright)
                self.preserve_browser = True
                return self.cdp_manager.browser_context
            self.cdp_manager = CDPBrowserManager()
            browser_context = await self.cdp_manager.launch_and_connect(
                playwright=playwright,
                playwright_proxy=playwright_proxy,
                user_agent=user_agent,
                headless=headless,
            )

            # Add anti-detection script
            await self.cdp_manager.add_stealth_script()

            # Show browser information
            browser_info = await self.cdp_manager.get_browser_info()
            utils.logger.info(f"[DouYinCrawler] CDP浏览器信息: {browser_info}")

            return browser_context

        except Exception as e:
            if config.CRAWLER_TYPE in ("login", "verify") or config.DY_REQUEST_MODE == "browser":
                raise  # Never report a fallback/incognito login as persisted.
            utils.logger.error(f"[DouYinCrawler] CDP模式启动失败，回退到标准模式: {e}")
            # Fall back to standard mode
            chromium = playwright.chromium
            return await self.launch_browser(chromium, playwright_proxy, user_agent, headless)

    async def close(self) -> None:
        """Close browser context"""
        # If you use CDP mode, special processing is required
        if self.cdp_manager:
            await self.cdp_manager.cleanup()
            self.cdp_manager = None
        else:
            await self.browser_context.close()
        utils.logger.info("[DouYinCrawler.close] Browser context closed ...")

    async def download_media(self, aweme_item: Dict) -> None:
        """下载抖音作品的媒体资源（图集图片，或视频 + 封面）

        Args:
            aweme_item (Dict): 抖音作品详情
        """
        if not config.ENABLE_GET_MEDIA:
            return
        try:
            items = douyin_media.build_media_items(aweme_item)
            if items:
                await self._get_media_downloader().download_all(items)
        except Exception as exc:
            # 媒体下载是旁路能力，解析异常/网络异常都不能中断爬取主流程
            utils.logger.error(f"[DouYinCrawler.download_media] 媒体下载异常: {exc}")

    def _get_media_downloader(self) -> MediaDownloader:
        """惰性创建媒体下载器，并同步最新的代理与 UA（代理池是就地刷新的）"""
        if self._media_downloader is None:
            self._media_downloader = MediaDownloader(
                platform="dy",
                proxy=getattr(self.dy_client, "proxy", None),
                extra_headers=self._media_headers(),
            )
        else:
            self._media_downloader.update_credentials(
                proxy=getattr(self.dy_client, "proxy", None),
                extra_headers=self._media_headers(),
            )
        return self._media_downloader

    def _media_headers(self) -> Dict:
        """媒体请求头：平台 Referer（防盗链）+ UA。

        client.headers 里含 Cookie，不能整体透传到 CDN 请求上，因此只取 UA。
        """
        headers = {"Referer": "https://www.douyin.com/"}
        client_headers = getattr(self.dy_client, "headers", {}) or {}
        if client_headers.get("User-Agent"):
            headers["User-Agent"] = client_headers["User-Agent"]
        return headers

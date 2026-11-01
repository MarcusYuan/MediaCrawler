"""Collect the site's own responses; never reconstruct signatures or solve challenges."""
import asyncio
import random
from urllib.parse import parse_qs, quote, urlsplit

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from .client import DouYinClient
from .exception import DataFetchError
from .author import extract_author_identity

SEARCH_PATH = '/aweme/v1/web/general/search/single/'
POST_PATH = '/aweme/v1/web/aweme/post/'


def validate_response(body, status=200):
    if status == 429:
        raise DataFetchError('抖音请求过于频繁；已停止，不自动重试', code='rate_limited')
    if status == 401 or (isinstance(body, dict) and str(body.get('status_code')) == '2483'):
        raise DataFetchError('抖音需要登录；请在保留的浏览器窗口扫码', code='auth_required')
    if not 200 <= status < 300 or not isinstance(body, dict):
        raise DataFetchError(f'抖音页面接口返回异常 HTTP {status}；已停止，请检查保留窗口')
    DouYinClient.check_verification(body)
    if body.get('status_code') not in (None, 0, '0'):
        raise DataFetchError(f"抖音页面接口 status_code={body.get('status_code')}；已停止，请检查保留窗口")
    return body


def search_awemes(body):
    cards = body.get('data')
    if not isinstance(cards, list):
        raise DataFetchError('抖音页面搜索缺少 data 列表')
    result = []
    for card in cards:
        if not isinstance(card, dict):
            continue
        aweme = card.get('aweme_info')
        if aweme:
            result.append(aweme)
        else:
            result.extend((card.get('aweme_mix_info') or {}).get('mix_items') or [])
    return [a for a in result if isinstance(a, dict) and a.get('aweme_id')]


class DouyinBrowserCollector:
    def __init__(self, page, *, timeout=40, interval=(3, 7), max_requests=0,
                 max_request_count=0, observe=None, handoff=None):
        self.page = page
        self.timeout = timeout
        self.interval = interval
        # Optional strict online-probe guards; zero means normal page operation.
        self.max_requests = max_requests
        self.max_request_count = max_request_count
        self.observe = observe
        self.handoff = handoff

    async def challenge_visible(self):
        # An invisible rmc-nocaptcha iframe alone is NOT a challenge.
        return await self.page.evaluate('''() => [...document.querySelectorAll(
            '[id*="captcha"], [class*="captcha"], [class*="verify"]')].some(el => {
            const r = el.getBoundingClientRect(), s = getComputedStyle(el);
            return r.width > 80 && r.height > 40 && s.visibility !== 'hidden' &&
                s.display !== 'none' && /拖动滑块|完成验证|安全验证|验证码/.test(el.innerText || '');
        })''')

    async def collect(self, kind, identity, limit, *, publish_time=0, start_page=1):
        if limit < 1:
            raise DataFetchError('采集条数必须大于 0')
        if kind not in ('search', 'creator'):
            raise ValueError(kind)
        path = SEARCH_PATH if kind == 'search' else POST_PATH
        if kind == 'search' and publish_time:
            # A URL parameter alone does not prove the page applied the filter.
            raise DataFetchError('浏览器搜索暂不支持发布时间筛选；请用默认不限时间，避免返回未筛选结果', code='invalid_input')
        url = ('https://www.douyin.com/search/' + quote(identity, safe='') +
               '?type=general' if kind == 'search' else
               'https://www.douyin.com/user/' + quote(identity, safe=''))
        queue = asyncio.Queue()
        tasks = set()
        route_tasks = set()
        requested = 0
        pending_responses = 0
        stopped = False
        resolved_creator = None

        def matches(request_url):
            parsed = urlsplit(request_url)
            if parsed.hostname != 'www.douyin.com' or parsed.path != path:
                return False
            query = parse_qs(parsed.query)
            key = 'keyword' if kind == 'search' else 'sec_user_id'
            # Numeric creator URLs may resolve to sec_uid in the page itself.
            return (kind == 'creator' and identity.isdigit()) or query.get(key) == [identity]

        async def guard(route):
            task = asyncio.current_task()
            route_tasks.add(task)
            try:
                await handle_route(route)
            finally:
                route_tasks.discard(task)

        async def handle_route(route):
            nonlocal requested, stopped, resolved_creator, pending_responses
            if not matches(route.request.url):
                await route.continue_()
                return
            query = parse_qs(urlsplit(route.request.url).query)
            try:
                count = int(query.get('count', ['0'])[0])
            except ValueError:
                count = 0
            if stopped:
                await route.abort()
                return
            if self.observe:
                await self.observe(route.request)
            if self.max_requests and requested >= self.max_requests:
                await route.abort()
                # Pages prefetch while an accepted response is still being parsed.
                # Refuse the extra request without discarding that valid response.
                if not pending_responses:
                    queue.put_nowait(DataFetchError('页面请求次数达到本轮上限；已停止', code='request_budget_exceeded'))
                return
            if self.max_request_count and (count < 1 or count > self.max_request_count):
                stopped = True
                await route.abort()
                queue.put_nowait(DataFetchError(
                    f'页面原生请求 count={count} 超过本轮上限 {self.max_request_count}；发送前已拦截，未修改签名请求',
                    code='request_budget_exceeded'))
                return
            if kind == 'creator' and identity.isdigit():
                # Numeric URLs must resolve to the same public uid before accepting sec_uid.
                requested_sec = query.get('sec_user_id', [''])[0]
                if resolved_creator and requested_sec != resolved_creator:
                    await route.abort()
                    return
                resolved_creator = requested_sec
            requested += 1
            pending_responses += 1
            await route.continue_()

        async def receive(response):
            nonlocal stopped, pending_responses
            try:
                try:
                    body = await response.json()
                except Exception:
                    body = None
                body = validate_response(body, response.status)
                queue.put_nowait((body, parse_qs(urlsplit(response.url).query)))
            except Exception as exc:
                stopped = True
                queue.put_nowait(exc)
            finally:
                pending_responses = max(0, pending_responses - 1)

        def on_response(response):
            if matches(response.url):
                task = asyncio.create_task(receive(response))
                tasks.add(task)
                task.add_done_callback(tasks.discard)

        self.page.on('response', on_response)
        await self.page.route('**/aweme/v1/web/**', guard)
        seen = set()
        observed = set()
        page_number = 0
        replay_pages = 0

        async def resume(error):
            nonlocal stopped, replay_pages
            stopped = True
            if self.handoff and await self.handoff(error):
                stopped = False
                replay_pages = page_number
                while not queue.empty():
                    queue.get_nowait()
                await self.page.goto(url, wait_until='domcontentloaded', timeout=self.timeout * 1000)
                return True
            return False
        try:
            try:
                await self.page.goto(url, wait_until='domcontentloaded', timeout=self.timeout * 1000)
            except PlaywrightTimeoutError:
                pass  # A pending response may still be available; never reload/retry.
            while len(seen) < limit:
                try:
                    response = await asyncio.wait_for(queue.get(), timeout=self.timeout)
                except asyncio.TimeoutError:
                    if await self.challenge_visible():
                        error = DataFetchError('抖音显示人工验证；已停止，请在保留窗口完成验证', code='verify_required')
                        if await resume(error):
                            continue
                        raise error from None
                    raise DataFetchError('未收到页面自身的采集响应；已停止，请检查保留窗口（不会回退直调 API）') from None
                if isinstance(response, Exception):
                    if getattr(response, 'code', None) in ('verify_required', 'auth_required'):
                        if await resume(response):
                            continue
                    raise response
                body, query = response
                if await self.challenge_visible():
                    error = DataFetchError('抖音显示人工验证；已停止，请在保留窗口完成验证', code='verify_required')
                    if await resume(error):
                        continue
                    raise error
                page_number += 1
                has_more = body.get('has_more') in (1, '1', True)
                items = search_awemes(body) if kind == 'search' else body.get('aweme_list')
                if not isinstance(items, list):
                    raise DataFetchError('作者页面缺少 aweme_list 列表')
                if kind == 'creator':
                    for item in items:
                        if not isinstance(item, dict):
                            raise DataFetchError('作者作品不是有效 JSON 对象；已停止')
                        author = extract_author_identity(item)
                        expected_sec = query.get('sec_user_id', [''])[0]
                        if (identity.isdigit() and author['uid'] != identity) or (
                            not identity.isdigit() and author['sec_uid'] != identity
                        ) or (author['sec_uid'] and expected_sec != author['sec_uid']):
                            raise DataFetchError('作者作品归属与请求作者不一致；已停止，未保存错配作品')
                fresh = []
                for item in items:
                    if isinstance(item, dict) and item.get('aweme_id') and item['aweme_id'] not in observed:
                        fresh.append(item)
                        observed.add(item['aweme_id'])
                if not fresh and has_more:
                    if replay_pages:
                        replay_pages -= 1
                    else:
                        raise DataFetchError('页面分页未产生新作品；已停止，避免循环请求')
                if page_number >= start_page:
                    batch = []
                    for item in fresh:
                        if item['aweme_id'] in seen:
                            continue
                        seen.add(item['aweme_id'])
                        batch.append(item)
                        if len(seen) >= limit:
                            break
                    if batch:
                        if len(seen) >= limit or not has_more:
                            stopped = True
                        yield batch
                if len(seen) >= limit or not has_more:
                    if not seen:
                        raise DataFetchError('页面未返回可用作品，不能报告采集成功', code='empty_data')
                    break
                if self.max_requests and requested >= self.max_requests and not pending_responses and queue.empty():
                    raise DataFetchError('页面请求次数达到本轮上限；已保存已有作品并停止', code='request_budget_exceeded')
                await asyncio.sleep(random.uniform(*self.interval))
                # Scroll the page's actual scrollable container, not just window.
                await self.page.evaluate('''() => {
                    const els = [document.scrollingElement, ...document.querySelectorAll('main, [class], [id]')]
                        .filter(el => el && el.clientHeight > 200 && el.scrollHeight > el.clientHeight + 100 &&
                            /auto|scroll/.test(getComputedStyle(el).overflowY));
                    const el = els.sort((a,b) => b.clientHeight-a.clientHeight)[0] || document.scrollingElement;
                    el.scrollTop = el.scrollHeight;
                }''')
                await self.page.mouse.wheel(0, 900)
        finally:
            stopped = True
            self.page.remove_listener('response', on_response)
            if route_tasks:
                await asyncio.gather(*list(route_tasks), return_exceptions=True)
            await self.page.unroute('**/aweme/v1/web/**', guard)
            for task in list(tasks):
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

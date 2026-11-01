"""Native browser transport regressions; no platform traffic or credentials."""
import asyncio
from types import SimpleNamespace

import pytest

from media_platform.douyin.browser import DouyinBrowserCollector, SEARCH_PATH, POST_PATH, validate_response
from media_platform.douyin.exception import DataFetchError


class Page:
    def __init__(self, bodies, *, count=10, challenge=False, kind='search', identity='test'):
        self.bodies = iter(bodies)
        self.count = count
        self.challenge = challenge
        self.kind, self.identity = kind, identity
        self.listeners = {}
        self.routes = []
        self.wheels = []
        self.sent = 0
        self.aborted = 0
        self.mouse = SimpleNamespace(wheel=self.wheel)

    def on(self, event, callback):
        self.listeners[event] = callback

    def remove_listener(self, event, callback):
        assert self.listeners.pop(event) == callback

    async def route(self, pattern, callback):
        self.routes.append(callback)

    async def unroute(self, pattern, callback):
        self.routes.remove(callback)

    async def emit(self):
        body = next(self.bodies)
        path, key = (SEARCH_PATH, 'keyword') if self.kind == 'search' else (POST_PATH, 'sec_user_id')
        url = f'https://www.douyin.com{path}?{key}={self.identity}&count={self.count}'
        async def proceed():
            self.sent += 1
            async def json():
                return body
            self.listeners['response'](SimpleNamespace(url=url, status=200, json=json))
        async def abort():
            self.aborted += 1
        await self.routes[0](SimpleNamespace(request=SimpleNamespace(url=url), continue_=proceed, abort=abort))

    async def goto(self, *args, **kwargs):
        await self.emit()

    async def evaluate(self, script):
        return self.challenge if 'captcha' in script else None

    async def wheel(self, *args):
        self.wheels.append(args)
        await self.emit()


def body(ids, more=0):
    return {'status_code': 0, 'data': [{'aweme_info': {'aweme_id': i}} for i in ids], 'has_more': more}


async def run(page, limit=10, **kwargs):
    collector = DouyinBrowserCollector(page, interval=(0, 0), timeout=.01, **kwargs)
    return [item for batch in [b async for b in collector.collect('search', 'test', limit)] for item in batch]


@pytest.mark.asyncio
async def test_native_pagination_dedup_and_cap():
    page = Page([body(['1', '2'], 1), body(['2', '3', '4'], 1)])
    result = await run(page, limit=3)
    assert [x['aweme_id'] for x in result] == ['1', '2', '3']
    assert page.sent == 2 and len(page.wheels) == 1
    assert not page.routes and not page.listeners


@pytest.mark.asyncio
async def test_verification_stops_without_scroll():
    page = Page([{'data': [], 'search_nil_type': 'verify_check'}])
    with pytest.raises(DataFetchError) as caught:
        await run(page)
    assert caught.value.code == 'verify_required'
    assert page.sent == 1 and not page.wheels
    assert not page.routes and not page.listeners


@pytest.mark.asyncio
async def test_visible_challenge_stops_even_with_data():
    with pytest.raises(DataFetchError) as caught:
        await run(Page([body(['1'], 1)], challenge=True))
    assert caught.value.code == 'verify_required'


@pytest.mark.asyncio
async def test_oversized_request_aborted_before_send():
    page = Page([body(['1'])], count=15)
    with pytest.raises(DataFetchError) as caught:
        await run(page, max_request_count=10)
    assert caught.value.code == 'request_budget_exceeded'
    assert page.sent == 0 and page.aborted == 1 and not page.wheels


@pytest.mark.asyncio
async def test_no_progress_errors_instead_of_loop():
    page = Page([body(['1'], 1), body(['1'], 1)])
    with pytest.raises(DataFetchError, match='未产生新作品'):
        await run(page)
    assert page.sent == 2


@pytest.mark.asyncio
async def test_empty_response_is_not_success():
    with pytest.raises(DataFetchError) as caught:
        await run(Page([body([])]))
    assert caught.value.code == 'empty_data'


@pytest.mark.parametrize('payload,status,code', [
    ({'status_code': 2483}, 200, 'auth_required'),
    ({}, 429, 'rate_limited'),
    (None, 200, 'platform_response_error'),
    ({'status_code': 5}, 200, 'platform_response_error'),
    ({'data': {'search_nil_type': 'verify_check'}}, 200, 'verify_required'),
])
def test_browser_business_errors(payload, status, code):
    with pytest.raises(DataFetchError) as caught:
        validate_response(payload, status)
    assert caught.value.code == code


@pytest.mark.asyncio
async def test_core_browser_default_never_calls_direct_api(monkeypatch):
    import config
    from media_platform.douyin.core import DouYinCrawler
    monkeypatch.setattr(config, 'DY_REQUEST_MODE', 'browser')
    monkeypatch.setattr(config, 'KEYWORDS', 'test')
    monkeypatch.setattr(config, 'DY_CREATOR_ID_LIST', ['MS4wLjABAAAAexample'])
    crawler = DouYinCrawler()
    calls = []
    async def collect(kind, identity):
        calls.append((kind, identity))
    monkeypatch.setattr(crawler, '_browser_collect', collect)
    await crawler.search()
    await crawler.get_creators_and_videos()
    assert calls == [('search', 'test'), ('creator', 'MS4wLjABAAAAexample')]


@pytest.mark.asyncio
async def test_browser_error_preserves_window(monkeypatch):
    import config
    from media_platform.douyin.core import DouYinCrawler
    async def failed(*args, **kwargs):
        raise DataFetchError('challenge', code='verify_required')
        yield
    monkeypatch.setattr(DouyinBrowserCollector, 'collect', failed)
    crawler = DouYinCrawler()
    crawler.context_page = SimpleNamespace()
    crawler.cdp_manager = SimpleNamespace()
    with pytest.raises(DataFetchError):
        await crawler._browser_collect('search', 'test')
    assert crawler.preserve_browser and crawler.cdp_manager.preserve_browser


@pytest.mark.asyncio
async def test_skipped_pages_are_still_deduplicated():
    page = Page([body(['1', '2'], 1), body(['2', '3'], 0)])
    collector = DouyinBrowserCollector(page, interval=(0, 0), timeout=.01)
    batches = [b async for b in collector.collect('search', 'test', 10, start_page=2)]
    assert [a['aweme_id'] for b in batches for a in b] == ['3']


@pytest.mark.asyncio
async def test_manual_resume_requires_callback_and_retains_saved_ids():
    from unittest.mock import AsyncMock
    page = Page([body(['1'], 1), {'search_nil_type': 'verify_check'}, body(['1'], 1), body(['2'], 0)])
    handoff = AsyncMock(return_value=True)
    collector = DouyinBrowserCollector(page, interval=(0, 0), timeout=.01, handoff=handoff)
    batches = [b async for b in collector.collect('search', 'test', 2)]
    assert [a['aweme_id'] for b in batches for a in b] == ['1', '2']
    handoff.assert_awaited_once()
    assert page.sent == 4


@pytest.mark.asyncio
async def test_manual_resume_does_not_reset_request_budget():
    from unittest.mock import AsyncMock
    page = Page([{'search_nil_type': 'verify_check'}, body(['1'])])
    with pytest.raises(DataFetchError) as caught:
        await run(page, max_requests=1, handoff=AsyncMock(return_value=True))
    assert caught.value.code == 'request_budget_exceeded'
    assert page.sent == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('author,identity', [
    ({'sec_uid': 'wrong', 'uid': '123'}, 'expected'),
    ({'sec_uid': 'resolved', 'uid': '456'}, '123'),
])
async def test_creator_rejects_wrong_author_before_yield(author, identity):
    page = Page([{'aweme_list': [{'aweme_id': '1', 'author': author}], 'has_more': 0}], kind='creator', identity=identity)
    collector = DouyinBrowserCollector(page, timeout=.01)
    with pytest.raises(DataFetchError, match='归属'):
        await anext(collector.collect('creator', identity, 10))


@pytest.mark.asyncio
async def test_creator_native_data_preserves_author_and_limit():
    author = {'sec_uid': 'expected', 'uid': '123'}
    page = Page([{'aweme_list': [{'aweme_id': str(i), 'author': author} for i in range(5)], 'has_more': 1}], kind='creator', identity='expected')
    collector = DouyinBrowserCollector(page, timeout=.01)
    batches = [b async for b in collector.collect('creator', 'expected', 3)]
    assert len(batches[0]) == 3 and batches[0][0]['author'] == author
    assert page.sent == 1 and not page.wheels


@pytest.mark.asyncio
async def test_unsupported_filter_cannot_silently_return_unfiltered_data():
    page = Page([body(['1'])])
    collector = DouyinBrowserCollector(page)
    with pytest.raises(DataFetchError) as caught:
        await anext(collector.collect('search', 'test', 10, publish_time=7))
    assert caught.value.code == 'invalid_input' and page.sent == 0


@pytest.mark.asyncio
async def test_prefetch_budget_does_not_discard_pending_valid_response():
    class PrefetchPage(Page):
        prefetched = False

        async def emit(self):
            payload = next(self.bodies)
            url = f'https://www.douyin.com{SEARCH_PATH}?keyword=test&count=10'
            async def proceed():
                self.sent += 1
                async def json():
                    if not self.prefetched:
                        self.prefetched = True
                        await self.emit()
                    return payload
                self.listeners['response'](SimpleNamespace(url=url, status=200, json=json))
            async def abort():
                self.aborted += 1
            await self.routes[0](SimpleNamespace(request=SimpleNamespace(url=url), continue_=proceed, abort=abort))

    page = PrefetchPage([body(['1', '2'], 1), body(['3'], 0)])
    result = await run(page, limit=2, max_requests=1)
    assert [item['aweme_id'] for item in result] == ['1', '2']
    assert page.sent == 1 and page.aborted == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('answer,resumed', [('', True), ('q', False)])
async def test_terminal_handoff_requires_explicit_human_input(monkeypatch, answer, resumed):
    from unittest.mock import AsyncMock
    import config
    from media_platform.douyin.core import DouYinCrawler
    from media_platform.douyin import session_store
    monkeypatch.setattr(config, 'DY_MANUAL_WAIT', True)
    monkeypatch.setattr('sys.stdin', SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr('builtins.input', lambda: answer)
    save = AsyncMock()
    monkeypatch.setattr(session_store, 'save', save)
    crawler = DouYinCrawler()
    crawler.browser_context = object()
    crawler.dy_client = SimpleNamespace(pong=AsyncMock(return_value=True), update_cookies=AsyncMock())
    result = await crawler._manual_handoff(DataFetchError('verification', code='verify_required'))
    assert result is resumed
    assert save.await_count == int(resumed)
    assert crawler.dy_client.update_cookies.await_count == int(resumed)


@pytest.mark.asyncio
async def test_machine_handoff_does_not_read_stdin(monkeypatch):
    import config
    from media_platform.douyin.core import DouYinCrawler
    monkeypatch.setattr(config, 'DY_MANUAL_WAIT', True)
    monkeypatch.setattr('sys.stdin', SimpleNamespace(isatty=lambda: False))
    def forbidden():
        raise AssertionError('must not read stdin')
    monkeypatch.setattr('builtins.input', forbidden)
    assert not await DouYinCrawler()._manual_handoff(DataFetchError('verification', code='verify_required'))


@pytest.mark.asyncio
async def test_index_goto_uses_domcontentloaded_and_tolerates_timeout(monkeypatch):
    """Homepage load event often never fires; timeout must not abort detail startup."""
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError
    import config
    import media_platform.douyin.core as core
    from media_platform.douyin import session_store

    goto_kwargs = {}

    async def goto(url, **kwargs):
        goto_kwargs.update(kwargs)
        raise PlaywrightTimeoutError('Timeout 30000ms exceeded.')

    page = SimpleNamespace(
        goto=goto,
        bring_to_front=AsyncMock(),
        url='about:blank',
        evaluate=AsyncMock(return_value='UA'),
    )
    context = SimpleNamespace(pages=[], new_page=AsyncMock(return_value=page))

    @asynccontextmanager
    async def playwright():
        yield SimpleNamespace()

    crawler = core.DouYinCrawler()
    monkeypatch.setattr(core, 'async_playwright', playwright)
    monkeypatch.setattr(config, 'ENABLE_IP_PROXY', False)
    monkeypatch.setattr(config, 'ENABLE_CDP_MODE', True)
    monkeypatch.setattr(config, 'DY_REQUEST_MODE', 'browser')
    monkeypatch.setattr(config, 'CRAWLER_TYPE', 'detail')
    monkeypatch.setattr(config, 'DY_SPECIFIED_ID_LIST', [])
    monkeypatch.setattr(crawler, 'launch_browser_with_cdp', AsyncMock(return_value=context))
    monkeypatch.setattr(
        crawler,
        'create_douyin_client',
        AsyncMock(return_value=SimpleNamespace(pong=AsyncMock(return_value=True))),
    )
    get_awemes = AsyncMock()
    monkeypatch.setattr(crawler, 'get_specified_awemes', get_awemes)
    monkeypatch.setattr(session_store, 'restore', AsyncMock())

    await crawler.start()

    assert goto_kwargs.get('wait_until') == 'domcontentloaded'
    assert goto_kwargs.get('timeout') == 30000
    get_awemes.assert_awaited_once()

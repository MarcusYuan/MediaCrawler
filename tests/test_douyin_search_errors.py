"""Offline regressions: business errors must not become successful CLI output."""
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

import main
import media_platform.douyin.client as client_module
from media_platform.douyin.client import DouYinClient
from media_platform.douyin.core import DouYinCrawler
from media_platform.douyin.exception import DataFetchError
from tools import box_contract


@pytest.mark.asyncio
@pytest.mark.parametrize('status,body,code', [
    (200, '{"status_code":2483,"status_msg":"请先登录，再继续搜索吧"}', 'auth_required'),
    (200, '', 'platform_response_error'),
    (200, 'blocked', 'platform_response_error'),
    (200, '[]', 'platform_response_error'),
    (200, '{"status_code":999,"status_msg":"verification required"}', 'platform_response_error'),
    (403, 'Blocked by ArgusSecurityPlugin', 'platform_response_error'),
    (429, '', 'rate_limited'),
])
async def test_rejected_responses(monkeypatch, status, body, code):
    @asynccontextmanager
    async def fake_client(**kwargs):
        async def request(*args, **kwargs):
            return httpx.Response(status, text=body)
        yield SimpleNamespace(request=request)
    monkeypatch.setattr(client_module, 'make_async_client', fake_client)
    client = DouYinClient(headers={}, playwright_page=None, cookie_dict={})
    with pytest.raises(DataFetchError) as caught:
        await client.request('GET', 'https://www.douyin.com/aweme/v1/web/general/search/single/')
    assert caught.value.code == code
    assert 'HTTP' in str(caught.value)
    if code == 'auth_required':
        assert '2483' in str(caught.value)
        assert '需要用户扫码' in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('data', [None, [], [{'unknown_card': True}]])
async def test_no_results_cannot_succeed(monkeypatch, data):
    monkeypatch.setattr(main.config, 'DY_REQUEST_MODE', 'api')
    monkeypatch.setattr(main.config, 'KEYWORDS', 'test')
    monkeypatch.setattr(main.config, 'CRAWLER_MAX_NOTES_COUNT', 3)
    async def search(**kwargs):
        return {'data': data, 'status_code': 0}
    crawler = DouYinCrawler()
    crawler.dy_client = SimpleNamespace(search_info_by_keyword=search)
    with pytest.raises(DataFetchError):
        await crawler.search()


@pytest.mark.asyncio
async def test_small_limit_and_mix_cards(monkeypatch):
    monkeypatch.setattr(main.config, 'DY_REQUEST_MODE', 'api')
    monkeypatch.setattr(main.config, 'KEYWORDS', 'test')
    monkeypatch.setattr(main.config, 'START_PAGE', 1)
    monkeypatch.setattr(main.config, 'CRAWLER_MAX_NOTES_COUNT', 3)
    requests, stored = [], []
    async def search(**kwargs):
        requests.append(kwargs)
        return {'data': [{'aweme_mix_info': {'mix_items': None}}] + [
            {'aweme_info': {'aweme_id': str(i)}} for i in range(10)
        ], 'has_more': 1}
    async def store(aweme_item):
        stored.append(aweme_item)
    async def noop(*args, **kwargs):
        pass
    monkeypatch.setattr('media_platform.douyin.core.douyin_store.update_douyin_aweme', store)
    crawler = DouYinCrawler()
    crawler.dy_client = SimpleNamespace(search_info_by_keyword=search)
    monkeypatch.setattr(crawler, 'download_media', noop)
    monkeypatch.setattr(crawler, 'batch_get_note_comments', noop)
    await crawler.search()
    assert len(requests) == 1
    assert requests[0]['count'] == 3
    assert requests[0]['offset'] == 0
    assert len(stored) == 3
    assert main.config.CRAWLER_MAX_NOTES_COUNT == 3


@pytest.mark.asyncio
async def test_cli_auth_error_envelope(monkeypatch, capsys):
    monkeypatch.setattr(main.config, 'PLATFORM', 'dy')
    monkeypatch.setattr(box_contract, 'MACHINE_MODE', True)
    monkeypatch.setattr(box_contract, '_ENVELOPE_EMITTED', False)
    monkeypatch.setattr(box_contract, 'existing_browser_reachable', lambda: False)
    monkeypatch.setattr(box_contract, 'has_login_profile', lambda p: True)
    monkeypatch.setattr(box_contract, 'snapshot_output_files', lambda *a: {})
    async def start():
        raise DataFetchError('HTTP 200 status_code=2483: 需要用户扫码', code='auth_required')
    monkeypatch.setattr(main.CrawlerFactory, 'create_crawler', lambda **kw: SimpleNamespace(start=start))
    with pytest.raises(SystemExit) as caught:
        await main._run_crawl_json()
    assert caught.value.code == 4
    import json
    envelope = json.loads(capsys.readouterr().out)
    assert envelope['ok'] is False
    assert envelope['error']['code'] == 'auth_required'
    assert '2483' in envelope['error']['message']


@pytest.mark.asyncio
async def test_partial_browser_results_are_reported_on_verification(monkeypatch, capsys):
    monkeypatch.setattr(main.config, 'PLATFORM', 'dy')
    monkeypatch.setattr(box_contract, 'MACHINE_MODE', True)
    monkeypatch.setattr(box_contract, '_ENVELOPE_EMITTED', False)
    monkeypatch.setattr(box_contract, 'has_login_profile', lambda p: True)
    monkeypatch.setattr(box_contract, 'snapshot_output_files', lambda *a: {})
    outputs = [{'path': '/synthetic/search.jsonl', 'items_added': 3}]
    monkeypatch.setattr(box_contract, 'collect_new_files', lambda *a: outputs)
    async def start():
        raise DataFetchError('请人工验证', code='verify_required')
    monkeypatch.setattr(main.CrawlerFactory, 'create_crawler', lambda **kw: SimpleNamespace(start=start, preserve_browser=True))
    with pytest.raises(SystemExit) as caught:
        await main._run_crawl_json()
    assert caught.value.code == 7
    import json
    envelope = json.loads(capsys.readouterr().out)
    assert envelope['ok'] is False
    assert envelope['result']['total_items_added'] == 3
    assert envelope['result']['outputs'] == outputs
    assert envelope['result']['completed'] is False
    assert envelope['result']['browser_kept_open'] is True


@pytest.mark.asyncio
@pytest.mark.parametrize('session_present', [False, True])
async def test_stale_login_marker_does_not_skip_qr(monkeypatch, session_present):
    async def evaluate(expression):
        return {'HasUserLogin': '1'}
    async def cookies(*args, **kwargs):
        return '', {'sessionid': 'test'} if session_present else {}
    monkeypatch.setattr(client_module.utils, 'convert_browser_context_cookies', cookies)
    page = SimpleNamespace(evaluate=evaluate, url='https://www.douyin.com/jingxuan')
    client = DouYinClient(headers={}, playwright_page=page, cookie_dict={})
    assert await client.pong(SimpleNamespace(pages=[page])) is session_present

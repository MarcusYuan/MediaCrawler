"""Offline-only routing, receipts, pacing and manual verification regressions."""
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import config
import main
from media_platform.douyin.author import extract_author_identity
from media_platform.douyin.client import DouYinClient
from media_platform.douyin.exception import DataFetchError
from tools import box_contract
from tools.async_file_writer import AsyncFileWriter
from var import crawler_type_var


@pytest.mark.asyncio
@pytest.mark.parametrize('fmt', ['json', 'jsonl', 'csv'])
async def test_receipts_use_actual_writer(tmp_path, monkeypatch, fmt):
    monkeypatch.setattr(config, 'SAVE_DATA_PATH', str(tmp_path))
    writer = AsyncFileWriter('douyin', 'search')
    write = {'json': writer.write_single_item_to_json, 'jsonl': writer.write_to_jsonl, 'csv': writer.write_to_csv}[fmt]
    await write({'title': '第一行\n第二行'}, 'contents')
    before = box_contract.snapshot_output_files('dy', 'search')
    await write({'title': '新增\n多行'}, 'contents')
    await write({'title': '新文件'}, 'creators')
    outputs = box_contract.collect_new_files('dy', 'search', before)
    assert sum(x['items_added'] for x in outputs) == 2
    assert all('/douyin/' in x['path'] for x in outputs)


@pytest.mark.parametrize('aweme,sec,uid', [
    ({'author': {'sec_uid': 'MS4w-test', 'uid': '123'}}, 'MS4w-test', '123'),
    ({'author': None, 'share_info': {'share_url': 'https://www.douyin.com/share/user/MS4w-share'}}, 'MS4w-share', ''),
    ({'author': {'uid': '123'}, 'share_url': 'https://www.douyin.com/video/9?sec_user_id=MS4w-query'}, 'MS4w-query', '123'),
    ({'author_uid': 123}, '', '123'),
    ({'share_url': 'https://evil.test/user/fake'}, '', ''),
])
def test_author_routing(aweme, sec, uid):
    result = extract_author_identity(aweme)
    assert result['sec_uid'] == sec
    assert result['uid'] == uid
    assert result['creator_id'] == (sec or uid)


@pytest.mark.asyncio
async def test_stored_search_author_retains_routing(monkeypatch):
    import store.douyin as store
    saved = AsyncMock()
    monkeypatch.setattr(store.DouyinStoreFactory, 'create_store', lambda: SimpleNamespace(store_content=saved))
    await store.update_douyin_aweme({'aweme_id': '1', 'author': {'uid': '123', 'sec_uid': 'MS4w-test'}})
    item = saved.call_args.kwargs['content_item']
    assert item['sec_uid'] == 'MS4w-test'
    assert item['creator_url'].endswith('/user/MS4w-test')


@pytest.mark.asyncio
@pytest.mark.parametrize('response', [
    {'search_nil_type': 'verify_check', 'data': []},
    {'business_config': {'search_nil_type': 'verify_check'}, 'data': None},
])
async def test_verify_required_envelope(monkeypatch, capsys, response):
    monkeypatch.setattr(box_contract, 'MACHINE_MODE', True)
    monkeypatch.setattr(box_contract, '_ENVELOPE_EMITTED', False)
    monkeypatch.setattr(box_contract, 'existing_browser_reachable', lambda: False)
    monkeypatch.setattr(box_contract, 'has_login_profile', lambda p: True)
    monkeypatch.setattr(config, 'PLATFORM', 'dy')
    monkeypatch.setattr(config, 'SAVE_DATA_OPTION', 'jsonl')
    async def start():
        DouYinClient.check_verification(response)
    monkeypatch.setattr(main.CrawlerFactory, 'create_crawler', lambda **k: SimpleNamespace(start=start))
    with pytest.raises(SystemExit) as caught:
        await main._run_crawl_json()
    assert caught.value.code == 7
    envelope = json.loads(capsys.readouterr().out)
    assert envelope['ok'] is False
    assert envelope['error']['code'] == 'verify_required'
    assert 'verify --platform dy' in envelope['error']['message']


@pytest.mark.asyncio
async def test_creator_page_pacing(monkeypatch):
    import media_platform.douyin.client as module
    monkeypatch.setattr(config, 'CRAWLER_MAX_SLEEP_SEC', 2)
    monkeypatch.setattr(module.random, 'uniform', lambda a,b: 0.75)
    sleep = AsyncMock()
    monkeypatch.setattr(module.asyncio, 'sleep', sleep)
    client = DouYinClient(headers={}, playwright_page=None, cookie_dict={})
    client.get_user_aweme_posts = AsyncMock(side_effect=[
        {'has_more': 1, 'max_cursor': 'next', 'aweme_list': [{'aweme_id': '1'}]},
        {'has_more': 0, 'max_cursor': 'end', 'aweme_list': []},
    ])
    assert len(await client.get_all_user_aweme_posts('MS4w-test')) == 1
    sleep.assert_awaited_once_with(2.75)


@pytest.mark.asyncio
async def test_verify_browser_lifecycle(monkeypatch):
    import playwright.async_api as api
    from media_platform.douyin import session_store
    events = []
    async def restore(context): events.append('restore')
    async def save(context): events.append('save')
    async def close(): events.append('close')
    async def confirm(): events.append('confirm')
    async def goto(url): events.append(url)
    page = SimpleNamespace(goto=goto, bring_to_front=AsyncMock(), url='https://www.douyin.com/search/kept')
    context = SimpleNamespace(pages=[page], new_page=AsyncMock(return_value=page))
    async def launch(*a, **k):
        assert k['headless'] is False
        assert config.CDP_CONNECT_EXISTING is False
        return context
    @asynccontextmanager
    async def playwright(): yield SimpleNamespace()
    crawler = SimpleNamespace(launch_browser_with_cdp=launch, close=close, cdp_manager=None, browser_runtime=None)
    monkeypatch.setattr(main, 'DouYinCrawler', lambda: crawler)
    monkeypatch.setattr(api, 'async_playwright', playwright)
    monkeypatch.setattr(session_store, 'restore', restore)
    monkeypatch.setattr(session_store, 'save', save)
    monkeypatch.setattr(session_store, 'confirm_database', confirm)
    monkeypatch.setattr('media_platform.douyin.login_state.has_login_session', AsyncMock(return_value=True))
    monkeypatch.setattr(session_store.asyncio, 'sleep', AsyncMock())
    monkeypatch.setattr('builtins.input', lambda: events.append('enter'))
    monkeypatch.setattr(box_contract, 'MACHINE_MODE', False)
    # Restore every config field mutated by the command after this test.
    for name in ('PLATFORM','CRAWLER_TYPE','ENABLE_CDP_MODE','CDP_CONNECT_EXISTING','SAVE_LOGIN_STATE','AUTO_CLOSE_BROWSER','HEADLESS','CDP_HEADLESS','DY_REQUEST_MODE'):
        monkeypatch.setattr(config, name, getattr(config, name))
    await main._run_verify({'keyword': '中文'})
    assert events == ['restore', 'enter', 'save']
    page.bring_to_front.assert_awaited_once()
    context.new_page.assert_not_awaited()

@pytest.mark.asyncio
async def test_http_verify_marker_precedes_empty_data(monkeypatch):
    import httpx
    import media_platform.douyin.client as module
    @asynccontextmanager
    async def fake_client(**kwargs):
        async def request(*a, **k):
            return httpx.Response(200, json={'status_code': 0, 'data': [], 'log_pb': {'search_nil_type': 'verify_check'}})
        yield SimpleNamespace(request=request)
    monkeypatch.setattr(module, 'make_async_client', fake_client)
    client = DouYinClient(headers={}, playwright_page=None, cookie_dict={})
    with pytest.raises(DataFetchError) as caught:
        await client.request('GET', 'https://www.douyin.com/aweme/v1/web/general/search/single/')
    assert caught.value.code == 'verify_required'


@pytest.mark.asyncio
async def test_numeric_creator_id_resolves_before_posts(monkeypatch):
    monkeypatch.setattr(config, 'DY_REQUEST_MODE', 'api')
    from media_platform.douyin.core import DouYinCrawler
    import media_platform.douyin.core as module
    monkeypatch.setattr(config, 'DY_CREATOR_ID_LIST', ['123'])
    crawler = DouYinCrawler()
    crawler.dy_client = SimpleNamespace(
        get_user_info=AsyncMock(return_value={'user': {'sec_uid': 'MS4w-resolved'}}),
        get_all_user_aweme_posts=AsyncMock(return_value=[]))
    monkeypatch.setattr(module.douyin_store, 'save_creator', AsyncMock())
    monkeypatch.setattr(crawler, 'batch_get_note_comments', AsyncMock())
    await crawler.get_creators_and_videos()
    assert crawler.dy_client.get_all_user_aweme_posts.call_args.kwargs['sec_user_id'] == 'MS4w-resolved'

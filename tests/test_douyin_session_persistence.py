"""Offline persistence regressions: synthetic cookies, SQLite and mocked CDP only."""
import json
import os
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from media_platform.douyin import session_store as store
from tools.box_contract import BoxCliError, login_profile_paths
from tools.cdp_browser import CDPBrowserManager


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(store.Path, 'home', lambda: tmp_path)
    return tmp_path


def cookie(name='sessionid', domain='.douyin.com', expires=-1):
    return dict(name=name, value='synthetic-only', domain=domain, path='/', expires=expires,
                httpOnly=True, secure=True, sameSite='Lax')


@pytest.mark.asyncio
async def test_atomic_private_filtered_backup_and_restore(home):
    context = SimpleNamespace(cookies=AsyncMock(return_value=[cookie(), cookie(domain='.xhs.example'), cookie(expires=1)]),
                              add_cookies=AsyncMock())
    path = await store.save(context)
    assert path.stat().st_mode & 0o777 == 0o600
    saved = json.loads(path.read_text())['cookies']
    assert saved == [cookie()]
    context.cookies.return_value = []
    assert await store.restore(context)
    context.add_cookies.assert_awaited_once_with(saved)
    context.cookies.return_value = [cookie()]
    assert not await store.restore(context)
    context.cookies.return_value = []
    with pytest.raises(BoxCliError):
        await store.save(context)
    assert json.loads(path.read_text())['cookies'] == saved


@pytest.mark.asyncio
async def test_no_restore_expired_or_foreign_backup(home):
    context = SimpleNamespace(cookies=AsyncMock(return_value=[]), add_cookies=AsyncMock())
    assert not await store.restore(context)
    path = store.cookie_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'cookies': [cookie(expires=1), cookie(domain='douyin.com.evil.test')]}))
    assert not await store.restore(context)
    context.add_cookies.assert_not_awaited()
    path.write_text('broken')
    with pytest.raises(BoxCliError, match='备份损坏'):
        await store.restore(context)


def test_database_checks_encrypted_session_domain_and_expiry(home):
    profile = store.profile_path()
    assert not store.database_has_session()
    db = profile / 'Default/Cookies'
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE cookies(host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB, expires_utc INTEGER)')
        for host, expiry in [('douyin.com.evil.test', 0), ('.douyin.com', 1)]:
            conn.execute('INSERT INTO cookies VALUES (?, ?, ?, ?, ?)', (host, 'sessionid', '', b'encrypted', expiry))
    assert not store.database_has_session()
    with sqlite3.connect(db) as conn:
        conn.execute('INSERT INTO cookies VALUES (?, ?, ?, ?, ?)', ('.douyin.com', 'sessionid', '', b'encrypted', 0))
    assert store.database_has_session()


def test_source_frozen_and_cwd_share_profile(home, monkeypatch, tmp_path):
    expected = str(store.profile_path())
    for frozen in (True, False):
        monkeypatch.setattr('tools.app_paths.is_frozen', lambda: frozen)
        monkeypatch.chdir(tmp_path)
        assert login_profile_paths('dy') == [expected]
    assert store.cookie_path().parent == store.profile_path().parent


@pytest.mark.asyncio
async def test_export_wait_close_verify_order(monkeypatch):
    order = []
    async def record(name):
        order.append(name)
    monkeypatch.setattr(store, 'save', lambda context: record('save'))
    monkeypatch.setattr(store.asyncio, 'sleep', lambda seconds: record(('sleep', seconds)))
    monkeypatch.setattr(store, 'confirm_database', lambda: record('verify'))
    await store.finish_login(object(), lambda: record('close'))
    assert order == ['save', ('sleep', 5), 'save', 'close', 'verify']


@pytest.mark.asyncio
async def test_database_failure_is_not_login_success(monkeypatch):
    monkeypatch.setattr(store, 'database_has_session', lambda: False)
    monkeypatch.setattr(store.asyncio, 'sleep', AsyncMock())
    with pytest.raises(BoxCliError, match='未确认写入'):
        await store.confirm_database()


@pytest.mark.asyncio
async def test_cdp_normal_close_not_disconnect_or_kill():
    manager = CDPBrowserManager()
    manager._douyin_owned = True
    session = SimpleNamespace(send=AsyncMock())
    browser = SimpleNamespace(new_browser_cdp_session=AsyncMock(return_value=session), close=AsyncMock())
    manager.browser = browser
    context = SimpleNamespace(close=AsyncMock())
    manager.browser_context = context
    process = Mock()
    manager.launcher.browser_process = process
    manager.launcher.cleanup = Mock()
    await manager.cleanup(force=True)
    session.send.assert_awaited_once_with('Browser.close')
    process.wait.assert_called_once_with(timeout=15)
    context.close.assert_not_awaited()
    browser.close.assert_not_awaited()
    manager.launcher.cleanup.assert_not_called()
    assert manager.launcher.browser_process is None
    await manager.cleanup(force=True)  # idempotent


@pytest.mark.asyncio
async def test_no_incognito_fallback():
    manager = CDPBrowserManager()
    manager._douyin_owned = True
    manager.browser = SimpleNamespace(contexts=[], new_context=AsyncMock())
    with pytest.raises(RuntimeError, match='incognito'):
        await manager._create_browser_context()
    manager.browser.new_context.assert_not_awaited()


@pytest.mark.asyncio
async def test_crawler_persists_before_playwright_exits(home, monkeypatch):
    from media_platform.douyin import core
    state = {'connected': False}
    order = []

    class Driver:
        async def __aenter__(self):
            state['connected'] = True
            return SimpleNamespace()

        async def __aexit__(self, *args):
            state['connected'] = False
            order.append('disconnect')

    page = SimpleNamespace(goto=AsyncMock())
    context = SimpleNamespace(new_page=AsyncMock(return_value=page))
    client = SimpleNamespace(pong=AsyncMock(return_value=True))
    crawler = core.DouYinCrawler()
    monkeypatch.setattr(core, 'async_playwright', Driver)
    monkeypatch.setattr(core.config, 'ENABLE_IP_PROXY', False)
    monkeypatch.setattr(core.config, 'ENABLE_CDP_MODE', True)
    monkeypatch.setattr(core.config, 'CRAWLER_TYPE', 'login')
    monkeypatch.setattr(crawler, 'launch_browser_with_cdp', AsyncMock(return_value=context))
    monkeypatch.setattr(crawler, 'create_douyin_client', AsyncMock(return_value=client))

    async def restore(ctx):
        assert page.goto.await_count == 0
        order.append('restore')

    async def finish(ctx, close):
        assert state['connected']
        order.append('persist-close-verify')

    monkeypatch.setattr(store, 'restore', restore)
    monkeypatch.setattr(store, 'finish_login', finish)
    await crawler.start()
    assert order == ['restore', 'persist-close-verify', 'disconnect']
    assert crawler.login_verified

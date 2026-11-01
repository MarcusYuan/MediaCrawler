"""Offline ownership and locking checks for the dedicated Chrome session."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from media_platform.douyin import runtime
from tools.box_contract import BoxCliError


@pytest.fixture
def profile(tmp_path, monkeypatch):
    path = tmp_path / 'cdp_dy_user_data_dir'
    monkeypatch.setattr(runtime, 'profile_path', lambda: path)
    return path


def test_only_one_task_can_control_profile_and_lock_releases(profile):
    first, second = runtime.DouyinBrowserRuntime(), runtime.DouyinBrowserRuntime()
    first.acquire()
    with pytest.raises(BoxCliError, match='占用'):
        second.acquire()
    first.release()
    second.acquire()
    second.release()


@pytest.mark.asyncio
async def test_reconnect_only_to_recorded_browser_identity(profile, monkeypatch):
    endpoint = 'ws://127.0.0.1:9233/devtools/browser/same'
    profile.with_suffix('.runtime.json').write_text(json.dumps({'profile': str(profile), 'port': 9233, 'endpoint': endpoint.replace('127.0.0.1', 'localhost')}))
    async def handler(request):
        return httpx.Response(200, json={'webSocketDebuggerUrl': endpoint})
    original = httpx.AsyncClient
    monkeypatch.setattr(runtime.httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    context = SimpleNamespace()
    browser = SimpleNamespace(contexts=[context])
    playwright = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser)))
    session = runtime.DouyinBrowserRuntime()
    manager = await session.connect(playwright)
    assert manager.browser_context is context and manager.preserve_browser
    playwright.chromium.connect_over_cdp.assert_awaited_once_with('http://127.0.0.1:9233')
    session.release()


@pytest.mark.asyncio
async def test_recycled_port_cannot_attach_to_other_platform(profile, monkeypatch):
    profile.with_suffix('.runtime.json').write_text(json.dumps({'profile': str(profile), 'port': 9233, 'endpoint': 'expected'}))
    async def handler(request):
        return httpx.Response(200, json={'webSocketDebuggerUrl': 'different-browser'})
    original = httpx.AsyncClient
    monkeypatch.setattr(runtime.httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    playwright = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock()))
    session = runtime.DouyinBrowserRuntime()
    with pytest.raises(BoxCliError, match='其他浏览器'):
        await session.connect(playwright)
    playwright.chromium.connect_over_cdp.assert_not_awaited()
    assert session.lock is None


@pytest.mark.asyncio
async def test_corrupt_registry_does_not_start_or_attach_browser(profile):
    profile.with_suffix('.runtime.json').write_text('{invalid')
    playwright = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=AsyncMock()))
    session = runtime.DouyinBrowserRuntime()
    with pytest.raises(BoxCliError, match='记录不可读'):
        await session.connect(playwright)
    assert session.lock is None
    playwright.chromium.connect_over_cdp.assert_not_awaited()

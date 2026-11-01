"""Offline regression for the 06:03 stale-marker / missing-session login."""
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from tenacity import RetryError, stop_after_attempt, wait_none

from media_platform.douyin.client import DouYinClient
from media_platform.douyin.login import DouYinLogin
from media_platform.douyin.login_state import DOUYIN_COOKIE_URLS
from tools.box_contract import BoxCliError


def page(marker='1', url='https://www.douyin.com/jingxuan'):
    return SimpleNamespace(url=url, evaluate=AsyncMock(return_value={'HasUserLogin': marker}))


@pytest.mark.asyncio
@pytest.mark.parametrize('session', ['sessionid', 'sessionid_ss', 'sid_tt', None])
async def test_login_and_pong_share_session_requirement(monkeypatch, session):
    p = page()
    context = SimpleNamespace(pages=[p])
    cookies = {session: 'dummy'} if session else {}
    convert = AsyncMock(return_value=('', cookies))
    monkeypatch.setattr('tools.utils.convert_browser_context_cookies', convert)
    login = DouYinLogin('qrcode', context, p)
    client = DouYinClient(headers={}, playwright_page=p, cookie_dict={})
    assert await inspect.unwrap(login.check_login_state)(login) is bool(session)
    assert await client.pong(context) is bool(session)
    assert all(call.kwargs['urls'] == DOUYIN_COOKIE_URLS for call in convert.call_args_list)


@pytest.mark.asyncio
async def test_redirect_error_and_unrelated_origin_do_not_satisfy_marker(monkeypatch):
    p = page(url='https://notdouyin.com')
    redirect = page()
    redirect.evaluate.side_effect = RuntimeError('Execution context destroyed')
    context = SimpleNamespace(pages=[p, redirect])
    monkeypatch.setattr('tools.utils.convert_browser_context_cookies', AsyncMock(return_value=('', {'sid_tt':'dummy'})))
    client = DouYinClient(headers={}, playwright_page=redirect, cookie_dict={})
    assert await client.pong(context) is False
    p.evaluate.assert_not_awaited()


@pytest.mark.asyncio
async def test_login_waits_for_cookie_after_stale_marker(monkeypatch):
    p = page()
    context = SimpleNamespace(pages=[p])
    convert = AsyncMock(side_effect=[('', {}), ('', {'sessionid': 'dummy'})])
    monkeypatch.setattr('tools.utils.convert_browser_context_cookies', convert)
    login = DouYinLogin('qrcode', context, p)
    poll = login.check_login_state.retry_with(stop=stop_after_attempt(2), wait=wait_none())
    assert await poll(login) is True
    assert convert.await_count == 2


@pytest.mark.asyncio
async def test_begin_waits_and_rechecks_without_automatic_slider(monkeypatch):
    login = DouYinLogin('qrcode', SimpleNamespace(pages=[]), page())
    monkeypatch.setattr(login, 'popup_login_dialog', AsyncMock())
    monkeypatch.setattr(login, 'login_by_qrcode', AsyncMock())
    check = AsyncMock(return_value=True)
    monkeypatch.setattr(login, 'check_login_state', check)
    slider = AsyncMock(side_effect=AssertionError('must be manual'))
    monkeypatch.setattr(login, 'check_page_display_slider', slider)
    sleep = AsyncMock()
    monkeypatch.setattr('media_platform.douyin.login.asyncio.sleep', sleep)
    await login.begin()
    assert check.await_count == 2
    sleep.assert_awaited_once_with(5)
    slider.assert_not_awaited()


@pytest.mark.asyncio
async def test_timeout_is_error_not_successful_system_exit(monkeypatch):
    login = DouYinLogin('qrcode', SimpleNamespace(pages=[]), page())
    monkeypatch.setattr(login, 'popup_login_dialog', AsyncMock())
    monkeypatch.setattr(login, 'login_by_qrcode', AsyncMock())
    monkeypatch.setattr(login, 'check_login_state', AsyncMock(side_effect=RetryError(None)))
    with pytest.raises(BoxCliError, match='登录未完成') as caught:
        await login.begin()
    assert caught.value.code == 'auth_required'


@pytest.mark.asyncio
async def test_upstream_headers_and_refresh_follow_current_cookies(monkeypatch):
    client = DouYinClient(headers={}, playwright_page=None, cookie_dict={'UIFID_TEMP': 'temp'})
    assert client.headers['x-tt-argus'] == '1'
    assert client.headers['uifid'] == 'temp'
    convert = AsyncMock(return_value=('sessionid=dummy;UIFID=new', {'sessionid': 'dummy', 'UIFID': 'new'}))
    monkeypatch.setattr('tools.utils.convert_browser_context_cookies', convert)
    await client.update_cookies(SimpleNamespace())
    assert convert.call_args.kwargs['urls'] == DOUYIN_COOKIE_URLS
    assert client.headers['uifid'] == 'new'
    assert client.cookie_dict['sessionid'] == 'dummy'
    convert.return_value = ('', {})
    await client.update_cookies(SimpleNamespace())
    assert 'uifid' not in client.headers
    assert client.headers['Cookie'] == ''


def test_explicit_gateway_headers_preserved():
    client = DouYinClient(headers={'x-tt-argus':'explicit', 'uifid':'explicit'}, playwright_page=None, cookie_dict={'UIFID':'cookie'})
    assert client.headers['x-tt-argus'] == 'explicit'
    assert client.headers['uifid'] == 'explicit'

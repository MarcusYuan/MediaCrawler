"""Login must consume Douyin's live-context result, not pong after disconnect."""
import asyncio
from types import SimpleNamespace

import pytest
import main


@pytest.mark.parametrize('verified', [True, False])
def test_douyin_login_uses_live_context_result(monkeypatch, verified):
    class FakeCrawler:
        def __init__(self):
            self.dy_client = SimpleNamespace(pong=self.pong)

        async def pong(self, browser_context):
            raise AssertionError('pong must not run after start() disconnected')

        async def start(self):
            self.login_verified = verified

    class AuthRequired(Exception):
        pass

    monkeypatch.setattr(main.config, 'PLATFORM', 'dy')
    monkeypatch.setattr(main.CrawlerFactory, 'create_crawler', lambda **kw: FakeCrawler())
    monkeypatch.setattr(main.box_contract, 'MACHINE_MODE', True)
    monkeypatch.setattr(main.box_contract, 'login_profile_paths', lambda platform: [])
    results = []
    monkeypatch.setattr(main.box_contract, 'output_envelope', lambda **kw: results.append(kw))

    def fail(code, message, **kw):
        assert code == 'auth_required'
        raise AuthRequired(message)

    monkeypatch.setattr(main.box_contract, 'fail_exit', fail)
    if verified:
        asyncio.run(main._run_login({'lt': 'qrcode'}))
        assert results[0]['result']['login_verified'] is True
        assert results[0]['result']['api_verified'] is None
    else:
        with pytest.raises(AuthRequired):
            asyncio.run(main._run_login({'lt': 'qrcode'}))
        assert results == []

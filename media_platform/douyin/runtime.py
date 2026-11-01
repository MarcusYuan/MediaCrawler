"""A dedicated headed Chrome, shared across CLI runs and locked per task."""
import json
import os
from urllib.parse import urlsplit

import httpx

import config
from tools.box_contract import BoxCliError
from tools.cdp_browser import CDPBrowserManager
from .session_store import profile_path


class DouyinBrowserRuntime:
    def __init__(self):
        self.lock = None
        self.manager = None

    def acquire(self):
        root = profile_path().parent
        root.mkdir(parents=True, exist_ok=True)
        self.lock = open(root / 'douyin-task.lock', 'a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                self.lock.write(b'0')
                self.lock.flush()
                self.lock.seek(0)
                msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lock.close()
            self.lock = None
            raise BoxCliError('invalid_input', '已有抖音任务占用专用浏览器；请先完成或停止该任务') from None

    def release(self):
        if self.lock:
            self.lock.close()  # OS releases the advisory lock, including on process exit.
            self.lock = None

    async def connect(self, playwright):
        self.acquire()
        self.manager = manager = CDPBrowserManager()
        record_path = profile_path().with_suffix('.runtime.json')
        try:
            try:
                record = json.loads(record_path.read_text()) if record_path.exists() else {}
            except (OSError, ValueError):
                raise BoxCliError('invalid_input', '抖音浏览器实例记录不可读；请先检查专用 Chrome，避免重复启动同一 profile') from None
            if not isinstance(record, dict):
                raise BoxCliError('invalid_input', '抖音浏览器实例记录格式错误；拒绝连接未知浏览器')
            port = record.get('port')
            if record.get('profile') == str(profile_path()) and isinstance(port, int) and 1 <= port <= 65535:
                try:
                    async with httpx.AsyncClient(trust_env=False) as client:
                        response = await client.get(f'http://127.0.0.1:{port}/json/version', timeout=2)
                        endpoint = response.json()['webSocketDebuggerUrl']
                except (httpx.HTTPError, ValueError, KeyError):
                    endpoint = None
                if endpoint:
                    # /json/version reflects the HTTP Host: localhost and 127.0.0.1
                    # can name the same browser. Compare the browser UUID path.
                    expected = urlsplit(record.get('endpoint', ''))
                    actual = urlsplit(endpoint)
                    if not expected.path.startswith('/devtools/browser/') or actual.path != expected.path:
                        raise BoxCliError('invalid_input', '抖音调试端口已被其他浏览器占用；拒绝连接，请检查专用 Chrome')
                    manager.debug_port = port
                    manager.browser = await playwright.chromium.connect_over_cdp(f'http://127.0.0.1:{port}')
                    manager._douyin_owned = True
                    manager.browser_context = await manager._create_browser_context()
                    manager.preserve_browser = True
                    return manager

            # Never attach to the generic 9222 browser or change another platform's profile.
            previous_port, previous_existing = config.CDP_DEBUG_PORT, config.CDP_CONNECT_EXISTING
            config.CDP_DEBUG_PORT, config.CDP_CONNECT_EXISTING = 9233, False
            try:
                await manager.launch_and_connect(playwright, headless=False)
            finally:
                config.CDP_DEBUG_PORT, config.CDP_CONNECT_EXISTING = previous_port, previous_existing
            manager.preserve_browser = True
            endpoint = await manager._get_browser_websocket_url(manager.debug_port)
            record = {'profile': str(profile_path()), 'port': manager.debug_port, 'endpoint': endpoint}
            temporary = record_path.with_suffix('.tmp')
            temporary.write_text(json.dumps(record), encoding='utf-8')
            os.replace(temporary, record_path)
            return manager
        except BaseException:
            self.release()
            raise

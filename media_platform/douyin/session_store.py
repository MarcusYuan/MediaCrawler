"""Offline Douyin persistence. Never log cookie values or contact the platform."""
import asyncio
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from tools.box_contract import BoxCliError
from .login_state import SESSION_COOKIE_NAMES


def profile_path():
    # Deliberately independent of cwd and Nuitka extraction/writable roots.
    return Path.home() / '.mediacrawler/browser_data/cdp_dy_user_data_dir'


def cookie_path():
    return profile_path().with_suffix('.cookies.json')


def douyin_cookie(cookie):
    domain = cookie.get('domain', '').lstrip('.').lower()
    return domain == 'douyin.com' or domain.endswith('.douyin.com')


def usable(cookies):
    now = time.time()
    return [c for c in cookies if isinstance(c, dict) and douyin_cookie(c)
            and c.get('value') and (c.get('expires', -1) <= 0 or c['expires'] > now)]


def has_session(cookies):
    return any(c.get('name') in SESSION_COOKIE_NAMES for c in usable(cookies))


async def restore(context):
    # Query the loaded profile before navigation. Do not overwrite a valid session.
    if has_session(await context.cookies()):
        return False
    path = cookie_path()
    if not path.exists():
        return False
    try:
        os.chmod(path, 0o600)
        cookies = usable(json.loads(path.read_text(encoding='utf-8'))['cookies'])
        if not has_session(cookies):
            return False
        await context.add_cookies(cookies)
        return True
    except (OSError, ValueError, KeyError, TypeError):
        raise BoxCliError('auth_required', '抖音 Cookie 备份损坏或不可读；请重新扫码（未输出敏感内容）') from None


async def save(context):
    cookies = usable(await context.cookies())
    if not has_session(cookies):
        raise BoxCliError('auth_required', '抖音缺少会话 Cookie，拒绝覆盖已有备份')
    path = cookie_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.dy-cookies-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump({'cookies': cookies}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        # Persist the rename as well as the contents.
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return path


def database_has_session(profile=None):
    root = Path(profile) if profile is not None else profile_path()
    for relative in ('Default/Cookies', 'Default/Network/Cookies'):
        db = root / relative
        if not db.is_file():
            continue
        try:
            with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=1) as conn:
                rows = conn.execute(
                    'SELECT host_key, name, length(value), length(encrypted_value), expires_utc '
                    'FROM cookies WHERE name IN (?, ?, ?)', SESSION_COOKIE_NAMES).fetchall()
            chrome_now = (time.time() + 11644473600) * 1000000
            if any(douyin_cookie({'domain': host}) and (plain or encrypted)
                   and (not expiry or expiry > chrome_now)
                   for host, name, plain, encrypted, expiry in rows):
                return True
        except sqlite3.Error:
            continue
    return False


async def confirm_database():
    for _ in range(10):
        if database_has_session():
            return
        await asyncio.sleep(0.5)
    raise BoxCliError('internal_error', '抖音 Cookie 备份已保存，但 Chrome Cookies 数据库未确认写入会话；请保留备份，下次启动自动恢复')


async def finish_login(context, close):
    # Export immediately, then allow pending browser tasks to settle and export again.
    await save(context)
    await asyncio.sleep(5)
    await save(context)
    await close()  # Must execute before async_playwright.__aexit__ disconnects CDP.
    await confirm_database()

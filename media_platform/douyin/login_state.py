"""Local session readiness only; never proof of platform API acceptance."""
from urllib.parse import urlsplit

from tools import utils

DOUYIN_COOKIE_URLS = [
    "https://douyin.com",
    "https://www.douyin.com",
    "https://creator.douyin.com",
    "https://douhot.douyin.com",
    "https://live.douyin.com",
]
SESSION_COOKIE_NAMES = ("sessionid", "sessionid_ss", "sid_tt")


async def has_login_session(browser_context, pages, urls=None):
    _, cookies = await utils.convert_browser_context_cookies(
        browser_context, urls=urls or DOUYIN_COOKIE_URLS,
    )
    if not any(cookies.get(name) for name in SESSION_COOKIE_NAMES):
        return False
    if cookies.get("LOGIN_STATUS") == "1":
        return True
    for page in pages:
        hostname = urlsplit(page.url).hostname or ""
        if hostname != "douyin.com" and not hostname.endswith(".douyin.com"):
            continue
        try:
            storage = await page.evaluate("() => window.localStorage")
            if storage.get("HasUserLogin") == "1":
                return True
        except Exception:
            # Navigation can destroy the execution context; poll again later.
            continue
    return False

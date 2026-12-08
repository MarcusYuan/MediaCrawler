from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import Error as PlaywrightError

from media_platform.bilibili.client import BilibiliClient


@pytest.mark.asyncio
async def test_wbi_keys_fall_back_to_nav_when_browser_page_closes():
    evaluate = AsyncMock(side_effect=PlaywrightError("Target page has been closed"))
    client = BilibiliClient(
        headers={"User-Agent": "test-agent"},
        playwright_page=Mock(evaluate=evaluate),
        cookie_dict={},
    )
    client.request = AsyncMock(
        return_value={
            "wbi_img": {
                "img_url": "https://i0.hdslb.com/bfs/wbi/image.png",
                "sub_url": "https://i0.hdslb.com/bfs/wbi/sub.png",
            }
        }
    )

    assert await client.get_wbi_keys() == ("image", "sub")
    client.request.assert_awaited_once_with(
        method="GET",
        url="https://api.bilibili.com/x/web-interface/nav",
        headers=client.headers,
    )


@pytest.mark.asyncio
async def test_wbi_keys_use_browser_storage_without_nav_request():
    evaluate = AsyncMock(
        return_value={
            "wbi_img_url": "https://i0.hdslb.com/bfs/wbi/image.png",
            "wbi_sub_url": "https://i0.hdslb.com/bfs/wbi/sub.png",
        }
    )
    client = BilibiliClient(
        headers={},
        playwright_page=Mock(evaluate=evaluate),
        cookie_dict={},
    )
    client.request = AsyncMock()

    assert await client.get_wbi_keys() == ("image", "sub")
    client.request.assert_not_awaited()

"""Small async GET helper with retry on 429 / 5xx."""
import asyncio
from urllib.parse import quote

import aiohttp


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


def q(part: str) -> str:
    """URL-encode a path segment (Riot names can contain spaces / unicode)."""
    return quote(part, safe="")


async def get_json(session: aiohttp.ClientSession, url: str, headers: dict,
                   params: dict | None = None, retries: int = 4):
    last_status = 0
    for attempt in range(retries):
        async with session.get(url, headers=headers, params=params,
                               timeout=aiohttp.ClientTimeout(total=20)) as r:
            last_status = r.status
            if r.status == 429:
                wait = float(r.headers.get("Retry-After", 2 + attempt * 2))
                await asyncio.sleep(min(wait, 120))
                continue
            if r.status >= 500:
                await asyncio.sleep(1 + attempt * 2)
                continue
            if r.status != 200:
                text = await r.text()
                raise ApiError(r.status, text[:300])
            return await r.json()
    raise ApiError(last_status, "gave up after retries")

"""Who is who in a lobby, from lolpros.gg's public API (mostly European pros, ex-pros and high-elo streamers).

A player counts as found only when one of their lolpros accounts is exactly this Riot ID on this server,
so look-alike names never match. Answers are cached so a lobby costs at most a few requests.
"""
import asyncio
import logging
import time

import aiohttp

log = logging.getLogger("lumenbot.lolpros")
API = "https://api.lolpros.gg/es"
HEADERS = {"User-Agent": "LumenBot (Discord/Twitch League bot)", "Accept": "application/json"}
# Riot platform -> lolpros server name
SERVERS = {"euw1": "EUW", "eun1": "EUNE", "na1": "NA", "kr": "KR", "br1": "BR", "la1": "LAN", "la2": "LAS",
           "oc1": "OCE", "tr1": "TR", "ru": "RU", "jp1": "JP"}
HIT_TTL, MISS_TTL = 24 * 3600, 6 * 3600


class LolPros:
    def __init__(self, session: aiohttp.ClientSession):
        self.s = session
        self.cache: dict[tuple[str, str], tuple[float, dict | None]] = {}
        self.teams: dict[str, tuple[float, str | None]] = {}
        self.sem = asyncio.Semaphore(2)              # be gentle with a free fan site
        self.down_until = 0.0

    async def get(self, path: str, params=None):
        if time.time() < self.down_until:
            return None
        async with self.sem:
            try:
                async with self.s.get(f"{API}/{path}", params=params, headers=HEADERS,
                                      timeout=aiohttp.ClientTimeout(total=8)) as r:
                    if r.status == 404:
                        return None
                    if r.status != 200:
                        raise RuntimeError(f"HTTP {r.status}")
                    return await r.json(content_type=None)
            except Exception as ex:
                self.down_until = time.time() + 300   # skip lolpros for 5 minutes, the lobby post goes on without it
                log.info("lolpros.gg unavailable (%s)", ex)
                return None

    async def team(self, slug: str) -> str | None:
        hit = self.teams.get(slug)
        if hit and time.time() - hit[0] < HIT_TTL:
            return hit[1]
        prof = await self.get(f"profiles/{slug}")
        tag = None
        for t in (prof or {}).get("teams") or []:
            if t.get("role") == "player" and not t.get("leave_date"):
                tag = t.get("tag") or t.get("name")
                break
        self.teams[slug] = (time.time(), tag)
        return tag

    async def lookup(self, riot_id: str, platform: str) -> dict | None:
        """'G2 Caps#1323' on euw1 -> {'name': 'Caps', 'team': 'G2', 'twitch': 'caps'}, or None."""
        server = SERVERS.get(platform)
        if not server or "#" not in riot_id:
            return None
        key = (riot_id.lower(), server)
        hit = self.cache.get(key)
        if hit and time.time() - hit[0] < (HIT_TTL if hit[1] else MISS_TTL):
            return hit[1]
        name = riot_id.split("#")[0].strip()
        queries = [name]
        words = name.split()
        if len(words) > 1:
            queries.append(max(words, key=len))       # "TWTV Peng04" / "G2 Caps" -> also try the main word
        found = None
        for q in queries:
            results = await self.get("search", {"query": q})
            if results is None and time.time() < self.down_until:
                return None                            # lolpros is down: don't cache a miss
            for r in results or []:
                accts = (r.get("league_player") or {}).get("accounts") or []
                if any((a.get("summoner_name") or "").lower() == riot_id.lower() and a.get("server") == server
                       for a in accts):
                    found = {"name": r.get("name") or name, "slug": r.get("slug"),
                             "twitch": ((r.get("social_media") or {}).get("twitch") or "").lower() or None}
                    break
            if found:
                break
        if found and found["slug"]:
            found["team"] = await self.team(found["slug"])
        self.cache[key] = (time.time(), found)
        if len(self.cache) > 5000:
            self.cache = dict(sorted(self.cache.items(), key=lambda kv: kv[1][0])[-3000:])
        return found

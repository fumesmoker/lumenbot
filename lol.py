"""League of Legends client (official Riot API)."""
import time
from collections import OrderedDict

import aiohttp

from http_util import ApiError, get_json, q

PLATFORM_TO_REGION = {
    "na1": "americas", "br1": "americas", "la1": "americas", "la2": "americas",
    "euw1": "europe", "eun1": "europe", "tr1": "europe", "ru": "europe", "me1": "europe",
    "kr": "asia", "jp1": "asia",
    "oc1": "sea", "sg2": "sea", "tw2": "sea", "vn2": "sea",
}

QUEUES = {
    420: "Ranked Solo/Duo", 440: "Ranked Flex", 400: "Normal Draft", 430: "Normal Blind",
    480: "Swiftplay", 490: "Quickplay", 450: "ARAM", 1700: "Arena", 1900: "URF", 900: "ARURF",
}
ARENA_QUEUES = {1700, 1710}
MAP_NAMES = {11: "Summoner's Rift", 12: "Howling Abyss", 30: "Rings of Wrath"}
# match queueId -> league-v4 queueType
RANKED_QUEUE_TYPE = {420: "RANKED_SOLO_5x5", 440: "RANKED_FLEX_SR"}

TIERS = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND"]
APEX = ["MASTER", "GRANDMASTER", "CHALLENGER"]
DIVISIONS = {"IV": 0, "III": 1, "II": 2, "I": 3}


def rank_abs(entry: dict) -> int:
    """Turn tier/division/LP into one number so deltas work across promotions."""
    tier, lp = entry["tier"], entry["leaguePoints"]
    if tier in APEX:
        return len(TIERS) * 400 + lp
    return TIERS.index(tier) * 400 + DIVISIONS.get(entry.get("rank", "IV"), 0) * 100 + lp


def rank_display(entry: dict) -> str:
    tier = entry["tier"].title()
    if entry["tier"] in APEX:
        return f"{tier} {entry['leaguePoints']} LP"
    return f"{tier} {entry['rank']} {entry['leaguePoints']} LP"


class LolClient:
    def __init__(self, session: aiohttp.ClientSession, api_key: str):
        self.s = session
        self.h = {"X-Riot-Token": api_key}

    async def account(self, name: str, tag: str, platform: str) -> dict:
        region = PLATFORM_TO_REGION[platform]
        url = f"https://{region}.api.riotgames.com/riot/account/v1/accounts/by-riot-id/{q(name)}/{q(tag)}"
        return await get_json(self.s, url, self.h)

    async def match_ids(self, puuid: str, platform: str, count: int = 10, queue: int | None = None,
                        start_time: int | None = None) -> list[str]:
        region = PLATFORM_TO_REGION[platform]
        url = f"https://{region}.api.riotgames.com/lol/match/v5/matches/by-puuid/{puuid}/ids"
        params = {"start": 0, "count": count}
        if queue:
            params["queue"] = queue
        if start_time:
            params["startTime"] = int(start_time)
        return await get_json(self.s, url, self.h, params=params)

    async def match(self, match_id: str, puuid: str, platform: str) -> dict | None:
        region = PLATFORM_TO_REGION[platform]
        url = f"https://{region}.api.riotgames.com/lol/match/v5/matches/{match_id}"
        data = await get_json(self.s, url, self.h)
        info = data["info"]
        me = next((p for p in info["participants"] if p["puuid"] == puuid), None)
        if me is None:
            return None
        queue_id = info.get("queueId", 0)
        remake = bool(me.get("gameEndedInEarlySurrender"))
        end_ms = info.get("gameEndTimestamp") or (info["gameCreation"] + info.get("gameDuration", 0) * 1000)
        players = []
        for p in info["participants"]:
            styles = (p.get("perks") or {}).get("styles") or []
            keystone = styles[0]["selections"][0]["perk"] if styles and styles[0].get("selections") else 0
            players.append({
                "puuid": p["puuid"],
                "name": p.get("riotIdGameName") or p.get("summonerName") or "?",
                "tag": p.get("riotIdTagline") or "",
                "champion": p["championName"], "level": p.get("champLevel", 0),
                "team": p.get("teamId", 100), "subteam": p.get("playerSubteamId") or 0,
                "placement": p.get("placement") or 0, "win": bool(p.get("win")),
                "kills": p["kills"], "deaths": p["deaths"], "assists": p["assists"],
                "cs": p.get("totalMinionsKilled", 0) + p.get("neutralMinionsKilled", 0),
                "damage": p.get("totalDamageDealtToChampions", 0), "gold": p.get("goldEarned", 0),
                "vision": p.get("visionScore", 0),
                "items": [p.get(f"item{i}", 0) for i in range(7)],
                "spells": [p.get("summoner1Id", 0), p.get("summoner2Id", 0)],
                "keystone": keystone,
            })
        teams = {}
        for t in info.get("teams", []):
            obj = t.get("objectives") or {}
            teams[t["teamId"]] = {
                "win": bool(t.get("win")),
                "kills": (obj.get("champion") or {}).get("kills", 0),
                "towers": (obj.get("tower") or {}).get("kills", 0),
                "dragons": (obj.get("dragon") or {}).get("kills", 0),
                "barons": (obj.get("baron") or {}).get("kills", 0),
            }
        scoreboard = {"players": players, "teams": teams, "duration": info.get("gameDuration", 0),
                      "map_id": info.get("mapId", 11), "arena": queue_id in ARENA_QUEUES}
        return {
            "scoreboard": scoreboard,
            "match_id": match_id,
            "played_at": int(end_ms / 1000),
            "queue_id": queue_id,
            "queue": "Remake" if remake else QUEUES.get(queue_id, f"Queue {queue_id}"),
            "ranked": queue_id in RANKED_QUEUE_TYPE and not remake,
            "champion": me["championName"],
            "win": None if remake else bool(me["win"]),
            "kills": me["kills"], "deaths": me["deaths"], "assists": me["assists"],
            "extra": {
                "duration": info.get("gameDuration", 0),
                "cs": me.get("totalMinionsKilled", 0) + me.get("neutralMinionsKilled", 0),
                "role": me.get("teamPosition") or "",
                "damage": me.get("totalDamageDealtToChampions", 0),
            },
        }

    # ---------- used by the Twitch chat commands ----------
    async def profile_icon(self, puuid: str, platform: str) -> int:
        url = f"https://{platform}.api.riotgames.com/lol/summoner/v4/summoners/by-puuid/{puuid}"
        return int((await get_json(self.s, url, self.h))["profileIconId"])

    async def live_game(self, puuid: str, platform: str) -> dict | None:
        """The game this player is in right now (spectator-v5), or None."""
        url = f"https://{platform}.api.riotgames.com/lol/spectator/v5/active-games/by-summoner/{puuid}"
        try:
            return await get_json(self.s, url, self.h)
        except ApiError as ex:
            if ex.status == 404:
                return None
            raise

    async def match_raw(self, match_id: str, platform: str) -> dict:
        """Full match JSON. Finished matches never change, so they're cached."""
        cache = self.__dict__.setdefault("_match_cache", OrderedDict())
        if match_id in cache:
            cache.move_to_end(match_id)
            return cache[match_id]
        region = PLATFORM_TO_REGION[platform]
        data = await get_json(self.s, f"https://{region}.api.riotgames.com/lol/match/v5/matches/{match_id}", self.h)
        cache[match_id] = data
        while len(cache) > 600:
            cache.popitem(last=False)
        return data

    async def apex_league(self, platform: str, tier: str) -> list[dict]:
        """Everyone in Challenger / Grandmaster solo queue on a server (cached 10 minutes)."""
        cache = self.__dict__.setdefault("_apex_cache", {})
        hit = cache.get((platform, tier))
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        path = {"CHALLENGER": "challengerleagues", "GRANDMASTER": "grandmasterleagues", "MASTER": "masterleagues"}[tier]
        data = await get_json(self.s, f"https://{platform}.api.riotgames.com/lol/league/v4/{path}/by-queue/RANKED_SOLO_5x5", self.h)
        cache[(platform, tier)] = (time.time(), data.get("entries", []))
        return cache[(platform, tier)][1]

    async def league_entries(self, puuid: str, platform: str) -> dict:
        url = f"https://{platform}.api.riotgames.com/lol/league/v4/entries/by-puuid/{puuid}"
        entries = await get_json(self.s, url, self.h)
        return {e["queueType"]: e for e in entries}

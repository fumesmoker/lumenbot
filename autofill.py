"""!autofills: who in the current game is playing away from their main role.

Riot's live-game data doesn't say who plays which lane, so this works in two steps:
1. Main role: the most common lane in each player's last few ranked games (Riot match data,
   the same data op.gg and similar sites are built on).
2. Lane in this game: a best guess per team. Smite means jungle, and every other champion is
   placed by how often that champion is played in each lane (and how this player played it before).
"""
import asyncio
import itertools
import json
import logging
import math
import time
from collections import Counter

import aiohttp

from http_util import ApiError

log = logging.getLogger("lumenbot.autofill")

ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
ROLE_NAMES = {"TOP": "Top", "JUNGLE": "Jungle", "MIDDLE": "Mid", "BOTTOM": "ADC", "UTILITY": "Support"}
MERAKI_URL = "https://cdn.merakianalytics.com/riot/lol/resources/latest/en-US/champions.json"
MERAKI_ROLE = {"TOP": "TOP", "JUNGLE": "JUNGLE", "MIDDLE": "MIDDLE", "BOTTOM": "BOTTOM", "SUPPORT": "UTILITY"}
SMITE = 11
HISTORY_GAMES = 6          # recent ranked games looked at per player
MIN_GAMES = 3              # fewer than this: no main role
MAIN_SHARE = 0.5           # a lane needs at least half the games to count as the main
OFF_ROLE_SHARE = 0.2       # autofilled = playing a lane they've played in under 20% of recent games
PLAYER_TTL = 6 * 3600


class Autofill:
    def __init__(self, bot):
        self.bot, self.db = bot, bot.db
        self.positions: dict[int, list[str]] | None = None      # champion id -> usual lanes, most common first
        self.learned: Counter = Counter(json.loads(self.db.kv_get("champ_role_counts") or "{}"))
        self.players: dict[str, tuple[float, dict]] = {}
        self.sem = asyncio.Semaphore(3)

    @property
    def lol(self):
        return self.bot.lol

    # ---------- champion lane data ----------
    async def load_positions(self):
        if self.positions is not None:
            return
        raw = self.db.kv_get("champ_positions")
        if raw:
            saved = json.loads(raw)
            if time.time() - saved["at"] < 7 * 86400:
                self.positions = {int(k): v for k, v in saved["data"].items()}
                return
        try:
            async with self.bot.session.get(MERAKI_URL, timeout=aiohttp.ClientTimeout(total=60)) as r:
                r.raise_for_status()
                data = await r.json(content_type=None)
            pos = {int(c["id"]): [MERAKI_ROLE[p] for p in c.get("positions", []) if p in MERAKI_ROLE]
                   for c in data.values()}
            self.db.kv_set("champ_positions", json.dumps({"at": int(time.time()), "data": pos}))
            self.positions = pos
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError) as ex:
            log.warning("Couldn't load champion lanes: %s", ex)
            self.positions = {int(k): v for k, v in json.loads(raw)["data"].items()} if raw else {}

    def lane_odds(self, champ: int, role: str) -> float:
        """How likely this champion is played in this lane (0-1)."""
        usual = (self.positions or {}).get(champ, [])
        if usual:
            prior = 0.6 if role == usual[0] else 0.3 if role in usual else 0.02
        else:
            prior = 0.2
        seen = {r: self.learned.get(f"{champ}:{r}", 0) for r in ROLES}
        total = sum(seen.values())
        return (seen[role] + 8 * prior) / (total + 8)

    def learn(self, match: dict):
        info = match.get("info", {})
        if info.get("queueId") not in (420, 440, 400):
            return
        for p in info.get("participants", []):
            if p.get("teamPosition") in ROLES:
                self.learned[f"{p['championId']}:{p['teamPosition']}"] += 1

    # ---------- per player ----------
    async def history(self, puuid: str, platform: str) -> dict:
        """{'main': role or None, 'games': n, 'lanes': Counter, 'champ_lanes': {champ: Counter}}"""
        hit = self.players.get(puuid)
        if hit and time.time() - hit[0] < PLAYER_TTL:
            return hit[1]
        async with self.sem:
            ids = await self.lol.match_ids(puuid, platform, count=HISTORY_GAMES, queue=420)
        lanes, champ_lanes = Counter(), {}

        async def one(mid):
            async with self.sem:
                try:
                    return await self.lol.match_raw(mid, platform)
                except ApiError:
                    return None
        for m in await asyncio.gather(*(one(i) for i in ids)):
            if not m:
                continue
            self.learn(m)
            me = next((p for p in m["info"]["participants"] if p["puuid"] == puuid), None)
            if me and me.get("teamPosition") in ROLES and not me.get("gameEndedInEarlySurrender"):
                lanes[me["teamPosition"]] += 1
                champ_lanes.setdefault(me["championId"], Counter())[me["teamPosition"]] += 1
        games = sum(lanes.values())
        main = None
        if games >= MIN_GAMES:
            role, n = lanes.most_common(1)[0]
            main = role if n / games >= MAIN_SHARE else None
        out = {"main": main, "games": games, "lanes": lanes, "champ_lanes": champ_lanes}
        self.players[puuid] = (time.time(), out)
        return out

    # ---------- the game ----------
    def assign(self, team: list[dict], hist: dict) -> dict:
        """Best guess of who plays which lane: tries every order and keeps the most likely one."""
        def score(p, role):
            s = self.lane_odds(p["championId"], role)
            own = hist.get(p.get("puuid"), {}).get("champ_lanes", {}).get(p["championId"])
            if own:
                s *= 1 + 3 * own[role] / sum(own.values())
            smite = SMITE in (p.get("spell1Id"), p.get("spell2Id"))
            if role == "JUNGLE":
                s *= 20 if smite else 0.05
            elif smite:
                s *= 0.05
            return math.log(max(s, 1e-6))
        roles = ROLES[:len(team)] if len(team) < 5 else ROLES
        best = max(itertools.permutations(roles, len(team)),
                   key=lambda perm: sum(score(p, r) for p, r in zip(team, perm)))
        return {id(p): r for p, r in zip(team, best)}

    async def check(self, game: dict, platform: str, champ_name) -> str:
        res = await self.analyse(game, platform)
        found, checked = {100: [], 200: []}, res["checked"]
        for a in res["autofilled"]:
            found[a["team"]].append(f"{a['name']} ({champ_name(a['champ'])} {ROLE_NAMES[a['lane']]}, mains {ROLE_NAMES[a['main']]})")
        if not checked:
            return "Couldn't find enough recent ranked games in this lobby to spot autofills."
        if not found[100] and not found[200]:
            return f"No autofills spotted: everyone with a clear main role seems to be on it ({checked}/10 checked)."
        side = lambda t: "; ".join(found[t]) or "nobody"
        return (f"Likely autofilled · Blue: {side(100)} · Red: {side(200)} "
                f"(lanes guessed from champs + Smite, mains from last {HISTORY_GAMES} ranked games)")

    async def analyse(self, game: dict, platform: str) -> dict:
        """{'checked': n, 'autofilled': [{name, team, champ, lane, main}], 'lanes': {puuid: lane}}"""
        await self.load_positions()
        people = [p for p in game["participants"] if p.get("puuid") and not p.get("bot")]
        results = await asyncio.gather(*(self.history(p["puuid"], platform) for p in people), return_exceptions=True)
        hist = {p["puuid"]: r for p, r in zip(people, results) if isinstance(r, dict)}
        self.db.kv_set("champ_role_counts", json.dumps(dict(self.learned)))
        out, checked, lanes = [], 0, {}
        for team_id in (100, 200):
            team = [p for p in game["participants"] if p["teamId"] == team_id]
            if not team:
                continue
            lane_of = self.assign(team, hist)
            for p in team:
                lane = lane_of[id(p)]
                lanes[p.get("puuid")] = lane
                h = hist.get(p.get("puuid"))
                if not h or not h["main"]:
                    continue
                checked += 1
                if lane != h["main"] and h["lanes"][lane] / h["games"] < OFF_ROLE_SHARE:
                    out.append({"name": (p.get("riotId") or "?").split("#")[0], "team": team_id,
                                "champ": p["championId"], "lane": lane, "main": h["main"]})
        return {"checked": checked, "autofilled": out, "lanes": lanes}

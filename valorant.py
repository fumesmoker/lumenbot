"""Valorant client using the HenrikDev API (https://docs.henrikdev.xyz).

Riot only gives Valorant match data to approved production apps, so this
uses Henrik's community API instead. It needs a free key from their Discord.
"""
import aiohttp

from http_util import get_json, q

BASE = "https://api.henrikdev.xyz/valorant"
REGIONS = ["eu", "na", "ap", "kr", "latam", "br"]


class ValClient:
    def __init__(self, session: aiohttp.ClientSession, api_key: str):
        self.s = session
        self.h = {"Authorization": api_key}

    async def account(self, name: str, tag: str) -> dict:
        data = await get_json(self.s, f"{BASE}/v1/account/{q(name)}/{q(tag)}", self.h)
        d = data["data"]
        return {"puuid": d["puuid"], "region": d.get("region", "eu"),
                "name": d.get("name", name), "tag": d.get("tag", tag)}

    async def matches(self, region: str, puuid: str, size: int = 5) -> list[dict]:
        data = await get_json(self.s, f"{BASE}/v3/by-puuid/matches/{region}/{puuid}",
                              self.h, params={"size": size})
        out = []
        for m in data.get("data") or []:
            parsed = self._parse(m, puuid)
            if parsed:
                out.append(parsed)
        return out

    async def match(self, match_id: str, puuid: str) -> dict | None:
        data = await get_json(self.s, f"{BASE}/v2/match/{q(match_id)}", self.h)
        return self._parse(data.get("data") or {}, puuid)

    @staticmethod
    def _parse(m: dict, puuid: str) -> dict | None:
        meta = m.get("metadata") or {}
        players = (m.get("players") or {}).get("all_players") or []
        me = next((p for p in players if p.get("puuid") == puuid), None)
        if me is None or not meta.get("matchid"):
            return None
        stats = me.get("stats") or {}
        mode = (meta.get("mode") or "Unknown")
        mode_id = (meta.get("mode_id") or mode).lower()

        win, score_line = None, ""
        teams = m.get("teams") or {}
        my_team = (me.get("team") or "").lower()
        if my_team in ("red", "blue") and isinstance(teams.get(my_team), dict):
            other = "blue" if my_team == "red" else "red"
            mine, theirs = teams[my_team], teams.get(other) or {}
            rw, rl = mine.get("rounds_won", 0), theirs.get("rounds_won", 0)
            score_line = f"{rw}-{rl}"
            if mine.get("has_won"):
                win = True
            elif theirs.get("has_won"):
                win = False
        hs, bs, ls = stats.get("headshots", 0), stats.get("bodyshots", 0), stats.get("legshots", 0)
        shots = hs + bs + ls
        rounds = meta.get("rounds_played") or 0

        board = []
        for p in players:
            st = p.get("stats") or {}
            p_shots = st.get("headshots", 0) + st.get("bodyshots", 0) + st.get("legshots", 0)
            board.append({
                "puuid": p.get("puuid"), "name": p.get("name") or "?", "tag": p.get("tag") or "",
                "team": (p.get("team") or "").lower(), "agent": p.get("character"),
                "tier": p.get("currenttier") or 0, "tier_name": p.get("currenttier_patched") or "Unrated",
                "kills": st.get("kills", 0), "deaths": st.get("deaths", 0), "assists": st.get("assists", 0),
                "acs": round(st.get("score", 0) / rounds) if rounds else 0,
                "adr": round((p.get("damage_made") or 0) / rounds) if rounds else 0,
                "hs": round(100 * st.get("headshots", 0) / p_shots) if p_shots else 0,
            })
        team_info = {}
        for side in ("red", "blue"):
            t = teams.get(side)
            if isinstance(t, dict):
                team_info[side] = {"win": bool(t.get("has_won")), "rounds": t.get("rounds_won", 0)}
        scoreboard = {"players": board, "teams": team_info, "rounds": rounds,
                      "map": meta.get("map", ""), "mode": mode, "my_team": my_team}
        return {
            "scoreboard": scoreboard,
            "match_id": meta["matchid"],
            "played_at": int(meta.get("game_start") or 0),
            "queue": mode,
            "mode_id": mode_id,
            "ranked": mode_id == "competitive",
            "champion": me.get("character"),
            "win": win,
            "kills": stats.get("kills", 0), "deaths": stats.get("deaths", 0),
            "assists": stats.get("assists", 0),
            "extra": {
                "map": meta.get("map", ""),
                "score": score_line,
                "acs": round(stats.get("score", 0) / rounds) if rounds else 0,
                "hs": round(100 * hs / shots) if shots else 0,
            },
        }

    async def mmr_history(self, region: str, puuid: str) -> dict:
        """match_id -> {'delta': RR change, 'rank': 'Gold 2 (45 RR)'}"""
        data = await get_json(self.s, f"{BASE}/v1/by-puuid/mmr-history/{region}/{puuid}", self.h)
        out = {}
        for e in data.get("data") or []:
            mid = e.get("match_id")
            if not mid or (e.get("currenttierpatched") or "Unrated").lower() in ("unrated", "unranked"):
                continue
            out[mid] = {
                "delta": e.get("mmr_change_to_last_game"),
                "rank": f"{e.get('currenttierpatched', '?')} ({e.get('ranking_in_tier', 0)} RR)",
                "date": e.get("date_raw", 0),
            }
        return out

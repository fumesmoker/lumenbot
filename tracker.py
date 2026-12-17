"""Finds new matches for a linked account and works out LP / RR changes."""
import time

from db import DB
from lol import LolClient, RANKED_QUEUE_TYPE, rank_abs, rank_display
from valorant import ValClient

# Valorant's RR history can lag behind the match list. Hold a ranked game back
# for this long (from game start) waiting for its RR entry before posting it anyway.
VAL_RR_WAIT_SECONDS = 90 * 60


async def sync_lol(db: DB, lol: LolClient, acc: dict, seed: bool = False, count: int = 10) -> list[dict]:
    """Store unseen matches; return them oldest-first. `seed` = first sync after linking."""
    puuid, platform = acc["puuid"], acc["region"]
    ids = await lol.match_ids(puuid, platform, count)
    known = db.known_match_ids("lol", puuid)
    new = []
    for mid in reversed([i for i in ids if i not in known]):  # oldest first
        m = await lol.match(mid, puuid, platform)
        if m:
            new.append(m)

    has_ranked = any(m["ranked"] for m in new)
    if has_ranked or seed:
        entries = await lol.league_entries(puuid, platform)
        for queue_id, qtype in RANKED_QUEUE_TYPE.items():
            e = entries.get(qtype)
            if not e:
                continue
            abs_v, disp = rank_abs(e), rank_display(e)
            snap = db.get_snapshot("lol", puuid, qtype)
            games = [m for m in new if m["queue_id"] == queue_id and m["ranked"]]
            if games and not seed:
                # The LP gap since the last snapshot belongs to these games. With one game it's
                # exact; with several (missed polls) the total goes on the latest one.
                last = games[-1]
                last["rank_after"] = disp
                if snap:
                    last["delta"] = abs_v - snap["abs_value"]
                    last["delta_games"] = len(games)
                    if snap["display"].split()[0] != disp.split()[0]:
                        last["tier_change"] = (snap["display"], disp)
            # Only move the snapshot when games explain the change (or on first sync), so an
            # LP update that lands before the match shows up isn't lost.
            if seed or games or not snap:
                db.set_snapshot("lol", puuid, qtype, abs_v, disp)

    for m in new:
        db.add_match("lol", puuid, m)
    return new


async def sync_val(db: DB, val: ValClient, acc: dict, seed: bool = False) -> list[dict]:
    puuid, region = acc["puuid"], acc["region"]
    matches = await val.matches(region, puuid, size=10 if seed else 5)
    known = db.known_match_ids("val", puuid)
    new = sorted((m for m in matches if m["match_id"] not in known), key=lambda m: m["played_at"])
    if not new:
        return []

    history = {}
    if any(m["ranked"] for m in new):
        history = await val.mmr_history(region, puuid)

    stored = []
    now = time.time()
    prev = next((r["rank_after"] for r in db.matches("val", puuid, limit=30) if r["rank_after"]), None)
    for m in new:
        if m["ranked"]:
            h = history.get(m["match_id"])
            if h:
                m["delta"], m["rank_after"] = h["delta"], h["rank"]
                old_rank, new_rank = (prev or "").split(" (")[0], h["rank"].split(" (")[0]
                if prev and old_rank != new_rank and not seed:
                    m["tier_change"] = (prev, h["rank"])
                prev = h["rank"]
            elif not seed and now - m["played_at"] < VAL_RR_WAIT_SECONDS:
                continue  # wait for RR to show up; picked up next poll
        db.add_match("val", puuid, m)
        stored.append(m)
    return stored

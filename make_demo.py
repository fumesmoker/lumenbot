"""Renders the landing page's example scoreboards with made-up players.

Run once after deploying:  .venv/bin/python make_demo.py
"""
import asyncio
from pathlib import Path

import aiohttp

from assets import Assets
from scoreboard import render_lol, render_val

OUT = Path(__file__).parent / "web" / "static" / "img"

LOL = [  # name, champ, lvl, team, k, d, a, cs, dmg, gold, vision, items, spells, keystone
    ("Nova", "Jinx", 17, 100, 12, 3, 9, 268, 31240, 15800, 18, [3006, 3031, 3094, 3046, 3036, 3072, 3363], [7, 4], 8021),
    ("Ember", "Thresh", 14, 100, 1, 4, 21, 42, 7120, 9300, 71, [3190, 3117, 3109, 3050, 2065, 0, 3364], [4, 14], 8439),
    ("Kairo", "LeeSin", 16, 100, 8, 5, 14, 171, 18440, 12900, 34, [6692, 3111, 3071, 3053, 3026, 0, 3364], [11, 4], 8010),
    ("Vex", "Ahri", 17, 100, 9, 2, 11, 241, 24980, 14200, 22, [6655, 3020, 3157, 3089, 3135, 0, 3340], [4, 14], 8112),
    ("Ironclad", "Ornn", 16, 100, 2, 4, 15, 203, 14310, 11000, 26, [3068, 3047, 3075, 3065, 3143, 0, 3340], [4, 12], 8437),
    ("Drift", "Caitlyn", 15, 200, 6, 7, 4, 233, 19870, 12100, 15, [3006, 3031, 3094, 3036, 1038, 0, 3363], [7, 4], 8021),
    ("Halo", "Nami", 13, 200, 0, 8, 11, 33, 6400, 7600, 58, [3190, 3117, 3504, 2065, 0, 0, 3364], [4, 3], 8214),
    ("Raze", "Vi", 14, 200, 5, 9, 6, 152, 13200, 10100, 19, [6692, 3111, 3071, 1037, 0, 0, 3364], [11, 4], 8010),
    ("Glyph", "Syndra", 15, 200, 4, 6, 5, 219, 21090, 11300, 12, [6655, 3020, 3157, 3089, 0, 0, 3340], [4, 14], 8112),
    ("Bastion", "Garen", 14, 200, 2, 5, 3, 188, 12420, 9800, 9, [6631, 3047, 3053, 1031, 0, 0, 3340], [4, 14], 8010),
]

VAL = [  # name, tag, team, agent, tier, k, d, a, acs, adr, hs
    ("Nova", "EUW", "red", "Jett", 18, 24, 12, 4, 312, 201, 31),
    ("Ember", "777", "red", "Omen", 17, 15, 13, 9, 228, 152, 24),
    ("Kairo", "GG", "red", "Sova", 18, 14, 11, 12, 214, 139, 27),
    ("Vex", "0001", "red", "Killjoy", 16, 13, 12, 5, 196, 128, 22),
    ("Ironclad", "TANK", "red", "Breach", 17, 9, 13, 14, 168, 117, 19),
    ("Drift", "SNOW", "blue", "Raze", 18, 19, 15, 6, 269, 176, 21),
    ("Halo", "LUX", "blue", "Clove", 17, 14, 16, 8, 211, 140, 25),
    ("Raze", "BOOM", "blue", "Fade", 16, 12, 15, 10, 187, 124, 18),
    ("Glyph", "RUNE", "blue", "Cypher", 15, 10, 15, 4, 158, 103, 29),
    ("Bastion", "WALL", "blue", "Sage", 15, 6, 16, 9, 121, 84, 15),
]


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    async with aiohttp.ClientSession() as s:
        a = Assets()
        await a.load(s)
        players = [{
            "puuid": f"demo-{i}", "name": n, "tag": "EUW", "champion": c, "level": lv, "team": t,
            "subteam": 0, "placement": 0, "win": t == 100, "kills": k, "deaths": d, "assists": asst,
            "cs": cs, "damage": dmg, "gold": gold, "vision": vis, "items": items, "spells": spells, "keystone": ks,
        } for i, (n, c, lv, t, k, d, asst, cs, dmg, gold, vis, items, spells, ks) in enumerate(LOL)]
        sb = {"players": players, "duration": 1883, "map_id": 11, "arena": False, "teams": {
            100: {"win": True, "kills": 32, "towers": 9, "dragons": 3, "barons": 1},
            200: {"win": False, "kills": 17, "towers": 3, "dragons": 1, "barons": 0}}}
        (OUT / "demo-lol.png").write_bytes((await render_lol(a, s, sb, {"demo-0"}, "Ranked Solo/Duo")).read())

        tier_names = {15: "Platinum 1", 16: "Platinum 2", 17: "Platinum 3", 18: "Diamond 1"}
        vplayers = [{
            "puuid": f"vdemo-{i}", "name": n, "tag": tag, "team": team, "agent": agent, "tier": tier,
            "tier_name": tier_names.get(tier, "Diamond 1"), "kills": k, "deaths": d, "assists": asst,
            "acs": acs, "adr": adr, "hs": hs,
        } for i, (n, tag, team, agent, tier, k, d, asst, acs, adr, hs) in enumerate(VAL)]
        vsb = {"players": vplayers, "rounds": 24, "map": "Ascent", "mode": "Competitive", "my_team": "red",
               "teams": {"red": {"win": True, "rounds": 13}, "blue": {"win": False, "rounds": 11}}}
        (OUT / "demo-val.png").write_bytes((await render_val(a, s, vsb, {"vdemo-0"})).read())
    print("wrote", sorted(p.name for p in OUT.iterdir()))


if __name__ == "__main__":
    asyncio.run(main())

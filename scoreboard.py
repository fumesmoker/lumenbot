"""Renders full-match scoreboards (both teams, every player) as PNG images."""
import asyncio
import io
import logging
import os
from collections import OrderedDict

import aiohttp
from PIL import Image, ImageDraw, ImageFont

from assets import Assets
from lol import MAP_NAMES

log = logging.getLogger("lumenbot.scoreboard")

W = 1200
PAD = 24
BG = (16, 17, 21)
PANEL = (27, 29, 35)
ROW_ALT = (32, 34, 41)
ROW_ME = (58, 48, 22)
TEXT = (236, 237, 241)
DIM = (146, 151, 163)
FAINT = (88, 92, 104)
GOLD = (245, 197, 66)
WIN_C = (67, 199, 120)
LOSS_C = (237, 66, 69)
LOL_BLUE = (72, 146, 232)
LOL_RED = (232, 64, 87)
VAL_RED = (255, 70, 85)
VAL_TEAL = (79, 209, 197)
ARENA_C = [(245, 166, 35), (155, 89, 182), (52, 152, 219), (46, 204, 113),
           (231, 76, 60), (26, 188, 156), (241, 196, 15), (149, 165, 166)]

# ---------------- fonts ----------------
_FONT_DIRS = [os.getenv("FONT_DIR", ""), "/usr/share/fonts/opentype/inter"]
_FALLBACK = {
    "Regular": ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/segoeui.ttf"],
    "Bold": ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "C:/Windows/Fonts/segoeuib.ttf"],
}
_font_cache: dict = {}


def font(weight: str, size: int) -> ImageFont.FreeTypeFont:
    key = (weight, size)
    if key in _font_cache:
        return _font_cache[key]
    paths = [os.path.join(d, f"Inter-{weight}.otf") for d in _FONT_DIRS if d]
    paths += _FALLBACK["Bold" if weight in ("SemiBold", "Bold", "ExtraBold", "Black") else "Regular"]
    f = None
    for p in paths:
        if os.path.exists(p):
            f = ImageFont.truetype(p, size)
            break
    _font_cache[key] = f or ImageFont.load_default(size)
    return _font_cache[key]


# ---------------- image fetching (cached) ----------------
_img_cache: "OrderedDict[str, Image.Image]" = OrderedDict()
_CACHE_MAX = 800


async def _fetch(session: aiohttp.ClientSession, url: str):
    if url in _img_cache:
        _img_cache.move_to_end(url)
        return
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status != 200:
                return
            data = await r.read()
        _img_cache[url] = Image.open(io.BytesIO(data)).convert("RGBA")
        while len(_img_cache) > _CACHE_MAX:
            _img_cache.popitem(last=False)
    except Exception as ex:
        log.debug("image fetch failed %s: %s", url, ex)


async def fetch_all(session, urls):
    urls = {u for u in urls if u}
    sem = asyncio.Semaphore(12)

    async def one(u):
        async with sem:
            await _fetch(session, u)
    await asyncio.gather(*(one(u) for u in urls))


def img(url):
    return _img_cache.get(url) if url else None


# ---------------- drawing helpers ----------------
def fit(d: ImageDraw.ImageDraw, text: str, f, max_w: int) -> str:
    if d.textlength(text, font=f) <= max_w:
        return text
    while text and d.textlength(text + "…", font=f) > max_w:
        text = text[:-1]
    return text + "…"


def paste_icon(canvas: Image.Image, im, x, y, size, radius=8, circle=False, placeholder=(40, 43, 51)):
    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    if circle:
        md.ellipse((0, 0, size - 1, size - 1), fill=255)
    else:
        md.rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    if im is None:
        tile = Image.new("RGBA", (size, size), placeholder + (255,))
    else:
        tile = im.resize((size, size), Image.LANCZOS)
    canvas.paste(tile, (x, y), Image.composite(tile.getchannel("A"), Image.new("L", (size, size), 0), mask)
                 if tile.mode == "RGBA" else mask)


def pill(d, x, y, text, f, fill, fg=(15, 15, 18), pad_x=8, h=20):
    w = int(d.textlength(text, font=f)) + pad_x * 2
    d.rounded_rectangle((x, y, x + w, y + h), radius=h // 2, fill=fill)
    d.text((x + pad_x, y + h / 2), text, font=f, fill=fg, anchor="lm")
    return w


def header_background(canvas, art, height):
    """Darkened artwork behind the header, fading to the page colour."""
    if art is not None:
        ratio = W / art.width
        a = art.resize((W, max(height, int(art.height * ratio))), Image.LANCZOS)
        top = int((a.height - height) * 0.25)
        canvas.paste(a.crop((0, top, W, top + height)).convert("RGB"), (0, 0))
    shade = Image.new("RGBA", (W, height), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    for x in range(W):
        alpha = int(240 - 70 * (x / W))
        sd.line([(x, 0), (x, height)], fill=(12, 13, 17, alpha))
    canvas.alpha_composite(shade, (0, 0))
    shade = Image.new("RGBA", (W, height), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    fade = 70
    for y in range(height - fade, height):
        t = ((y - (height - fade)) / fade) ** 1.5
        sd.line([(0, y), (W, y)], fill=BG + (int(255 * t),))
    canvas.alpha_composite(shade, (0, 0))


def kda_color(ratio: float):
    return GOLD if ratio >= 5 else VAL_TEAL if ratio >= 3 else TEXT if ratio >= 2 else DIM


def fmt_k(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def to_png(canvas: Image.Image) -> io.BytesIO:
    buf = io.BytesIO()
    canvas.convert("RGB").save(buf, "PNG", optimize=True)
    buf.seek(0)
    return buf


# ---------------- League of Legends ----------------
LOL_ROW = 62


def _lol_groups(sb: dict, highlight: set):
    players = sb["players"]
    if sb.get("arena"):
        by = {}
        for p in players:
            by.setdefault(p["subteam"], []).append(p)
        groups = []
        for sub, ps in sorted(by.items(), key=lambda kv: kv[1][0]["placement"] or 99):
            place = ps[0]["placement"]
            color = ARENA_C[(sub - 1) % len(ARENA_C)] if sub else DIM
            groups.append({"title": f"#{place}  PLACE" if place else "TEAM", "color": color,
                           "win": place in (1, 2, 3, 4), "players": ps,
                           "right": f"{sum(p['kills'] for p in ps)} kills"})
        return groups
    order = [100, 200]
    mine = next((p["team"] for p in players if p["puuid"] in highlight), 100)
    if mine == 200:
        order = [200, 100]
    groups = []
    for tid in order:
        ps = [p for p in players if p["team"] == tid]
        t = sb["teams"].get(tid, {})
        groups.append({
            "title": "BLUE TEAM" if tid == 100 else "RED TEAM", "color": LOL_BLUE if tid == 100 else LOL_RED,
            "win": t.get("win", ps[0]["win"] if ps else False), "players": ps,
            "right": f"Towers {t.get('towers', 0)}   ·   Dragons {t.get('dragons', 0)}   ·   Barons {t.get('barons', 0)}",
            "kills": t.get("kills", sum(p["kills"] for p in ps)),
        })
    return groups


async def render_lol(assets: Assets, session, sb: dict, highlight: set, queue: str) -> io.BytesIO:
    groups = _lol_groups(sb, highlight)
    me = next((p for p in sb["players"] if p["puuid"] in highlight), sb["players"][0])
    champ_id = (assets.champs.get(me["champion"].lower()) or (me["champion"],))[0]
    splash = f"https://ddragon.leagueoflegends.com/cdn/img/champion/splash/{champ_id}_0.jpg"

    urls = {splash}
    for p in sb["players"]:
        urls.add(assets.champ_icon(p["champion"]))
        urls.update(assets.item_icon(i) for i in p["items"])
        urls.update(assets.spell_icon(s) for s in p["spells"])
        urls.add(assets.rune_icon(p["keystone"]))
    await fetch_all(session, urls)

    header_h = 130
    compact = sb.get("arena")
    group_h = [44 + 26 + len(g["players"]) * LOL_ROW + 14 for g in groups]
    H = header_h + sum(group_h) + 40
    canvas = Image.new("RGBA", (W, H), BG + (255,))
    header_background(canvas, img(splash), header_h)
    d = ImageDraw.Draw(canvas)

    # header
    won = me["win"]
    title = "VICTORY" if won else "DEFEAT"
    if compact and me.get("placement"):
        title = f"#{me['placement']} PLACE"
    d.text((PAD + 4, 30), title, font=font("Black", 46), fill=WIN_C if won else LOSS_C)
    dur = sb.get("duration", 0)
    sub = f"{queue}   ·   {MAP_NAMES.get(sb.get('map_id'), 'League of Legends')}   ·   {dur // 60}:{dur % 60:02d}"
    d.text((PAD + 6, 92), sub, font=font("Medium", 18), fill=(205, 208, 216))
    if not compact and len(groups) == 2:
        k1, k2 = groups[0]["kills"], groups[1]["kills"]
        fk = font("Black", 44)
        right = W - PAD - 6
        t2 = str(k2)
        w2 = d.textlength(t2, font=fk)
        d.text((right - w2, 34), t2, font=fk, fill=groups[1]["color"])
        dash = "  –  "
        wd = d.textlength(dash, font=fk)
        d.text((right - w2 - wd, 34), dash, font=fk, fill=DIM)
        d.text((right - w2 - wd - d.textlength(str(k1), font=fk), 34), str(k1), font=fk, fill=groups[0]["color"])
        d.text((right, 94), "KILLS", font=font("SemiBold", 13), fill=DIM, anchor="ra")

    max_dmg = max((p["damage"] for p in sb["players"]), default=1) or 1
    y = header_h
    cols = {"kda": 400, "dmg": 575, "cs": 735, "gold": 828, "items": 902}
    for g, gh in zip(groups, group_h):
        d.rounded_rectangle((PAD, y, W - PAD, y + gh - 14), radius=12, fill=PANEL)
        d.rounded_rectangle((PAD, y, PAD + 6, y + 44), radius=3, fill=g["color"])
        d.text((PAD + 22, y + 22), g["title"], font=font("Bold", 18), fill=g["color"], anchor="lm")
        tx = PAD + 22 + d.textlength(g["title"], font=font("Bold", 18)) + 14
        pill(d, int(tx), y + 12, "VICTORY" if g["win"] else "DEFEAT", font("Bold", 12),
             WIN_C if g["win"] else LOSS_C)
        d.text((W - PAD - 18, y + 22), g["right"], font=font("Medium", 15), fill=DIM, anchor="rm")
        hy = y + 44 + 13
        hf = font("SemiBold", 12)
        for label, x in (("PLAYER", 142 - 0), ("KDA", cols["kda"]), ("DAMAGE", cols["dmg"]),
                         ("CS", cols["cs"]), ("GOLD", cols["gold"]), ("ITEMS", cols["items"])):
            d.text((x if label != "PLAYER" else PAD + 118, hy), label, font=hf, fill=FAINT, anchor="lm")
        team_kills = max(g.get("kills") or sum(p["kills"] for p in g["players"]), 1)

        ry = y + 70
        for i, p in enumerate(g["players"]):
            hl = p["puuid"] in highlight
            bg = ROW_ME if hl else (ROW_ALT if i % 2 == 0 else PANEL)
            d.rectangle((PAD + 8, ry, W - PAD - 8, ry + LOL_ROW - 4), fill=bg)
            if hl:
                d.rectangle((PAD + 8, ry, PAD + 11, ry + LOL_ROW - 4), fill=GOLD)
            cy = ry + (LOL_ROW - 4) // 2
            # champion + level
            paste_icon(canvas, img(assets.champ_icon(p["champion"])), PAD + 20, cy - 24, 48, radius=10)
            lv = str(p["level"])
            lf = font("Bold", 11)
            lw = d.textlength(lv, font=lf) + 8
            d.rounded_rectangle((PAD + 20 + 48 - lw + 2, cy + 12, PAD + 20 + 50, cy + 27), radius=5, fill=(10, 10, 12))
            d.text((PAD + 20 + 50 - lw / 2 - 1, cy + 19.5), lv, font=lf, fill=TEXT, anchor="mm")
            # spells + keystone
            for j, s in enumerate(p["spells"][:2]):
                paste_icon(canvas, img(assets.spell_icon(s)), PAD + 76, cy - 23 + j * 24, 22, radius=4)
            paste_icon(canvas, img(assets.rune_icon(p["keystone"])), PAD + 100, cy - 23, 22, circle=True,
                       placeholder=(27, 29, 35))
            # name
            nx = PAD + 130
            nf = font("Bold" if hl else "SemiBold", 17)
            name = fit(d, p["name"], nf, cols["kda"] - nx - 20)
            d.text((nx, cy - 11), name, font=nf, fill=GOLD if hl else TEXT, anchor="lm")
            d.text((nx, cy + 12), fit(d, assets.champ_name(p["champion"]), font("Regular", 14), 200),
                   font=font("Regular", 14), fill=DIM, anchor="lm")
            # kda
            k, de, a = p["kills"], p["deaths"], p["assists"]
            ratio = (k + a) / max(de, 1)
            d.text((cols["kda"], cy - 11), f"{k} / {de} / {a}", font=font("Bold", 17), fill=TEXT, anchor="lm")
            kp = round(100 * (k + a) / team_kills)
            d.text((cols["kda"], cy + 12), "Perfect" if de == 0 else f"{ratio:.2f} KDA", font=font("SemiBold", 13),
                   fill=kda_color(99 if de == 0 else ratio), anchor="lm")
            d.text((cols["kda"] + 92, cy + 12), f"{kp}% KP", font=font("Medium", 13), fill=FAINT, anchor="lm")
            # damage bar
            d.text((cols["dmg"], cy - 11), f"{p['damage']:,}", font=font("SemiBold", 16), fill=TEXT, anchor="lm")
            bw = 130
            d.rounded_rectangle((cols["dmg"], cy + 9, cols["dmg"] + bw, cy + 16), radius=3, fill=(48, 51, 60))
            fill_w = max(4, int(bw * p["damage"] / max_dmg))
            d.rounded_rectangle((cols["dmg"], cy + 9, cols["dmg"] + fill_w, cy + 16), radius=3, fill=g["color"])
            # cs / gold
            mins = max(sb.get("duration", 0) / 60, 1)
            d.text((cols["cs"], cy - 11), str(p["cs"]), font=font("SemiBold", 16), fill=TEXT, anchor="lm")
            d.text((cols["cs"], cy + 12), f"{p['cs'] / mins:.1f}/m", font=font("Medium", 13), fill=DIM, anchor="lm")
            d.text((cols["gold"], cy - 11), fmt_k(p["gold"]), font=font("SemiBold", 16), fill=(240, 205, 120), anchor="lm")
            d.text((cols["gold"], cy + 12), f"vis {p['vision']}", font=font("Medium", 13), fill=DIM, anchor="lm")
            # items
            for j, it in enumerate(p["items"]):
                x = cols["items"] + j * 36 + (6 if j == 6 else 0)
                paste_icon(canvas, img(assets.item_icon(it)), x, cy - 17, 34, radius=6,
                           circle=(j == 6), placeholder=(44, 47, 56))
            ry += LOL_ROW
        y += gh
    d.text((W - PAD, H - 22), "LumenBot", font=font("SemiBold", 13), fill=FAINT, anchor="rm")
    return to_png(canvas)


# ---------------- Valorant ----------------
VAL_ROW = 58


async def render_val(assets: Assets, session, sb: dict, highlight: set) -> io.BytesIO:
    players = sb["players"]
    map_splash = assets.map_splash(sb.get("map"))
    urls = {map_splash}
    for p in players:
        urls.add(assets.agent_icon(p["agent"]))
        urls.add(assets.val_tier_icon(p["tier"]))
    await fetch_all(session, urls)

    teams = sb.get("teams") or {}
    mine = next((p["team"] for p in players if p["puuid"] in highlight), "red")
    if teams:
        order = [mine, "blue" if mine == "red" else "red"]
        groups = [{"side": s, "players": sorted([p for p in players if p["team"] == s], key=lambda p: -p["acs"]),
                   "rounds": teams.get(s, {}).get("rounds", 0), "win": teams.get(s, {}).get("win", False)}
                  for s in order]
    else:
        groups = [{"side": "all", "players": sorted(players, key=lambda p: (-p["kills"], -p["acs"])),
                   "rounds": None, "win": None}]
    mvp = max(players, key=lambda p: p["acs"])["puuid"] if players else None
    team_mvps = {g["players"][0]["puuid"] for g in groups if g["players"]}

    header_h = 130
    group_h = [44 + 26 + len(g["players"]) * VAL_ROW + 14 for g in groups]
    H = header_h + sum(group_h) + 40
    canvas = Image.new("RGBA", (W, H), BG + (255,))
    header_background(canvas, img(map_splash), header_h)
    d = ImageDraw.Draw(canvas)

    me = next((p for p in players if p["puuid"] in highlight), None)
    my_group = groups[0]
    if my_group["win"] is None:
        title, tc = "MATCH COMPLETE", TEXT
    elif teams.get(order[0], {}).get("rounds") == teams.get(order[1], {}).get("rounds"):
        title, tc = "DRAW", DIM
    else:
        title, tc = ("VICTORY", WIN_C) if my_group["win"] else ("DEFEAT", LOSS_C)
    d.text((PAD + 4, 30), title, font=font("Black", 46), fill=tc)
    sub = f"{sb.get('mode') or 'Valorant'}   ·   {sb.get('map') or ''}   ·   {sb.get('rounds', 0)} rounds"
    d.text((PAD + 6, 92), sub, font=font("Medium", 18), fill=(205, 208, 216))
    if teams:
        fk = font("Black", 44)
        a, b = str(groups[0]["rounds"]), str(groups[1]["rounds"])
        right = W - PAD - 6
        wb = d.textlength(b, font=fk)
        wd = d.textlength("  :  ", font=fk)
        c0 = VAL_RED if groups[0]["side"] == "red" else VAL_TEAL
        c1 = VAL_RED if groups[1]["side"] == "red" else VAL_TEAL
        d.text((right - wb, 34), b, font=fk, fill=c1)
        d.text((right - wb - wd, 34), "  :  ", font=fk, fill=DIM)
        d.text((right - wb - wd - d.textlength(a, font=fk), 34), a, font=fk, fill=c0)
        d.text((right, 94), "ROUNDS", font=font("SemiBold", 13), fill=DIM, anchor="ra")

    cols = {"acs": 470, "kda": 570, "kd": 715, "adr": 815, "hs": 905, "rank": 990}
    y = header_h
    for g, gh in zip(groups, group_h):
        color = VAL_RED if g["side"] == "red" else VAL_TEAL if g["side"] == "blue" else GOLD
        d.rounded_rectangle((PAD, y, W - PAD, y + gh - 14), radius=12, fill=PANEL)
        d.rounded_rectangle((PAD, y, PAD + 6, y + 44), radius=3, fill=color)
        label = {"red": "RED TEAM", "blue": "BLUE TEAM"}.get(g["side"], "ALL PLAYERS")
        d.text((PAD + 22, y + 22), label, font=font("Bold", 18), fill=color, anchor="lm")
        if g["win"] is not None:
            tx = PAD + 22 + d.textlength(label, font=font("Bold", 18)) + 14
            pill(d, int(tx), y + 12, "VICTORY" if g["win"] else "DEFEAT", font("Bold", 12),
                 WIN_C if g["win"] else LOSS_C)
            d.text((W - PAD - 18, y + 22), f"{g['rounds']} rounds won", font=font("Medium", 15), fill=DIM, anchor="rm")
        hy = y + 44 + 13
        for lab, x in (("PLAYER", PAD + 112), ("ACS", cols["acs"]), ("K / D / A", cols["kda"]),
                       ("K/D", cols["kd"]), ("ADR", cols["adr"]), ("HS%", cols["hs"]), ("RANK", cols["rank"])):
            d.text((x, hy), lab, font=font("SemiBold", 12), fill=FAINT, anchor="lm")

        ry = y + 70
        for i, p in enumerate(g["players"]):
            hl = p["puuid"] in highlight
            bg = ROW_ME if hl else (ROW_ALT if i % 2 == 0 else PANEL)
            d.rectangle((PAD + 8, ry, W - PAD - 8, ry + VAL_ROW - 4), fill=bg)
            if hl:
                d.rectangle((PAD + 8, ry, PAD + 11, ry + VAL_ROW - 4), fill=GOLD)
            cy = ry + (VAL_ROW - 4) // 2
            paste_icon(canvas, img(assets.agent_icon(p["agent"])), PAD + 20, cy - 22, 44, radius=10)
            tier_icon = img(assets.val_tier_icon(p["tier"]))
            if tier_icon is not None:
                paste_icon(canvas, tier_icon, PAD + 72, cy - 16, 32, radius=0, placeholder=PANEL)
            nx = PAD + 112
            nf = font("Bold" if hl else "SemiBold", 17)
            badge = "MVP" if p["puuid"] == mvp else "TEAM MVP" if p["puuid"] in team_mvps and teams else None
            max_name = cols["acs"] - nx - (100 if badge else 20)
            name = fit(d, p["name"], nf, max_name)
            d.text((nx, cy - 10), name, font=nf, fill=GOLD if hl else TEXT, anchor="lm")
            if badge:
                bx = nx + d.textlength(name, font=nf) + 10
                pill(d, int(bx), int(cy - 20), badge, font("Black", 11),
                     GOLD if badge == "MVP" else (200, 204, 214), h=19, pad_x=7)
            d.text((nx, cy + 13), f"#{p['tag']}  ·  {p['agent'] or '?'}", font=font("Regular", 13), fill=DIM, anchor="lm")
            d.text((cols["acs"], cy), str(p["acs"]), font=font("Bold", 19), fill=TEXT, anchor="lm")
            d.text((cols["kda"], cy), f"{p['kills']} / {p['deaths']} / {p['assists']}", font=font("SemiBold", 17),
                   fill=TEXT, anchor="lm")
            kd = p["kills"] / max(p["deaths"], 1)
            d.text((cols["kd"], cy), f"{kd:.2f}", font=font("Bold", 17),
                   fill=WIN_C if kd >= 1.2 else TEXT if kd >= 0.9 else LOSS_C, anchor="lm")
            d.text((cols["adr"], cy), str(p["adr"]), font=font("SemiBold", 17), fill=TEXT, anchor="lm")
            d.text((cols["hs"], cy), f"{p['hs']}%", font=font("SemiBold", 17), fill=TEXT, anchor="lm")
            d.text((cols["rank"], cy), fit(d, p["tier_name"], font("Medium", 15), W - PAD - 20 - cols["rank"]),
                   font=font("Medium", 15), fill=DIM, anchor="lm")
            ry += VAL_ROW
        y += gh
    d.text((W - PAD, H - 22), "LumenBot", font=font("SemiBold", 13), fill=FAINT, anchor="rm")
    return to_png(canvas)

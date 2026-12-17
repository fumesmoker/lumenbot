"""Guess-the-skin mini game: /game skinguess (practice), /game dailyskin (+1 coin), /wallet, /game top."""
import asyncio
import difflib
import io
import json
import logging
import random
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone

import aiohttp
import discord
from discord import app_commands
from PIL import Image, ImageDraw, ImageFilter

from catalog import title_text, with_title
from scoreboard import fetch_all, font, img

log = logging.getLogger("lumenbot.skingame")

MAX_GUESSES = 3
ZOOM = {"lol": [0.3, 0.5, 0.72],    # share of the picture shown after 0 / 1 / 2 wrong guesses
        "val": [0.34, 0.55, 0.8]}
GOLD_C, WIN_C, LOSS_C = 0xF7C948, 0x3BA55D, 0xED4245
GAME_NAMES = {"lol": "League of Legends", "val": "Valorant"}
COIN = "🪙"
W, H = 960, 540


# ---------------- skin pools ----------------
class SkinPool:
    def __init__(self):
        self.skins: dict[str, list[dict]] = {"lol": [], "val": []}

    async def load(self, session: aiohttp.ClientSession):
        async def get(url):
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=40)) as r:
                r.raise_for_status()
                return await r.json(content_type=None)
        try:
            v = (await get("https://ddragon.leagueoflegends.com/api/versions.json"))[0]
            data = (await get(f"https://ddragon.leagueoflegends.com/cdn/{v}/data/en_US/championFull.json"))["data"]
            out = []
            for cid, c in data.items():
                for s in c["skins"]:
                    if s["num"] == 0 or s["name"] == "default":
                        continue
                    out.append({"name": " ".join(s["name"].split()), "subject": c["name"], "subject_label": "Champion",
                                "aliases": [cid], "tag": " / ".join(c.get("tags") or []),
                                "url": f"https://ddragon.leagueoflegends.com/cdn/img/champion/splash/{cid}_{s['num']}.jpg",
                                "icon": f"https://ddragon.leagueoflegends.com/cdn/{v}/img/champion/{cid}.png"})
            # chromas ("Heartseeker Jinx (Ruby)") reuse the base skin's splash, so they can't be told apart
            names = {(s["subject"], s["name"]) for s in out}
            out = [s for s in out if not (re.search(r"\s\([^)]*\)$", s["name"]) and
                                          (s["subject"], re.sub(r"\s\([^)]*\)$", "", s["name"])) in names)]
            out.sort(key=lambda s: s["url"])
            self.skins["lol"] = out
        except Exception as ex:
            log.warning("Couldn't load LoL skins: %s", ex)
        try:
            tiers = {t["uuid"]: t for t in (await get("https://valorant-api.com/v1/contenttiers"))["data"]}
            out = []
            for w in (await get("https://valorant-api.com/v1/weapons"))["data"]:
                for s in w["skins"]:
                    tier = tiers.get(s.get("contentTierUuid") or "")
                    name = s["displayName"]
                    if not tier or name.startswith(("Standard", "Random Favorite")):
                        continue
                    url = ((s.get("chromas") or [{}])[0].get("fullRender") or s.get("displayIcon")
                           or ((s.get("levels") or [{}])[0].get("displayIcon")))
                    if not url:
                        continue
                    category = ((w.get("shopData") or {}).get("category") or "Melee").title()
                    out.append({"name": name, "subject": w["displayName"], "subject_label": "Weapon",
                                "aliases": ["knife"] if w["displayName"] == "Melee" else [], "tag": category,
                                "url": url, "icon": tier.get("displayIcon"),
                                "tier": tier.get("devName"),
                                "color": int((tier.get("highlightColor") or "f7c948ff")[:6], 16)})
            out.sort(key=lambda s: s["url"])
            self.skins["val"] = out
        except Exception as ex:
            log.warning("Couldn't load Valorant skins: %s", ex)
        log.info("Skin pool: %d LoL, %d Valorant", len(self.skins["lol"]), len(self.skins["val"]))

    def random(self, game: str, rng: random.Random | None = None) -> dict | None:
        pool = self.skins[game]
        return (rng or random).choice(pool) if pool else None


# ---------------- answer checking ----------------
def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", "", text.replace("/", ""))).strip()


def is_subject(guess: str, skin: dict) -> bool:
    """Is this the right champion / weapon? Forgiving about typos, '&' names and Wukong-style ids."""
    g = norm(guess)
    if len(g) < 2:
        return False
    for target in {norm(skin["subject"]), *(norm(a) for a in skin.get("aliases", []))}:
        if g == target or (len(g) >= 4 and target.startswith(g)):
            return True
        if difflib.SequenceMatcher(None, g, target).ratio() >= 0.8:
            return True
    return False


def letter_hint(text: str) -> str:
    return "  ".join(w[0] + "·" * (len(w) - 1) if w[0].isalnum() else w for w in text.split())


def skin_options(pool: list[dict], skin: dict, seed: str, n: int = 4) -> list[str]:
    """The real skin plus up to n-1 other skins of the same champion / weapon, in a fixed shuffled order."""
    rng = random.Random(seed + ":options")
    others = sorted({s["name"] for s in pool if s["subject"] == skin["subject"] and s["name"] != skin["name"]})
    picks = rng.sample(others, min(n - 1, len(others)))
    if not picks:
        picks.append(f"Original {skin['subject']}")
    names = picks + [skin["name"]]
    rng.shuffle(names)
    return names


# ---------------- pictures ----------------
def _rounded(im: Image.Image, radius=26) -> Image.Image:
    mask = Image.new("L", im.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, im.width - 1, im.height - 1), radius, fill=255)
    out = Image.new("RGBA", im.size, (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    return out


def _focus(seed: str, box: tuple[int, int, int, int], game: str, src: Image.Image) -> tuple[float, float]:
    rng = random.Random(seed)
    x0, y0, x1, y1 = box
    if game == "lol":   # splash arts keep the champion around the middle
        return x0 + (x1 - x0) * rng.uniform(0.35, 0.65), y0 + (y1 - y0) * rng.uniform(0.25, 0.55)
    alpha = src.getchannel("A")
    for _ in range(200):  # aim at the gun itself, not the transparent space around it
        x, y = rng.uniform(x0 + (x1 - x0) * 0.2, x1 - (x1 - x0) * 0.2), rng.uniform(y0, y1)
        if alpha.getpixel((int(x), int(y))) > 200:
            return x, y
    return (x0 + x1) / 2, (y0 + y1) / 2


def _crop(src: Image.Image, box, frac: float, focus, aspect: float):
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    cw = max(40, bw * frac)
    ch = cw / aspect
    if ch > bh:
        ch, cw = bh, bh * aspect
    cx = min(max(focus[0], x0 + cw / 2), x1 - cw / 2) if cw < bw else (x0 + x1) / 2
    cy = min(max(focus[1], y0 + ch / 2), y1 - ch / 2) if ch < bh else (y0 + y1) / 2
    return src.crop((int(cx - cw / 2), int(cy - ch / 2), int(cx + cw / 2), int(cy + ch / 2)))


def _pill(d: ImageDraw.ImageDraw, text: str, x: int, y: int, fill=(16, 17, 21, 215), fg=(247, 201, 72)):
    f = font("Bold", 22)
    tw = d.textlength(text, font=f)
    d.rounded_rectangle((x, y, x + tw + 32, y + 40), 20, fill=fill)
    d.text((x + 16, y + 20), text, font=f, fill=fg, anchor="lm")


def render(skin: dict, game: str, stage: int | None, seed: str) -> bytes:
    """stage = number of wrong guesses so far, or None to reveal the whole skin."""
    src = img(skin["url"])
    if src is None:
        raise RuntimeError("skin art missing")
    if game == "lol":
        box = (0, 0, src.width, src.height)
        if stage is None:
            pic = src.copy()
        else:
            pic = _crop(src, box, ZOOM[game][stage], _focus(seed, box, game, src), W / H)
        canvas = pic.convert("RGB").resize((W, H), Image.LANCZOS).convert("RGBA")
    else:
        color = skin.get("color", GOLD_C)
        rgb = ((color >> 16) & 255, (color >> 8) & 255, color & 255)
        canvas = Image.new("RGBA", (W, H), (16, 17, 21, 255))
        glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(glow).ellipse((W * 0.15, H * 0.05, W * 0.85, H * 0.95), fill=rgb + (95,))
        canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(110)))
        box = src.getbbox() or (0, 0, src.width, src.height)
        if stage is None:
            pic = src.crop(box)
            scale = min((W - 120) / pic.width, (H - 120) / pic.height)
        else:
            pic = _crop(src, box, ZOOM[game][stage], _focus(seed, box, game, src), W / H)
            scale = min(W / pic.width, H / pic.height)
        pic = pic.resize((max(1, int(pic.width * scale)), max(1, int(pic.height * scale))), Image.LANCZOS)
        canvas.alpha_composite(pic, ((W - pic.width) // 2, (H - pic.height) // 2))
    if stage is not None:
        # soft vignette so it feels like peeking through a lens
        vig = Image.new("L", (W, H), 0)
        ImageDraw.Draw(vig).rectangle((0, 0, W - 1, H - 1), outline=170, width=40)
        shade = Image.new("RGBA", (W, H), (8, 8, 12, 0))
        shade.putalpha(vig.filter(ImageFilter.GaussianBlur(40)))
        canvas.alpha_composite(shade)
        d = ImageDraw.Draw(canvas)
        _pill(d, f"ZOOM  x{1 / ZOOM[game][stage]:.1f}", 24, 24)
        _pill(d, f"GUESS {min(stage + 1, MAX_GUESSES)} / {MAX_GUESSES}", W - 190, 24)
    out = _rounded(canvas)
    border = ImageDraw.Draw(out)
    border.rounded_rectangle((1, 1, W - 2, H - 2), 26, outline=(247, 201, 72, 200), width=3)
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    return buf.getvalue()


# ---------------- round state + embeds ----------------
def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def until_reset() -> str:
    now = datetime.now(timezone.utc)
    left = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), timezone.utc) - now
    h, m = divmod(int(left.total_seconds()) // 60, 60)
    return f"{h}h {m}m"


def squares(r: "Round") -> str:
    """Spoiler-free result line: a red square per miss, green for each step solved."""
    cells = ["🟥"] * len(r.wrong)
    if r.found_by:
        first_skin_miss = next((i for i, (_, x) in enumerate(r.wrong) if x in r.options), len(r.wrong))
        cells.insert(first_skin_miss, "🟩")
    if r.winner:
        cells.append("🟩")
    return " ".join(cells) or "⬛"


class Round:
    """Step 1: name the champion / weapon. Step 2: pick the skin from a few options. 3 misses in total."""

    def __init__(self, game: str, skin: dict, seed: str, daily: bool, owner: discord.abc.User, options: list[str]):
        self.game, self.skin, self.seed, self.daily, self.owner = game, skin, seed, daily, owner
        self.options = options
        self.wrong: list[tuple[str, str]] = []      # (who, guess) for every miss, either step
        self.found_by: str | None = None            # who named the champion / weapon
        self.hint_step: int | None = None           # which step a 💡 hint token was used on
        self.removed: list[str] = []                # skin options a step-2 hint took away
        self.winner: str | None = None
        self.lost = False
        self.lock = asyncio.Lock()

    @property
    def done(self) -> bool:
        return self.winner is not None or self.lost

    @property
    def step(self) -> int:
        return 2 if self.found_by else 1

    def state(self) -> dict:
        return {"wrong": [list(x) for x in self.wrong], "found_by": self.found_by,
                "hint_step": self.hint_step, "removed": self.removed}

    def restore(self, raw: str):
        data = json.loads(raw)
        if isinstance(data, list):          # rounds saved before the two-step version
            data = {"wrong": data}
        self.wrong = [tuple(x) for x in data.get("wrong", [])]
        self.found_by = data.get("found_by")
        self.hint_step = data.get("hint_step")
        self.removed = data.get("removed") or []

    def picture(self) -> discord.File:
        stage = None if self.done else min(len(self.wrong), MAX_GUESSES - 1)
        return discord.File(io.BytesIO(render(self.skin, self.game, stage, self.seed)), filename="skin.png")

    def embed(self, reward: str | None = None) -> discord.Embed:
        g, s = self.game, self.skin
        label = s["subject_label"].lower()
        color = s.get("color", GOLD_C) if g == "val" else GOLD_C
        title = (f"📅 Daily Skin · {datetime.now(timezone.utc):%b %d}" if self.daily else "🎨 Guess the Skin")
        if self.winner:
            n = len(self.wrong)
            e = discord.Embed(title=f"✅ {s['name']}", color=WIN_C,
                              description=f"**{self.winner}** got it" + (" with no misses! 🎯" if not n else
                                          f" with {n} miss{'es' if n != 1 else ''}!"))
        elif self.lost:
            e = discord.Embed(title=f"❌ {s['name']}", color=LOSS_C,
                              description="Out of guesses. That was the answer above. Better luck next time!")
        elif self.step == 1:
            e = discord.Embed(title=title, color=color,
                              description=f"**Step 1 of 2:** which **{label}** is this?\n"
                                          f"Press **Guess the {label}** and type its name. Every miss zooms out.")
        else:
            e = discord.Embed(title=title, color=color,
                              description=f"✅ **{self.found_by}** named the {label}: **{s['subject']}**\n"
                                          f"**Step 2 of 2:** which skin is it? Pick one below.")
        e.add_field(name="Lives", value=hearts(len(self.wrong)), inline=True)
        sub_mark = "✅" if (self.found_by or self.winner) else ("❌" if self.lost else "⬜")
        skin_mark = "✅" if self.winner else ("❌" if self.lost else "⬜")
        e.add_field(name="Progress", value=f"{sub_mark} {s['subject_label']}   {skin_mark} Skin", inline=True)
        if not self.done and self.step == 1 and (self.wrong or self.hint_step == 1):
            hints = [f"🔤 `{letter_hint(s['subject'])}`"]
            if (len(self.wrong) >= 2 or self.hint_step == 1) and s.get("tag"):
                hints.append(f"🧩 {'Class' if g == 'lol' else 'Type'}: **{s['tag']}**")
            e.add_field(name="Hints" + (" 💡" if self.hint_step == 1 else ""), value="\n".join(hints), inline=True)
        if not self.done and self.step == 2 and self.hint_step == 2:
            e.add_field(name="Hint 💡", value="Two wrong skins were removed.", inline=True)
        if self.wrong:
            e.add_field(name="Misses", value="\n".join(f"❌ {w}: *{discord.utils.escape_markdown(x)[:60]}*"
                                                       for w, x in self.wrong[-MAX_GUESSES:]), inline=False)
        if reward:
            e.add_field(name="Reward", value=reward, inline=False)
        e.set_image(url="attachment://skin.png")
        if self.done and s.get("icon"):
            e.set_thumbnail(url=s["icon"])   # champion portrait / Valorant edition badge
        if self.daily:
            foot = f"Daily · solve it for +1 {COIN} · new skin in {until_reset()}"
        else:
            foot = "Practice round · anyone can guess · play /game dailyskin for coins"
        if g == "val" and s.get("tier") and self.done:
            foot = f"{s['tier']} edition · " + foot
        e.set_footer(text=f"{GAME_NAMES[g]} · {foot}")
        return e


def hearts(wrong: int) -> str:
    left = max(0, MAX_GUESSES - wrong)
    return " ".join(["❤️"] * left + ["🖤"] * (MAX_GUESSES - left))


def wallet_embed(user: discord.abc.User, w: dict) -> discord.Embed:
    e = discord.Embed(color=GOLD_C, title=f"{COIN} {w['coins']:,} coin{'s' if w['coins'] != 1 else ''}")
    e.set_author(name=f"{with_title(user.display_name, w.get('title'))} · wallet", icon_url=user.display_avatar.url)
    e.add_field(name="🔥 Daily streak", value=f"**{w['streak']}** day{'s' if w['streak'] != 1 else ''}", inline=True)
    e.add_field(name="🏆 Best streak", value=f"**{w['best_streak']}**", inline=True)
    e.add_field(name="📅 Dailies solved", value=f"**{w['daily_solves']}** / {w['daily_played']}", inline=True)
    e.add_field(name="🎨 Practice solves", value=f"**{w['practice_solves']}**", inline=True)
    done_today = ", ".join(GAME_NAMES[g] for g in w["today_done"]) or "none yet"
    e.add_field(name="Today", value=f"Played: {done_today}", inline=True)
    e.add_field(name="🎒 Inventory", value=f"💡 {w.get('hints', 0)} hint{'s' if w.get('hints', 0) != 1 else ''} · "
                                          f"🧊 {w.get('freezes', 0)} streak freeze{'s' if w.get('freezes', 0) != 1 else ''} · "
                                          f"🏷️ {len(w.get('titles', []))} title{'s' if len(w.get('titles', [])) != 1 else ''}\n"
                                          f"Spend coins with `/shop`", inline=False)
    e.set_footer(text=f"Earn 1 {COIN} for each daily skin you solve (LoL + Valorant = 2 a day) · resets in {until_reset()}")
    return e


# ---------------- views ----------------
class GuessModal(discord.ui.Modal):
    def __init__(self, view: "RoundView"):
        r = view.round
        super().__init__(title=f"Which {r.skin['subject_label'].lower()} is it?")
        self.view = view
        example = "Jinx" if r.game == "lol" else "Vandal"
        self.answer = discord.ui.TextInput(label=f"{r.skin['subject_label']} name", placeholder=f"e.g. {example}",
                                           max_length=40)
        self.add_item(self.answer)

    async def on_submit(self, inter: discord.Interaction):
        await self.view.guess_subject(inter, str(self.answer.value))


class SkinButton(discord.ui.Button):
    def __init__(self, name: str, row: int):
        super().__init__(label=name[:80], style=discord.ButtonStyle.primary, row=row)
        self.skin_name = name

    async def callback(self, inter: discord.Interaction):
        await self.view.pick_skin(inter, self)


class RoundView(discord.ui.View):
    def __init__(self, game_cog: "SkinGame", rnd: Round):
        super().__init__(timeout=900)
        self.cog, self.round = game_cog, rnd
        self.message: discord.Message | None = None
        self.picked_wrong: set[str] = {x for _, x in rnd.wrong if x in rnd.options}
        self.build()

    def build(self):
        self.clear_items()
        r = self.round
        if r.done:
            return
        if r.step == 1:
            b = discord.ui.Button(label=f"Guess the {r.skin['subject_label'].lower()}", emoji="✏️",
                                  style=discord.ButtonStyle.success, row=0)
            b.callback = self.open_modal
            self.add_item(b)
        else:
            shown = [n for n in r.options if n not in r.removed]
            for i, name in enumerate(shown):   # two per row so long skin names stay readable
                btn = SkinButton(name, i // 2)
                if name in self.picked_wrong:
                    btn.disabled, btn.style = True, discord.ButtonStyle.secondary
                self.add_item(btn)
        if r.hint_step is None:
            hint = discord.ui.Button(label="Use hint", emoji="💡", style=discord.ButtonStyle.secondary, row=2)
            hint.callback = self.use_hint
            self.add_item(hint)
        give = discord.ui.Button(label="Give up", emoji="🏳️", style=discord.ButtonStyle.secondary, row=2)
        give.callback = self.give_up
        self.add_item(give)

    async def use_hint(self, inter: discord.Interaction):
        r = self.round
        async with r.lock:
            if r.done or r.hint_step is not None:
                return await inter.response.send_message("A hint was already used this round.", ephemeral=True)
            if not self.cog.db.use_hint(inter.user.id):
                return await inter.response.send_message(
                    "You don't have any 💡 hint tokens. Buy them with `/shop` (3 🪙 each).", ephemeral=True)
            r.hint_step = r.step
            if r.step == 2:
                wrong = [n for n in r.options if n != r.skin["name"] and n not in self.picked_wrong]
                r.removed = wrong[:2]
            await self.update(inter)

    async def interaction_check(self, inter: discord.Interaction) -> bool:
        if self.round.daily and inter.user.id != self.round.owner.id:
            await inter.response.send_message("This daily round belongs to someone else. Start yours with "
                                              "`/game dailyskin`.", ephemeral=True)
            return False
        return True

    async def open_modal(self, inter: discord.Interaction):
        if self.round.done or self.round.step != 1:
            return await inter.response.send_message("That step is already done.", ephemeral=True)
        await inter.response.send_modal(GuessModal(self))

    async def give_up(self, inter: discord.Interaction):
        if not self.round.daily and inter.user.id != self.round.owner.id:
            return await inter.response.send_message("Only the person who started this round can give up.",
                                                     ephemeral=True)
        async with self.round.lock:
            if self.round.done:
                return await inter.response.send_message("This round is already over.", ephemeral=True)
            self.round.lost = True
            await self.finish(inter)

    def _miss(self, who: str, text: str):
        r = self.round
        r.wrong.append((who, text))
        if len(r.wrong) >= MAX_GUESSES:
            r.lost = True

    async def guess_subject(self, inter: discord.Interaction, text: str):
        r = self.round
        async with r.lock:
            if r.done or r.step != 1:
                return await inter.response.send_message("Too late, someone already got that!", ephemeral=True)
            if is_subject(text, r.skin):
                r.found_by = inter.user.display_name
            else:
                self._miss(inter.user.display_name, text.strip())
            await self.update(inter)

    async def pick_skin(self, inter: discord.Interaction, btn: SkinButton):
        r = self.round
        async with r.lock:
            if r.done or r.step != 2 or btn.skin_name in self.picked_wrong:
                return await inter.response.send_message("That option isn't available any more.", ephemeral=True)
            if btn.skin_name == r.skin["name"]:
                r.winner = inter.user.display_name
            else:
                self.picked_wrong.add(btn.skin_name)
                self._miss(inter.user.display_name, btn.skin_name)
            await self.update(inter)

    async def update(self, inter: discord.Interaction):
        r = self.round
        if r.done:
            return await self.finish(inter)
        if r.daily:
            self.cog.db.daily_save(r.owner.id, r.game, r.seed.split(":")[1], r.state(), "playing")
        self.build()
        file = await asyncio.to_thread(r.picture)
        await inter.response.edit_message(embed=r.embed(), attachments=[file], view=self)

    async def finish(self, inter: discord.Interaction):
        r, db = self.round, self.cog.db
        reward = None
        if r.daily:
            day = r.seed.split(":")[1]
            db.daily_save(r.owner.id, r.game, day, r.state(), "won" if r.winner else "lost")
            if r.winner:
                w = db.award_daily(r.owner.id, day)
                reward = f"+1 {COIN}  →  **{w['coins']:,}** in your wallet · 🔥 {w['streak']} day streak"
            else:
                reward = f"No coins this time. Come back in {until_reset()} for a new skin."
        elif r.winner:
            db.practice_win(inter.user.id)
        self.stop()
        view = None if r.daily else AgainView(self.cog, r.game)
        file = await asyncio.to_thread(r.picture)
        await inter.response.edit_message(embed=r.embed(reward), attachments=[file], view=view)
        if r.daily and inter.channel:
            share = discord.Embed(
                color=WIN_C if r.winner else LOSS_C,
                description=(f"**{with_title(r.owner.display_name, self.cog.db.title_of(r.owner.id))}** "
                             + (f"solved today's {GAME_NAMES[r.game]} skin! +1 {COIN}" if r.winner
                                else f"missed today's {GAME_NAMES[r.game]} skin.")
                             + f"\n{squares(r)}"))
            share.set_author(name=f"📅 Daily Skin · {datetime.now(timezone.utc):%b %d}")
            share.set_footer(text="Your turn: /game dailyskin")
            try:
                await inter.followup.send(embed=share, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass

    async def on_timeout(self):
        if self.round.daily or self.round.done or not self.message:
            return
        self.round.lost = True
        try:
            file = await asyncio.to_thread(self.round.picture)
            await self.message.edit(embed=self.round.embed(), attachments=[file],
                                    view=AgainView(self.cog, self.round.game))
        except discord.HTTPException:
            pass


class AgainView(discord.ui.View):
    def __init__(self, game_cog: "SkinGame", game: str):
        super().__init__(timeout=900)
        self.cog, self.game = game_cog, game

    @discord.ui.button(label="Next skin", emoji="🔁", style=discord.ButtonStyle.primary)
    async def again(self, inter: discord.Interaction, _):
        await self.cog.start_practice(inter, self.game)


# ---------------- commands ----------------
GAME_CHOICES = [app_commands.Choice(name="League of Legends", value="lol"),
                app_commands.Choice(name="Valorant", value="val")]


class SkinGame:
    def __init__(self, bot):
        self.bot, self.db, self.pool = bot, bot.db, SkinPool()

    async def load(self):
        await self.pool.load(self.bot.session)

    async def _ready_skin(self, game: str, rng: random.Random | None = None) -> dict | None:
        for _ in range(6):
            skin = self.pool.random(game, rng)
            if not skin:
                return None
            await fetch_all(self.bot.session, [skin["url"]])
            if img(skin["url"]) is not None:
                return skin
        return None

    async def start_practice(self, inter: discord.Interaction, game: str):
        await inter.response.defer(thinking=True)
        skin = await self._ready_skin(game)
        if not skin:
            return await inter.followup.send("Couldn't load any skins right now. Try again in a minute.")
        seed = f"p:{random.random()}"
        r = Round(game, skin, seed, False, inter.user, skin_options(self.pool.skins[game], skin, seed))
        view = RoundView(self, r)
        self.db.note_player(inter.guild_id, inter.user.id, inter.user.display_name)
        file = await asyncio.to_thread(r.picture)
        view.message = await inter.followup.send(embed=r.embed(), file=file, view=view,
                                                 allowed_mentions=discord.AllowedMentions.none(), wait=True)

    async def start_daily(self, inter: discord.Interaction, game: str):
        await inter.response.defer(thinking=True, ephemeral=True)
        day = today()
        skin = await self._ready_skin(game, random.Random(f"lumenbot-daily:{game}:{day}"))
        if not skin:
            return await inter.followup.send("Couldn't load today's skin. Try again in a minute.", ephemeral=True)
        self.db.note_player(inter.guild_id, inter.user.id, inter.user.display_name)
        seed = f"d:{day}:{game}"
        r = Round(game, skin, seed, True, inter.user, skin_options(self.pool.skins[game], skin, seed))
        state = self.db.daily_get(inter.user.id, game, day)
        if state:
            r.restore(state["guesses"])
            if state["status"] == "won":
                r.winner = inter.user.display_name
            elif state["status"] == "lost":
                r.lost = True
        else:
            self.db.daily_save(inter.user.id, game, day, r.state(), "playing")
        file = await asyncio.to_thread(r.picture)
        if r.done:
            note = (f"You already played today's {GAME_NAMES[game]} skin. New one in **{until_reset()}**.")
            return await inter.followup.send(content=note, embed=r.embed(), file=file, ephemeral=True)
        view = RoundView(self, r)
        await inter.followup.send(embed=r.embed(), file=file, view=view, ephemeral=True)

    def register(self, tree: app_commands.CommandTree):
        group = app_commands.Group(name="game", description="Mini games", guild_only=True)

        @group.command(name="skinguess", description="Guess a random skin from a zoomed-in picture (practice)")
        @app_commands.choices(game=GAME_CHOICES)
        @app_commands.describe(game="Which game's skins (default: League of Legends)")
        async def skinguess(inter: discord.Interaction, game: app_commands.Choice[str] | None = None):
            await self.start_practice(inter, game.value if game else "lol")

        @group.command(name="dailyskin", description="Today's skin: solve it for +1 coin")
        @app_commands.choices(game=GAME_CHOICES)
        @app_commands.describe(game="Which game's daily skin (default: League of Legends)")
        async def dailyskin(inter: discord.Interaction, game: app_commands.Choice[str] | None = None):
            await self.start_daily(inter, game.value if game else "lol")

        @group.command(name="top", description="Richest players in this server")
        async def top(inter: discord.Interaction):
            rows = self.db.top_coins(inter.guild_id)
            if not rows:
                return await inter.response.send_message(embed=discord.Embed(
                    color=GOLD_C, description=f"No one has any coins yet. Solve `/game dailyskin` to earn the first {COIN}!"))
            medals = ["🥇", "🥈", "🥉"]
            lines = [f"{medals[i] if i < 3 else f'`#{i + 1}`'} **{discord.utils.escape_markdown(r['name'])}**"
                     + (f" *{title_text(r.get('title'))}*" if r.get("title") else "") + " · "
                     f"{COIN} {r['coins']:,}" + (f" · 🔥 {r['streak']}" if r["streak"] else "")
                     for i, r in enumerate(rows)]
            e = discord.Embed(title=f"{COIN} Coin leaderboard", color=GOLD_C, description="\n".join(lines))
            e.set_footer(text="Earn coins with /game dailyskin")
            if inter.guild and inter.guild.icon:
                e.set_thumbnail(url=inter.guild.icon.url)
            await inter.response.send_message(embed=e, allowed_mentions=discord.AllowedMentions.none())

        tree.add_command(group)

        @tree.command(name="wallet", description="Show your coins and daily streak")
        @app_commands.describe(user="Whose wallet (default: you)")
        async def wallet(inter: discord.Interaction, user: discord.User | None = None):
            who = user or inter.user
            await inter.response.send_message(embed=wallet_embed(who, self.db.wallet(who.id)),
                                              allowed_mentions=discord.AllowedMentions.none())

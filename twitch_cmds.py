"""League of Legends chat commands for Twitch: !rank !lastgame !score !today !bans !runes !average !mmr !cutoff
!vs !with !as !pros !autofills !lumen. Every answer is about the streamer's linked LoL account."""
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import json
import logging
import os
import random
import re
import time
from pathlib import Path

import chatfilter
from autofill import Autofill
from lolpros import LolPros
from http_util import ApiError
from lol import APEX, DIVISIONS, QUEUES, TIERS, rank_abs, rank_display

log = logging.getLogger("lumenbot.twitch.cmds")

SERVER_NAMES = {"na1": "NA", "euw1": "EUW", "eun1": "EUNE", "kr": "KR", "br1": "BR", "la1": "LAN", "la2": "LAS",
                "oc1": "OCE", "tr1": "TR", "ru": "RU", "jp1": "JP", "me1": "ME", "sg2": "SG", "tw2": "TW", "vn2": "VN"}
def site_host() -> str:
    """The website address without https://, from PUBLIC_URL in .env (read late: .env loads after imports)."""
    return re.sub(r"^https?://", "", os.getenv("PUBLIC_URL", "")).rstrip("/") or "localhost:8787"
# !today: "today" starts at 6am in the server's main time zone, so a late-night session stays one day.
DAY_RESET_HOUR = 6
DAY_ZONE = {"euw1": "Europe/Paris", "eun1": "Europe/Warsaw", "na1": "America/Chicago", "kr": "Asia/Seoul",
            "br1": "America/Sao_Paulo", "la1": "America/Mexico_City", "la2": "America/Argentina/Buenos_Aires",
            "oc1": "Australia/Sydney", "tr1": "Europe/Istanbul", "ru": "Europe/Moscow", "jp1": "Asia/Tokyo",
            "me1": "Asia/Dubai", "sg2": "Asia/Singapore", "tw2": "Asia/Taipei", "vn2": "Asia/Ho_Chi_Minh"}
TODAY_QUEUES = {420, 440, 400, 430, 480, 490}   # solo, flex, draft, blind, swiftplay, quickplay
# Built-in commands a streamer can switch off: (key, description). Aliases map to the same key.
BUILTINS = [
    ("rank", "Rank, LP, winrate and wins to the next division"), ("lastgame", "Last ranked game"), ("score", "Wins, losses and LP over the last 12 hours"),
    ("today", "Today's games as 🟦 wins and 🟥 losses, with winrate"),
    ("mmr", "MMR estimate"), ("cutoff", "Grandmaster and Challenger cutoffs"), ("opgg", "op.gg profile link"),
    ("bans", "Bans in the live game"), ("runes", "Runes in the live game"), ("average", "Average rank in the lobby"),
    ("autofills", "Who's off their main role"), ("pros", "Pro players in the game"), ("vs", "Record against a player"),
    ("with", "Record with a player"), ("as", "Stats on a champion"), ("lumen", "Command list"),
    ("addcom", "Mods can add, edit and delete custom commands in chat (!addcom, !editcom, !delcom)"),
    ("addtimer", "Mods can add, list and delete timed messages in chat (!addtimer, !timers, !deltimer)"),
    ("playsound", "Play a jumpscare sound on stream through your OBS overlay"),
    ("sr", "Song requests: !sr <YouTube, SoundCloud or Spotify link, or a song name with Spotify>, !song, !queue, !wrongsong, !voteskip (mods: !skip)"),
]
SOUND_WHO = {"everyone": "Everyone", "subs": "Subs, VIPs and mods", "mods": "Mods only"}
TW_LIMITS = {"commands": 25, "timers": 10, "message": 400, "every_min": 5, "every_max": 240}
MOD_ONLY = {"addcom", "addtimer"}
SECTION_OWN = {"addcom", "addtimer", "playsound", "sr"}       # built-ins that follow their own dashboard section, not "Built-in commands"                       # built-ins only the streamer and mods can use, left out of !lumen
BUILTIN_KEY = {"!rank": "rank", "!elo": "rank", "!lastgame": "lastgame", "!score": "score", "!today": "today", "!mmr": "mmr",
               "!cutoff": "cutoff", "!opgg": "opgg", "!op.gg": "opgg", "!bans": "bans", "!runes": "runes",
               "!average": "average", "!avg": "average", "!autofills": "autofills", "!autofill": "autofills",
               "!pros": "pros", "!vs": "vs", "!with": "with", "!as": "as",
               "!lumen": "lumen", "!commands": "lumen", "!lumenbot": "lumen",
               "!addcom": "addcom", "!editcom": "addcom", "!delcom": "addcom",
               "!addtimer": "addtimer", "!timers": "addtimer", "!deltimer": "addtimer",
               "!playsound": "playsound", "!sound": "playsound", "!jumpscare": "playsound",
               "!sr": "sr", "!songrequest": "sr", "!song": "sr", "!currentsong": "sr", "!np": "sr", "!queue": "sr",
               "!songs": "sr", "!wrongsong": "sr", "!removesong": "sr", "!skip": "sr", "!skipsong": "sr", "!voteskip": "sr"}
RESERVED = set(k.lstrip("!") for k in BUILTIN_KEY)
SIDE = {100: "🔵", 200: "🔴"}
ROLE_NAMES = {"TOP": "Top", "JUNGLE": "Jungle", "MIDDLE": "Mid", "BOTTOM": "ADC", "UTILITY": "Support"}
_TTV = re.compile(r"^(?:ttv|twtv|twitch)[\s_.\-]*([a-z0-9_]{3,25})$|^([a-z0-9_]{3,25})[\s_.\-]*(?:ttv|twtv|twitch)$", re.IGNORECASE)


def twitch_name_guesses(riot_id: str) -> list[str]:
    """Riot names like 'twtv Peng04' or 'Peng04 TTV' usually mean the player streams as 'peng04'."""
    m = _TTV.match(riot_id.split("#")[0].strip())
    if not m:
        return []
    login = (m.group(1) or m.group(2)).lower()
    return [login] if 4 <= len(login) <= 25 else []
_PICK = re.compile(r"\{pick:((?:[^{}]|\{\w+\})*)\}", re.I)   # options may hold simple variables like {user}
_RAND = re.compile(r"\{rand:\s*(-?\d+(?:\.\d+)?)\s*(?:-|to|,)\s*(-?\d+(?:\.\d+)?)\s*\}", re.I)


def roll(text: str) -> str:
    """{pick:a|b|c} -> one option at random; {rand:0.5-15.5} -> a random number with as many decimals as the bounds."""
    def pick(m):
        opts = [o.strip() for o in m.group(1).split("|") if o.strip()]
        return random.choice(opts) if opts else ""

    def rnd(m):
        a, b = m.group(1), m.group(2)
        dec = min(3, max(len(x.split(".")[1]) if "." in x else 0 for x in (a, b)))
        lo, hi = sorted((float(a), float(b)))
        return str(random.randint(int(lo), int(hi))) if dec == 0 else f"{random.uniform(lo, hi):.{dec}f}"
    return _RAND.sub(rnd, _PICK.sub(pick, text))


def check_custom(db, uid, name: str, resp: str, cid=None) -> str | None:
    """The rules for a custom command (dashboard and chat alike). Returns an error, or None if it's fine."""
    if not re.fullmatch(r"[a-z0-9_]{1,24}", name):
        return "Command names can use letters, numbers and _ only (up to 24)."
    if name in RESERVED:
        return f"!{name} is a built-in LumenBot command. Pick another name, or switch the built-in off."
    if not resp:
        return "Write what the bot should reply."
    if len(resp) > TW_LIMITS["message"]:
        return f"Replies can be up to {TW_LIMITS['message']} characters."
    if not (chatfilter.is_clean(name) and chatfilter.is_clean(resp)):
        return chatfilter.BLOCKED_MESSAGE
    other = db.twitch_custom_get(uid, name)
    if other and other["id"] != cid:
        return f"You already have a !{name} command."
    if not cid and len(db.twitch_customs(uid)) >= TW_LIMITS["commands"]:
        return f"You can have up to {TW_LIMITS['commands']} custom commands."
    return None


def check_timer(db, uid, msg: str, tid=None) -> str | None:
    """The rules for a timed message (dashboard and chat alike). Returns an error, or None if it's fine."""
    if not msg:
        return "Write the message the bot should post."
    if len(msg) > TW_LIMITS["message"]:
        return f"Messages can be up to {TW_LIMITS['message']} characters."
    if not chatfilter.is_clean(msg):
        return chatfilter.BLOCKED_MESSAGE
    if not tid and len(db.twitch_timers(uid)) >= TW_LIMITS["timers"]:
        return f"You can have up to {TW_LIMITS['timers']} timed messages."
    return None


def is_sub(tags: dict) -> bool:
    """A subscriber or VIP (mods count too, see is_mod)."""
    badges = {b.split("/")[0] for b in (tags.get("badges") or "").split(",") if b}
    return tags.get("subscriber") == "1" or tags.get("vip") == "1" or bool(badges & {"subscriber", "founder", "vip"})


def is_mod(tags: dict, channel: str) -> bool:
    """The streamer or one of their moderators (from the chat message's tags)."""
    badges = tags.get("badges") or ""
    return (tags.get("mod") == "1" or any(b.split("/")[0] in ("broadcaster", "moderator", "lead_moderator")
                                          for b in badges.split(",") if b)
            or (tags.get("user-id") and tags.get("user-id") == tags.get("room-id")))


PROS_FILE = Path(os.getenv("PROS_FILE", Path(__file__).with_name("pros.json")))
DIV_NAMES = {v: k for k, v in DIVISIONS.items()}
OPGG_REGIONS = {"na1": "na", "euw1": "euw", "eun1": "eune", "kr": "kr", "br1": "br", "la1": "lan", "la2": "las",
                "oc1": "oce", "tr1": "tr", "ru": "ru", "jp1": "jp", "me1": "me", "sg2": "sg", "tw2": "tw", "vn2": "vn"}


def opgg_url(name: str, tag: str, platform: str) -> str:
    from urllib.parse import quote
    return f"https://op.gg/lol/summoners/{OPGG_REGIONS.get(platform, 'euw')}/{quote(name, safe='')}-{quote(tag, safe='')}"


def abs_to_rank(value: float) -> str:
    """Inverse of rank_abs: 1745 -> 'Emerald II 45 LP' (used for averages)."""
    value = round(value)
    if value >= len(TIERS) * 400:
        return f"Master+ {value - len(TIERS) * 400} LP"
    tier = TIERS[max(0, value) // 400]
    rest = max(0, value) % 400
    return f"{tier.title()} {DIV_NAMES[rest // 100]} {rest % 100} LP"


def ago(ts: float) -> str:
    s = max(0, time.time() - ts)
    if s < 3600:
        return f"{int(s // 60)}m ago"
    if s < 86400:
        return f"{int(s // 3600)}h ago"
    return f"{int(s // 86400)}d ago"


def riot_id_arg(arg: str) -> tuple[str, str] | None:
    if "#" not in arg:
        return None
    name, tag = arg.strip().rsplit("#", 1)
    return (name.strip(), tag.strip()) if name.strip() and tag.strip() else None


class TwitchCommands:
    def __init__(self, bot):
        self.bot, self.db = bot, bot.db
        self.cooldown: dict[tuple[str, str], float] = {}
        self.live_cache: dict[str, tuple[float, dict | None]] = {}
        self.active_cache: dict[int, tuple[float, dict]] = {}   # streamer -> the account they're on right now
        self.rank_cache: dict[str, tuple[float, dict]] = {}
        self.autofill = Autofill(bot)
        self.autofill_games: dict[int, object] = {}     # gameId -> answer, or the running task
        self.custom_cooldown: dict[tuple[str, str], float] = {}
        self.timer_marks: dict[int, int] = {}              # timer id -> chat line count when it last posted
        self.lobby_seen: dict[tuple[str, int], float] = {}  # (channel, gameId) already announced
        self.lolpros = LolPros(bot.session)
        self.commands = {
            "!lumen": self.help, "!commands": self.help, "!lumenbot": self.help,
            "!rank": self.rank, "!elo": self.rank, "!lastgame": self.lastgame, "!score": self.score, "!today": self.today,
            "!bans": self.bans, "!runes": self.runes, "!average": self.average, "!avg": self.average,
            "!mmr": self.mmr, "!cutoff": self.cutoff, "!vs": self.vs, "!with": self.with_,
            "!opgg": self.opgg, "!op.gg": self.opgg,
            "!addcom": self.addcom, "!editcom": self.editcom, "!delcom": self.delcom,
            "!addtimer": self.addtimer, "!timers": self.timers, "!deltimer": self.deltimer,
            "!playsound": self.playsound, "!sound": self.playsound, "!jumpscare": self.playsound,
            "!as": self.as_, "!pros": self.pros, "!autofills": self.autofills, "!autofill": self.autofills,
            **{k: self.songcmd for k, v in BUILTIN_KEY.items() if v == "sr"},
        }

    # ---------------- plumbing ----------------
    async def handle(self, channel: str, user: str, text: str, tags: dict) -> str | None:
        word, _, arg = text.partition(" ")
        name = word.lower()
        link = self.db.twitch_by_login(channel)
        if not link or not link["enabled"] or self.db.twitch_blocked(link):
            return None
        fn = self.commands.get(name)
        sections = self.db.twitch_sections_off(link)
        key = BUILTIN_KEY.get(name)
        if fn and key in self.db.twitch_disabled(link):
            fn = None                                # the streamer switched this one off
        if fn and (("commands" in sections and key == "addcom") or ("timers" in sections and key == "addtimer")
                   or ("builtins" in sections and key not in SECTION_OWN)):
            fn = None                                # ...or the whole section it belongs to
        if not fn:
            if "commands" in sections:
                return None
            return await self.custom(link, name.lstrip("!"), user, arg.strip())
        if fn in (self.addcom, self.editcom, self.delcom, self.addtimer, self.timers, self.deltimer):
            if not is_mod(tags, channel):
                return None                          # only the streamer and their mods
            return fn(link, arg.strip(), user)
        if fn == self.playsound:
            return await self.playsound(link, arg.strip(), user, tags, channel)
        if fn == self.songcmd:
            return await self.songcmd(name, link, arg.strip(), user, tags, channel)
        key = (channel, name + " " + arg.lower().strip())
        if time.time() - self.cooldown.get(key, 0) < 5:
            return None                              # same command spammed: answer once every 5 s
        self.cooldown[key] = time.time()
        if fn is not self.help and not link["puuid"]:
            return "This channel hasn't picked a League account yet. The streamer can pick one at " + site_host() + "/twitch"
        try:
            if fn is not self.help:
                link, _ = await self.active(link)     # whichever of the streamer's accounts is being played
            return await fn(link, arg.strip())
        except ApiError as ex:
            if ex.status == 429:
                return "Riot's API is busy right now, try again in a minute."
            if ex.status == 404:
                return "Couldn't find that on Riot's servers."
            raise

    @property
    def lol(self):
        return self.bot.lol

    @property
    def assets(self):
        return self.bot.assets

    def champ(self, key: int) -> str:
        return self.assets.champ_by_key.get(int(key), f"Champion {key}")

    def who(self, link) -> str:
        return f"{link['riot_name']}#{link['riot_tag']}"

    async def live(self, link) -> dict | None:
        hit = self.live_cache.get(link["puuid"])
        if hit and time.time() - hit[0] < 45:
            return hit[1]
        game = await self.lol.live_game(link["puuid"], link["platform"])
        self.live_cache[link["puuid"]] = (time.time(), game)
        return game

    def own_accounts(self, link) -> list[dict]:
        """Every LoL account the streamer linked (any server), the one picked on /twitch first."""
        accs = [{"puuid": a["puuid"], "platform": a["region"], "riot_name": a["riot_name"], "riot_tag": a["riot_tag"]}
                for a in self.db.lol_accounts_of(link["discord_id"])]
        if link["puuid"] and not any(a["puuid"] == link["puuid"] for a in accs):
            accs.insert(0, {"puuid": link["puuid"], "platform": link["platform"], "riot_name": link["riot_name"],
                            "riot_tag": link["riot_tag"]})
        accs.sort(key=lambda a: a["puuid"] != link["puuid"])
        return accs

    async def active(self, link, fresh: bool = False) -> tuple[dict, dict | None]:
        """(the link, switched to the account the streamer is using right now, its live game or None).
        In a live game wins; otherwise the account with the most recent tracked game; otherwise the /twitch pick."""
        base = dict(link)
        accs = self.own_accounts(link)
        if len(accs) <= 1:
            return base, None
        hit = self.active_cache.get(link["discord_id"])
        if hit and not fresh and time.time() - hit[0] < 60:
            base.update(hit[1])
            g = self.live_cache.get(hit[1]["puuid"])
            return base, (g[1] if g else None)
        chosen, game = None, None
        for a in accs:
            try:
                g = await self.live(a)
            except ApiError:
                g = None
            if g:
                chosen, game = a, g
                break
        if not chosen:
            last = {r[0]: r[1] for r in self.db.conn.execute(
                f"SELECT puuid, MAX(played_at) FROM matches WHERE game='lol' AND puuid IN ({','.join('?' * len(accs))}) "
                f"GROUP BY puuid", [a["puuid"] for a in accs])}
            chosen = max(accs, key=lambda a: (last.get(a["puuid"], 0), a["puuid"] == link["puuid"]))
        self.active_cache[link["discord_id"]] = (time.time(), chosen)
        base.update(chosen)
        return base, game

    async def entries(self, puuid: str, platform: str) -> dict:
        hit = self.rank_cache.get(puuid)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        data = await self.lol.league_entries(puuid, platform)
        self.rank_cache[puuid] = (time.time(), data)
        return data

    async def target(self, link, arg: str):
        """Either the streamer, or the Riot ID given after the command."""
        rid = riot_id_arg(arg)
        if not rid:
            return link["puuid"], self.who(link)
        acc = await self.lol.account(rid[0], rid[1], link["platform"])
        return acc["puuid"], f"{acc['gameName']}#{acc['tagLine']}"

    def not_in_game(self, link) -> str:
        return f"{self.who(link)} isn't in a game right now."

    # ---------------- commands ----------------
    async def help(self, link, arg):
        off = self.db.twitch_disabled(link)
        sections = self.db.twitch_sections_off(link)
        names = [f"!{k}" for k, _ in BUILTINS if k not in off and k != "lumen" and k not in MOD_ONLY
                 and (k in SECTION_OWN or "builtins" not in sections)]
        if "commands" not in sections:
            names += [f"!{c['name']}" for c in self.db.twitch_customs(link["discord_id"]) if c["enabled"]]
        return f"LumenBot commands: {' '.join(names)} · {site_host()}"

    # ---------------- editing custom commands from chat (streamer and mods) ----------------
    @staticmethod
    def split_cmd(arg: str) -> tuple[str, str]:
        name, _, resp = arg.partition(" ")
        return name.strip().lstrip("!").lower(), " ".join(resp.split())

    def addcom(self, link, arg: str, user: str) -> str:
        name, resp = self.split_cmd(arg)
        if not name or not resp:
            return f"@{user} Usage: !addcom !name what the bot says. Variables: {{user}} {{touser}} {{pick:a|b}} {{rand:1-100}}"
        if self.db.twitch_custom_get(link["discord_id"], name):
            return f"@{user} !{name} already exists. Use !editcom !{name} … to change it."
        err = check_custom(self.db, link["discord_id"], name, resp)
        if err:
            return f"@{user} {err}"
        self.db.twitch_custom_save(link["discord_id"], None, name, resp, 10, True)
        log.info("#%s: %s added !%s from chat", link["twitch_login"], user, name)
        return f"@{user} ✅ !{name} added. Try it!"

    def editcom(self, link, arg: str, user: str) -> str:
        name, resp = self.split_cmd(arg)
        if not name or not resp:
            return f"@{user} Usage: !editcom !name the new reply"
        row = self.db.twitch_custom_get(link["discord_id"], name)
        if not row:
            return f"@{user} There's no !{name} command. Use !addcom to make it."
        err = check_custom(self.db, link["discord_id"], name, resp, cid=row["id"])
        if err:
            return f"@{user} {err}"
        self.db.twitch_custom_save(link["discord_id"], row["id"], name, resp, row["cooldown"], bool(row["enabled"]))
        log.info("#%s: %s edited !%s from chat", link["twitch_login"], user, name)
        return f"@{user} ✏️ !{name} updated."

    def delcom(self, link, arg: str, user: str) -> str:
        name, _ = self.split_cmd(arg)
        row = self.db.twitch_custom_get(link["discord_id"], name) if name else None
        if not row:
            return f"@{user} There's no !{name or '…'} command to delete."
        self.db.twitch_custom_delete(link["discord_id"], row["id"])
        log.info("#%s: %s deleted !%s from chat", link["twitch_login"], user, name)
        return f"@{user} 🗑️ !{name} deleted."

    # ---------------- !playsound: a jumpscare on stream, through the streamer's OBS overlay ----------------
    def _quiet(self, channel: str, what: str) -> bool:
        """True if this kind of refusal was already said in the last 15 s (so chat isn't flooded)."""
        key = (channel, "!playsound:" + what)
        if time.time() - self.cooldown.get(key, 0) < 15:
            return True
        self.cooldown[key] = time.time()
        return False

    async def playsound(self, link, arg: str, user: str, tags: dict | None = None, channel: str = "") -> str | None:
        cfg = self.db.sound_get(link["discord_id"])
        if cfg and not cfg["enabled"]:
            return None                              # the streamer switched sounds off
        mod = is_mod(tags or {}, channel)
        if cfg and cfg["who"] == "mods" and not mod:
            return None
        if cfg and cfg["who"] == "subs" and not (mod or is_sub(tags or {})):
            return None if self._quiet(channel, "who") else f"@{user} Only subs, VIPs and mods can play sounds here."
        overlay = getattr(self.bot, "overlay", None)
        if not cfg or not overlay or not overlay.connected(link["discord_id"]):
            return None if self._quiet(channel, "setup") else \
                "Sounds only play while the streamer has the LumenBot overlay open in OBS (it's set up on the LumenBot dashboard)."
        wait = cfg["last_played"] + cfg["cooldown"] - time.time()
        if wait > 0:
            m, s = divmod(int(wait) + 1, 60)
            return None if self._quiet(channel, "cd") else f"@{user} Sounds are on cooldown for {f'{m}m ' if m else ''}{s}s."
        num = arg.strip().lstrip("#")
        number = int(num) if num.isdigit() else None
        ok, msg = overlay.play(link["discord_id"], number, user)
        if not ok:
            return None if self._quiet(channel, "fail:" + msg) else f"@{user} {msg}"
        self.db.sound_played(link["discord_id"], time.time())
        log.info("#%s: %s played %s", link["twitch_login"], user, msg)
        return f"🔊 {user} set off a jumpscare ({msg})!"

    # ---------------- song requests ----------------
    async def songcmd(self, name: str, link, arg: str, user: str, tags: dict | None = None, channel: str = "") -> str | None:
        songs = getattr(self.bot, "songs", None)
        tags = tags or {}
        if not songs or not songs.settings(link["discord_id"])["enabled"]:
            return None
        uid, uid_tw = link["discord_id"], tags.get("user-id") or user.lower()
        mod = is_mod(tags, channel)
        if name in ("!sr", "!songrequest"):
            return await songs.request(link, user, uid_tw, arg, mod, is_sub(tags))
        key = (channel, name)
        if name not in ("!voteskip",) and time.time() - self.cooldown.get(key, 0) < 3:
            return None
        self.cooldown[key] = time.time()
        if name in ("!song", "!currentsong", "!np"):
            return songs.song_text(uid, user)
        if name in ("!queue", "!songs"):
            return songs.queue_text(uid, user)
        if name in ("!wrongsong", "!removesong"):
            return songs.wrongsong(uid, user, uid_tw)
        if name == "!voteskip":
            return await songs.voteskip(uid, user, uid_tw)
        if name in ("!skip", "!skipsong") and mod:
            cur = songs.now_playing(uid)
            if not cur:
                return None
            await songs.skip(uid)
            return f"⏭️ Skipped {cur['title'][:60]}."
        return None

    # ---------------- timed messages from chat (streamer and mods) ----------------
    def addtimer(self, link, arg: str, user: str) -> str:
        mins, _, msg = arg.partition(" ")
        msg = " ".join(msg.split())
        lo, hi = TW_LIMITS["every_min"], TW_LIMITS["every_max"]
        if not mins.isdigit() or not msg:
            return f"@{user} Usage: !addtimer <minutes> message, e.g. !addtimer 15 Follow so you never miss a game 💜"
        if not lo <= int(mins) <= hi:
            return f"@{user} Pick a time between {lo} and {hi} minutes."
        err = check_timer(self.db, link["discord_id"], msg)
        if err:
            return f"@{user} {err}"
        self.db.twitch_timer_save(link["discord_id"], None, msg, int(mins), 5, True)
        n = len(self.db.twitch_timers(link["discord_id"]))
        log.info("#%s: %s added a timer from chat", link["twitch_login"], user)
        return f"@{user} ⏱️ Timer #{n} added: every {mins} min while chat is active. See them with !timers"

    def timers(self, link, arg: str, user: str) -> str:
        rows = self.db.twitch_timers(link["discord_id"])
        if not rows:
            return f"@{user} No timed messages yet. Add one with !addtimer <minutes> message"
        parts = []
        for i, t in enumerate(rows, 1):
            text = t["message"] if len(t["message"]) <= 40 else t["message"][:39] + "…"
            parts.append(f"#{i} {t['every_min']}m{'' if t['enabled'] else ' (off)'}: {text}")
        out = f"@{user} Timers: " + " · ".join(parts)
        if len(out) > 450:
            out = out[:440].rsplit(" · ", 1)[0] + " · more on the dashboard"
        return out + " · remove one with !deltimer <number>"

    def deltimer(self, link, arg: str, user: str) -> str:
        rows = self.db.twitch_timers(link["discord_id"])
        num = arg.strip().lstrip("#")
        if not num.isdigit() or not 1 <= int(num) <= len(rows):
            return f"@{user} Usage: !deltimer <number>. See the numbers with !timers" if rows else f"@{user} There are no timed messages to delete."
        t = rows[int(num) - 1]
        self.db.twitch_timer_delete(link["discord_id"], t["id"])
        self.timer_marks.pop(t["id"], None)
        log.info("#%s: %s deleted a timer from chat", link["twitch_login"], user)
        return f"@{user} 🗑️ Timer #{num} deleted."

    # ---------------- custom commands and timers ----------------
    async def custom(self, link, name: str, user: str, arg: str) -> str | None:
        row = self.db.twitch_custom_get(link["discord_id"], name)
        if not row or not row["enabled"]:
            return None
        key = (link["twitch_login"], name)
        if time.time() - self.custom_cooldown.get(key, 0) < max(row["cooldown"], 3):
            return None
        self.custom_cooldown[key] = time.time()
        count = self.db.twitch_custom_used(row["id"])
        return await self.fill(row["response"], link, user=user, arg=arg, count=count)

    async def fill(self, text: str, link, user: str | None = None, arg: str = "", count: int = 0) -> str:
        """Swap {variables} in a custom message for real values."""
        out = roll(text)                                 # random parts first, so an option can hold {user} etc.
        if link["puuid"] and any(v in out for v in ("{rank}", "{riotid}", "{opgg}")):
            link, _ = await self.active(link)
        if "{rank}" in out:
            rank = "unranked"
            if link["puuid"]:
                try:
                    e = (await self.entries(link["puuid"], link["platform"])).get("RANKED_SOLO_5x5")
                    rank = rank_display(e) if e else "unranked"
                except ApiError:
                    rank = "(rank unavailable)"
            out = out.replace("{rank}", rank)
        target = (arg.split()[0].lstrip("@") if arg else None) or user or link["twitch_login"]
        values = {"{user}": user or link["twitch_login"], "{touser}": target, "{channel}": link["twitch_login"],
                  "{count}": str(count), "{riotid}": self.who(link) if link["puuid"] else "",
                  "{opgg}": opgg_url(link["riot_name"], link["riot_tag"], link["platform"]) if link["puuid"] else ""}
        for k, v in values.items():
            out = out.replace(k, v)
        return out

    async def run_timers(self):
        """Post timed messages that are due. Called every 30 seconds."""
        chat = self.bot.twitch
        if not chat or chat.status != "connected":
            return
        now, posted = time.time(), set()
        for t in self.db.twitch_active_timers():
            login = t["twitch_login"]
            if login in posted or login not in chat.joined:
                continue                             # one timer per channel per round, no bursts
            if "timers" in self.db.twitch_sections_off(self.db.twitch_by_login(login)):
                continue                             # the streamer switched timed messages off
            if now - t["last_sent"] < t["every_min"] * 60:
                continue
            lines = chat.lines.get(login, 0)
            if lines - self.timer_marks.get(t["id"], 0) < t["min_lines"]:
                continue                             # chat has been quiet: don't talk to an empty room
            await chat.say(login, await self.fill(t["message"], t))
            self.db.twitch_timer_sent(t["id"])
            self.timer_marks[t["id"]] = lines
            posted.add(login)

    # ---------------- lobby info when a game starts ----------------
    async def lobby_loop(self):
        while True:
            await asyncio.sleep(60)
            try:
                await self.check_lobbies()
            except Exception:
                log.exception("Lobby check failed")

    async def check_lobbies(self):
        chat = self.bot.twitch
        if not chat or chat.status != "connected":
            return
        links = [l for l in self.db.twitch_lobby_links() if l["twitch_login"] in chat.joined]
        if not links:
            return
        live = await self.bot.twitch_auth.live_logins(l["twitch_login"] for l in links)
        for link in links:
            if link["twitch_login"] not in live:
                continue                              # only while the streamer is actually streaming
            if len(self.own_accounts(link)) > 1:
                link, g = await self.active(link, fresh=True)   # whichever account they loaded into a game on
            else:
                g = await self.lol.live_game(link["puuid"], link["platform"])
                self.live_cache[link["puuid"]] = (time.time(), g)
            if not g:
                continue
            key = (link["twitch_login"], g["gameId"])
            if key in self.lobby_seen:
                continue
            self.lobby_seen[key] = time.time()
            if len(self.lobby_seen) > 500:
                self.lobby_seen = dict(sorted(self.lobby_seen.items(), key=lambda kv: kv[1])[-200:])
            if g.get("mapId") != 11 or g.get("gameMode") != "CLASSIC" or "CUSTOM" in str(g.get("gameType", "")).upper():
                continue                              # no lanes: ARAM, Arena, customs
            if g.get("gameLength", 0) > 10 * 60:
                continue                              # found late (e.g. after a restart): don't announce old games
            asyncio.create_task(self.announce_lobby(link, g))

    def pros_file(self) -> dict:
        try:
            pros = json.loads(PROS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pros = []
        return {p["riot_id"].lower(): p for p in pros if p.get("riot_id")}

    async def notables(self, g, link) -> tuple[list[str], list[str]]:
        """(pros, streamers) among the other players, live or not. Sources: pros.json, lolpros.gg,
        LumenBot-connected streamers and 'ttv Name' Riot IDs. Each player is listed once."""
        known = self.pros_file()
        others = [p for p in g["participants"] if p.get("puuid") != link["puuid"]]
        found = await asyncio.gather(*(self.lolpros.lookup(p.get("riotId") or "", link["platform"]) for p in others),
                                     return_exceptions=True)
        info = []
        for p, lp in zip(others, found):
            lp = lp if isinstance(lp, dict) else None
            mine = known.get((p.get("riotId") or "").lower())
            linked = self.db.conn.execute("SELECT twitch_login FROM twitch_links WHERE puuid=?", (p.get("puuid"),)).fetchone()
            guesses = twitch_name_guesses(p.get("riotId") or "")
            twitch = (linked[0] if linked else None) or (lp or {}).get("twitch") or (guesses[0] if guesses else None)
            pro = None
            if mine:
                pro = (mine["name"], mine.get("team"))
            elif lp and (lp.get("team") or not twitch):
                pro = (lp["name"], lp.get("team"))          # lolpros players with a team, or without a stream
            info.append((p, pro, twitch))
        logins = {t for _, _, t in info if t}
        live = set()
        if logins:
            try:
                live = await self.bot.twitch_auth.live_logins(logins)
            except Exception:
                log.warning("Twitch live check failed; listing streamers without the live mark", exc_info=True)
        pros, streamers = [], []
        for p, pro, twitch in sorted(info, key=lambda x: x[2] not in live):      # live ones first
            where = f"{self.champ(p['championId'])} {SIDE[p['teamId']]}"
            mark = " 🟣LIVE" if twitch in live else ""
            if pro:
                team = f" [{pro[1]}]" if pro[1] else ""
                stream = f" twitch.tv/{twitch}{mark}" if twitch else ""
                pros.append(f"{pro[0]}{team} ({where}){stream}")
            elif twitch:
                streamers.append(f"twitch.tv/{twitch}{mark} ({where})")
        return pros, streamers

    async def announce_lobby(self, link, g):
        login = link["twitch_login"]
        me = next((p for p in g["participants"] if p.get("puuid") == link["puuid"]), None)
        champ = self.champ(me["championId"]) if me else "?"
        queue = QUEUES.get(g.get("gameQueueConfigId"), "Game")
        teams, (pros, streamers) = await asyncio.gather(self.lobby_ranks(g, link["platform"]), self.notables(g, link))
        allv = teams.get(100, []) + teams.get(200, [])
        avg = lambda xs: abs_to_rank(sum(xs) / len(xs)) if xs else "unranked"
        parts = [f"🎮 {queue} started · {champ}"]
        if allv:
            parts.append(f"Lobby avg {avg(allv)} (🔵 {avg(teams.get(100, []))} · 🔴 {avg(teams.get(200, []))})")
        await self.bot.twitch.say(login, " · ".join(parts))
        who = []                                     # own message, so long name lists don't get cut off
        if pros:
            who.append("🏆 Pros: " + ", ".join(pros))
        if streamers:
            who.append("📺 Streamers: " + ", ".join(streamers))
        if who:
            await self.bot.twitch.say(login, " · ".join(who))
        # autofills take longer (each player's history): post them as a second line, and reuse for !autofills
        try:
            res = await self.autofill.analyse(g, link["platform"])
        except Exception as ex:
            log.info("Lobby autofill check failed: %s", ex)
            return
        if not res["checked"]:
            return
        if res["autofilled"]:
            names = [f"{a['name']} ({self.champ(a['champ'])} {ROLE_NAMES[a['lane']]}, mains {ROLE_NAMES[a['main']]}, "
                     f"{SIDE[a['team']]})" for a in res["autofilled"]]
            line = "🔀 Likely autofilled: " + "; ".join(names)
        else:
            line = f"🔀 No autofills spotted ({res['checked']}/10 players checked)"
        self.autofill_games[g["gameId"]] = line
        await self.bot.twitch.say(login, line)

    async def timer_loop(self):
        while True:
            await asyncio.sleep(30)
            try:
                await self.run_timers()
            except Exception:
                log.exception("Twitch timers failed")

    async def autofills(self, link, arg):
        g = await self.live(link)
        if not g:
            return self.not_in_game(link)
        if g.get("mapId") != 11 or g.get("gameMode") != "CLASSIC":
            return "There are no lanes in this game mode, so no autofills to spot."
        gid = g["gameId"]
        hit = self.autofill_games.get(gid)
        if isinstance(hit, str):
            return hit
        if hit is None:
            if len(self.autofill_games) > 200:
                self.autofill_games.clear()
            hit = self.autofill_games[gid] = asyncio.create_task(self._autofill_job(gid, g, link))
        elif hit.done() is False and getattr(hit, "announce", False):
            return "Still checking everyone's main role, hang on…"
        try:
            return await asyncio.wait_for(asyncio.shield(hit), 8)
        except asyncio.TimeoutError:
            hit.announce = link["twitch_login"]          # post the answer in chat when it's ready
            return "Checking everyone's recent ranked games for their main role, answer in about a minute…"

    async def _autofill_job(self, gid, g, link) -> str:
        try:
            answer = await self.autofill.check(g, link["platform"], self.champ)
        except ApiError as ex:
            self.autofill_games.pop(gid, None)
            answer = ("Riot's API is busy right now, try !autofills again in a minute." if ex.status == 429
                      else "Couldn't check autofills right now.")
        except Exception:
            log.exception("autofill check failed")
            self.autofill_games.pop(gid, None)
            answer = "Couldn't check autofills right now."
        else:
            self.autofill_games[gid] = answer
        task = asyncio.current_task()
        await asyncio.sleep(0)
        channel = getattr(task, "announce", None)
        if channel and self.bot.twitch:
            await self.bot.twitch.say(channel, answer)
        return answer

    async def opgg(self, link, arg):
        rid = riot_id_arg(arg)
        if arg and not rid:
            return "Use it like !opgg or !opgg Name#TAG"
        name, tag = rid or (link["riot_name"], link["riot_tag"])
        return f"{name}#{tag} on op.gg: {opgg_url(name, tag, link['platform'])}"

    async def rank(self, link, arg):
        puuid, name = await self.target(link, arg)
        e = await self.entries(puuid, link["platform"])
        parts = []
        for qt, label in (("RANKED_SOLO_5x5", "Solo/Duo"), ("RANKED_FLEX_SR", "Flex")):
            x = e.get(qt)
            if x:
                games = x["wins"] + x["losses"]
                parts.append(f"{label}: {rank_display(x)} ({round(100 * x['wins'] / games) if games else 0}% WR, {games} games)")
                if qt == "RANKED_SOLO_5x5":
                    nxt = self.next_division(x, puuid)
                    if nxt:
                        parts[-1] += f" · {nxt}"
        return f"{name} · " + (" · ".join(parts) if parts else "Unranked this season")

    def next_division(self, entry: dict, puuid: str) -> str | None:
        """'≈4 wins to Emerald I (+22 LP/win)', using this account's own recent Solo/Duo LP gains when we have them."""
        tier, div, lp = entry["tier"], entry.get("rank"), entry["leaguePoints"]
        if tier in APEX or tier not in TIERS or div not in DIVISIONS:
            return None
        order = ["IV", "III", "II", "I"]
        if div != "I":
            target = f"{tier.title()} {order[order.index(div) + 1]}"
        elif tier == TIERS[-1]:
            target = "Master"
        else:
            target = f"{TIERS[TIERS.index(tier) + 1].title()} IV"
        gains = [r[0] for r in self.db.conn.execute(
            "SELECT delta FROM matches WHERE game='lol' AND puuid=? AND queue='Ranked Solo/Duo' AND win=1 "
            "AND delta > 0 AND delta < 60 ORDER BY played_at DESC LIMIT 10", (puuid,))]
        per = round(sum(gains) / len(gains)) if len(gains) >= 2 else None
        wins = max(1, -(-(100 - lp) // (per or 25)))
        rate = f"+{per} LP/win" if per else "at ~25 LP/win"
        return f"≈{wins} win{'s' if wins != 1 else ''} to {target} ({rate})"

    async def lastgame(self, link, arg):
        puuid, name = await self.target(link, arg)
        ids = await self.lol.match_ids(puuid, link["platform"], count=1)
        if not ids:
            return f"{name} has no recent games."
        m = await self.lol.match_raw(ids[0], link["platform"])
        info = m["info"]
        me = next(p for p in info["participants"] if p["puuid"] == puuid)
        dur = info.get("gameDuration", 0)
        end = (info.get("gameEndTimestamp") or info["gameCreation"]) / 1000
        result = "Remake" if me.get("gameEndedInEarlySurrender") else ("Win ✅" if me["win"] else "Loss ❌")
        cs = me.get("totalMinionsKilled", 0) + me.get("neutralMinionsKilled", 0)
        lp = ""
        row = self.db.conn.execute("SELECT delta FROM matches WHERE game='lol' AND puuid=? AND match_id=?",
                                   (puuid, ids[0])).fetchone()
        if row and row["delta"] is not None:
            lp = f" · {'+' if row['delta'] >= 0 else ''}{row['delta']} LP"
        queue = QUEUES.get(info.get("queueId"), "Custom/other")
        return (f"{name}'s last game ({ago(end)}): {result} · {me['championName']} "
                f"{me['kills']}/{me['deaths']}/{me['assists']} · {cs} CS · {dur // 60}:{dur % 60:02d} · {queue}{lp}")

    async def score(self, link, arg):
        since = int(time.time()) - 12 * 3600
        rows = self.db.conn.execute(
            "SELECT win, delta, ranked FROM matches WHERE game='lol' AND puuid=? AND played_at>=? AND queue!='Remake'",
            (link["puuid"], since)).fetchall()
        e = await self.entries(link["puuid"], link["platform"])
        now = f" · now {rank_display(e['RANKED_SOLO_5x5'])}" if e.get("RANKED_SOLO_5x5") else ""
        if not rows:
            return f"No games in the last 12 hours{now}."
        w = sum(1 for r in rows if r["win"] == 1)
        l = sum(1 for r in rows if r["win"] == 0)
        net = sum(r["delta"] for r in rows if r["ranked"] and r["delta"] is not None)
        lp = f" · {'+' if net >= 0 else ''}{net} LP" if any(r["ranked"] for r in rows) else ""
        return f"Last 12h: {w}W {l}L ({round(100 * w / max(1, w + l))}%){lp}{now}"

    def day_start(self, platform: str) -> datetime:
        tz = ZoneInfo(DAY_ZONE.get(platform, "UTC"))
        now = datetime.now(tz)
        start = now.replace(hour=DAY_RESET_HOUR, minute=0, second=0, microsecond=0)
        return start - timedelta(days=1) if now < start else start   # before 6am still counts as last night

    async def games_since(self, puuid: str, platform: str, since: int) -> list[tuple]:
        """(end time, match id, won, queue) for finished 5v5 Summoner's Rift games since `since`, oldest first."""
        ids = await self.lol.match_ids(puuid, platform, count=40, start_time=since)
        sem = asyncio.Semaphore(3)

        async def one(mid):
            async with sem:
                m = await self.lol.match_raw(mid, platform)
            info = m["info"]
            me = next((p for p in info["participants"] if p["puuid"] == puuid), None)
            if not me or info.get("queueId") not in TODAY_QUEUES or me.get("gameEndedInEarlySurrender"):
                return None
            return info.get("gameEndTimestamp") or info["gameCreation"], mid, bool(me["win"]), info["queueId"]
        return sorted(g for g in await asyncio.gather(*(one(i) for i in ids)) if g)

    def known_lp(self, puuid: str, games: list[tuple]) -> int | None:
        """Net Solo/Duo LP for these games, or None unless every ranked game's LP change is known."""
        ranked = [g[1] for g in games if g[3] == 420]
        if not ranked:
            return None
        rows = self.db.conn.execute(
            f"SELECT delta FROM matches WHERE game='lol' AND puuid=? AND match_id IN ({','.join('?' * len(ranked))}) "
            f"AND delta IS NOT NULL", (puuid, *ranked)).fetchall()
        return sum(r["delta"] for r in rows) if len(rows) == len(ranked) else None

    @staticmethod
    def lp_text(net: int | None) -> str:
        return "" if net is None else f" · {'+' if net >= 0 else ''}{net} LP"

    async def today(self, link, arg):
        """Today's games (5v5 Summoner's Rift, remakes left out), oldest first: 🟦 win, 🟥 loss.
        For the streamer, every linked account that played today gets its own part, plus a combined total."""
        since = int(self.day_start(link["platform"]).timestamp())
        server = SERVER_NAMES.get(link["platform"], link["platform"].upper())
        if arg.strip():
            puuid, name = await self.target(link, arg)
            accounts = [({"puuid": puuid, "platform": link["platform"]}, name)]
        else:
            accounts = [(a, f"{a['riot_name']}#{a['riot_tag']}") for a in self.own_accounts(link)] or \
                       [({"puuid": link["puuid"], "platform": link["platform"]}, self.who(link))]
        results = await asyncio.gather(*(self.games_since(a["puuid"], a["platform"], since) for a, _ in accounts))
        played = [(a, name, games) for (a, name), games in zip(accounts, results) if games]
        if not played:
            who = accounts[0][1] if len(accounts) == 1 else self.who(link)
            return f"{who} hasn't finished a game today yet (the day resets at {DAY_RESET_HOUR}:00 {server} time)."
        if len(played) == 1:
            a, name, games = played[0]
            w = sum(1 for g in games if g[2])
            squares = "".join("🟦" if g[2] else "🟥" for g in games[-25:])
            more = f"(+{len(games) - 25} earlier) " if len(games) > 25 else ""
            return (f"{name} today: {more}{squares} · {w}W/{len(games) - w}L · {round(100 * w / len(games))}% WR"
                    f"{self.lp_text(self.known_lp(a['puuid'], games))}")
        parts, tw, tl, lps = [], 0, 0, []
        for a, name, games in played:                  # several accounts: one short part each, then the total
            w = sum(1 for g in games if g[2])
            tw, tl = tw + w, tl + len(games) - w
            lp = self.known_lp(a["puuid"], games)
            lps.append(lp)
            squares = "".join("🟦" if g[2] else "🟥" for g in games[-10:])
            more = f"+{len(games) - 10} " if len(games) > 10 else ""
            parts.append(f"{name}: {more}{squares} {w}W/{len(games) - w}L{self.lp_text(lp)}")
        ranked_lps = [x for x in lps if x is not None]
        total_lp = self.lp_text(sum(ranked_lps)) if ranked_lps else ""
        return (f"Today on {len(played)} accounts · " + " · ".join(parts) +
                f" · Total {tw}W/{tl}L · {round(100 * tw / (tw + tl))}% WR{total_lp}")

    async def bans(self, link, arg):
        g = await self.live(link)
        if not g:
            return self.not_in_game(link)
        bans = g.get("bannedChampions") or []
        if not bans:
            return "No bans in this game."
        by_team = {100: [], 200: []}
        for b in sorted(bans, key=lambda b: b.get("pickTurn", 0)):
            if b["championId"] not in (-1, 0):                 # -1 = that player skipped their ban
                by_team.setdefault(b["teamId"], []).append(self.champ(b["championId"]))
        return f"Blue bans: {', '.join(by_team[100]) or 'none'} · Red bans: {', '.join(by_team[200]) or 'none'}"

    async def runes(self, link, arg):
        g = await self.live(link)
        if not g:
            return self.not_in_game(link)
        me = next((p for p in g["participants"] if p.get("puuid") == link["puuid"]), None)
        perks = (me or {}).get("perks") or {}
        ids = perks.get("perkIds") or []
        if not ids:
            return "Couldn't read the runes for this game."
        n = self.assets.rune_names.get
        primary = n(perks.get("perkStyle"), "?")
        secondary = n(perks.get("perkSubStyle"), "?")
        champ = self.champ(me["championId"])
        if len(ids) >= 9:                                 # full page (older games / custom lobbies)
            return (f"{champ} runes · {primary}: {', '.join(n(i, '?') for i in ids[:4])} · "
                    f"{secondary}: {', '.join(n(i, '?') for i in ids[4:6])} · {', '.join(n(i, '?') for i in ids[6:9])}")
        # Riot's live-game API only shows the keystone now, plus the two rune trees.
        return f"{champ} runes · Keystone: {n(ids[0], '?')} · {primary} + {secondary}"

    async def lobby_ranks(self, g, platform) -> dict:
        players = [p for p in g["participants"] if p.get("puuid") and not p.get("bot")]
        sem = asyncio.Semaphore(4)

        async def one(p):
            async with sem:
                try:
                    return p, (await self.entries(p["puuid"], platform)).get("RANKED_SOLO_5x5")
                except ApiError:
                    return p, None
        out = {100: [], 200: []}
        for p, e in await asyncio.gather(*(one(p) for p in players)):
            if e:
                out.setdefault(p["teamId"], []).append(rank_abs(e))
        return out

    async def average(self, link, arg):
        g = await self.live(link)
        if not g:
            return self.not_in_game(link)
        teams = await self.lobby_ranks(g, link["platform"])
        allv = teams.get(100, []) + teams.get(200, [])
        if not allv:
            return "Nobody in this lobby is ranked in Solo/Duo."
        avg = lambda xs: abs_to_rank(sum(xs) / len(xs)) if xs else "unranked"
        return (f"Lobby average: {avg(allv)} · Blue: {avg(teams.get(100, []))} · Red: {avg(teams.get(200, []))} "
                f"({len(allv)}/{len(g['participants'])} ranked in Solo/Duo)")

    async def mmr(self, link, arg):
        g = await self.live(link)
        if g:
            teams = await self.lobby_ranks(g, link["platform"])
            allv = teams.get(100, []) + teams.get(200, [])
            if allv:
                est = abs_to_rank(sum(allv) / len(allv))
                if not est.startswith("Master+"):
                    est = est.rsplit(" ", 2)[0]               # "Emerald II", LP would be false precision
                return f"Riot keeps MMR hidden. Best estimate from this lobby's ranks: around {est}."
        e = (await self.entries(link["puuid"], link["platform"])).get("RANKED_SOLO_5x5")
        if not e:
            return "Riot keeps MMR hidden, and this account isn't ranked in Solo/Duo yet."
        return f"Riot keeps MMR hidden. Outside a game the best estimate is the current rank: {rank_display(e)}."

    async def cutoff(self, link, arg):
        plat = link["platform"]
        chall = await self.lol.apex_league(plat, "CHALLENGER")
        gm = await self.lol.apex_league(plat, "GRANDMASTER")
        low = lambda xs: min((x["leaguePoints"] for x in xs), default=None)
        c, g = low(chall), low(gm)
        return (f"{SERVER_NAMES.get(plat, plat.upper())} cutoffs right now: Challenger {c if c is not None else '?'} LP · "
                f"Grandmaster {g if g is not None else '?'} LP (lowest player on each ladder, Riot re-sorts them daily)")

    async def _together(self, link, arg, same_team: bool):
        rid = riot_id_arg(arg)
        if not rid:
            return f"Use it like {'!with' if same_team else '!vs'} Name#TAG"
        ids = await self.lol.match_ids(link["puuid"], link["platform"], count=20)
        want = (rid[0].lower(), rid[1].lower())
        sem = asyncio.Semaphore(3)

        async def one(mid):
            async with sem:
                return await self.lol.match_raw(mid, link["platform"])
        w = l = 0
        name = f"{rid[0]}#{rid[1]}"
        for m in await asyncio.gather(*(one(i) for i in ids)):
            ps = m["info"]["participants"]
            me = next((p for p in ps if p["puuid"] == link["puuid"]), None)
            other = next((p for p in ps if (p.get("riotIdGameName", "").lower(), p.get("riotIdTagline", "").lower()) == want), None)
            if not me or not other or other["puuid"] == me["puuid"]:
                continue
            if (other["teamId"] == me["teamId"]) != same_team:
                continue
            name = f"{other['riotIdGameName']}#{other['riotIdTagline']}"
            if me.get("gameEndedInEarlySurrender"):
                continue
            w, l = (w + 1, l) if me["win"] else (w, l + 1)
        word = "with" if same_team else "against"
        if not w + l:
            return f"No games {word} {name} in {self.who(link)}'s last {len(ids)} games."
        return f"{self.who(link)} {word} {name}: {w}W {l}L ({round(100 * w / (w + l))}%) in the last {len(ids)} games"

    async def vs(self, link, arg):
        return await self._together(link, arg, same_team=False)

    async def with_(self, link, arg):
        return await self._together(link, arg, same_team=True)

    async def as_(self, link, arg):
        champ = None
        if arg:
            key = re.sub(r"[^a-z]", "", arg.lower())
            for k, (cid, name) in self.assets.champs.items():
                if re.sub(r"[^a-z]", "", k) == key or re.sub(r"[^a-z]", "", cid.lower()) == key:
                    champ = (cid, name)
                    break
            if not champ:
                return f"Don't know a champion called {arg[:30]}."
        else:
            g = await self.live(link)
            me = g and next((p for p in g["participants"] if p.get("puuid") == link["puuid"]), None)
            if not me:
                return "Use it like !as Jinx"
            name = self.champ(me["championId"])
            champ = self.assets.champs.get(name.lower())
        rows = self.db.conn.execute(
            "SELECT win, kills, deaths, assists FROM matches WHERE game='lol' AND puuid=? AND queue!='Remake' "
            "AND (champion=? OR champion=?)", (link["puuid"], champ[0], champ[1])).fetchall()
        where = "tracked games"
        if not rows:                                      # nothing stored yet: look at recent matches instead
            rows = [p for p in await self.recent_me(link, 20)
                    if p["championName"] in champ and not p.get("gameEndedInEarlySurrender")]
            rows = [{"win": 1 if p["win"] else 0, "kills": p["kills"], "deaths": p["deaths"],
                     "assists": p["assists"]} for p in rows]
            where = "of the last 20 games"
            if not rows:
                return f"{self.who(link)} hasn't played {champ[1]} in the last 20 games."
        w = sum(1 for r in rows if r["win"] == 1)
        k, d, a = (sum(r[x] for r in rows) for x in ("kills", "deaths", "assists"))
        kda = f"{(k + a) / d:.2f}" if d else "Perfect"
        return (f"{self.who(link)} on {champ[1]}: {w}W {len(rows) - w}L ({round(100 * w / len(rows))}%) · "
                f"{kda} KDA over {len(rows)} {where}")

    async def recent_me(self, link, count: int) -> list[dict]:
        """The streamer's own participant entry in each of their last few matches."""
        ids = await self.lol.match_ids(link["puuid"], link["platform"], count=count)
        sem = asyncio.Semaphore(3)

        async def one(mid):
            async with sem:
                m = await self.lol.match_raw(mid, link["platform"])
            return next((p for p in m["info"]["participants"] if p["puuid"] == link["puuid"]), None)
        return [p for p in await asyncio.gather(*(one(i) for i in ids)) if p]

    async def pros(self, link, arg):
        g = await self.live(link)
        if not g:
            return self.not_in_game(link)
        pros, streamers = await self.notables(g, link)
        parts = (["🏆 Pros: " + ", ".join(pros)] if pros else []) + (["📺 Streamers: " + ", ".join(streamers)] if streamers else [])
        return " · ".join(parts) if parts else "No known pros or streamers in this game."

"""LumenBot: tracks League of Legends + Valorant matches, K/D/A and LP/RR for linked accounts."""
import asyncio
import random
import logging
import os
import time

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

from assets import Assets
from db import DB
from embeds import (BRAND, GAME_NAMES, WIN, kda, leaderboard_embed, match_post_embed, recent_embed, row,
                    stats_embed)
from scoreboard import render_lol, render_val
from skingame import SkinGame
import shop
from twitch_chat import TwitchAuth, TwitchChat
from twitch_cmds import TwitchCommands
from sounds import ObsWatch, Overlay
from rewards import Rewards
from songs import Songs
from spotify import Spotify
from twitch_results import result_line, should_post
import smalltalk
from modes import MODES, label as mode_label, mode_key
from http_util import ApiError
from lol import LolClient, PLATFORM_TO_REGION
from tracker import sync_lol, sync_val
from web import start_web
from valorant import REGIONS as VAL_REGIONS, ValClient

load_dotenv()
DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
RIOT_API_KEY = os.getenv("RIOT_API_KEY", "")
HENRIK_API_KEY = os.getenv("HENRIK_API_KEY", "")
POLL_MINUTES = float(os.getenv("POLL_MINUTES", "5"))
DB_PATH = os.getenv("DB_PATH", "rankbot.db")
DEV_GUILD_ID = os.getenv("DEV_GUILD_ID")  # optional: instant command sync to one server

log = logging.getLogger("lumenbot")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

GAME_CHOICES = [app_commands.Choice(name="League of Legends", value="lol"),
                app_commands.Choice(name="Valorant", value="val")]
PERIODS = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "all": None}
PERIOD_CHOICES = [app_commands.Choice(name="Last 24 hours", value="24h"),
                  app_commands.Choice(name="Last 7 days", value="7d"),
                  app_commands.Choice(name="Last 30 days", value="30d"),
                  app_commands.Choice(name="All time", value="all")]


def parse_riot_id(riot_id: str) -> tuple[str, str]:
    if "#" not in riot_id:
        raise ValueError("Use your full Riot ID, like `Faker#KR1`.")
    name, tag = riot_id.rsplit("#", 1)
    if not name.strip() or not tag.strip():
        raise ValueError("Use your full Riot ID, like `Faker#KR1`.")
    return name.strip(), tag.strip()


def since_ts(period: str) -> int:
    secs = PERIODS[period]
    return 0 if secs is None else int(time.time()) - secs


def period_name(p: str) -> str:
    return next(c.name for c in PERIOD_CHOICES if c.value == p)


def notice(text: str, color: int = BRAND) -> discord.Embed:
    return discord.Embed(description=text, color=color)


# ---------------- bot ----------------
class LumenBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default(),
                         activity=discord.Activity(type=discord.ActivityType.watching, name="your ranked games"))
        self.db = DB(DB_PATH)
        self.assets = Assets()
        self.session: aiohttp.ClientSession | None = None
        self.lol: LolClient | None = None
        self.val: ValClient | None = None
        self.web_runner = None
        self.skingame = SkinGame(self)
        self.twitch_auth: TwitchAuth | None = None
        self.twitch: TwitchChat | None = None
        self.owner_ids: set[int] = set()

    async def setup_hook(self):
        self.session = aiohttp.ClientSession()
        self.lol = LolClient(self.session, RIOT_API_KEY)
        self.val = ValClient(self.session, HENRIK_API_KEY)
        await self.assets.load(self.session)
        await self.skingame.load()
        self.twitch_auth = TwitchAuth(self.db, self.session)
        self.tree.interaction_check = self.not_banned
        self.twitch_cmds = TwitchCommands(self)
        self.overlay = Overlay(self.db)          # OBS overlays waiting for !playsound
        self.rewards = Rewards(self)      # channel-points redeem that plays sounds
        self.rewards.start()
        self.spotify = Spotify(self)      # the streamer's Spotify, for song requests
        self.songs = Songs(self)          # song requests, played through a second OBS source (or Spotify)
        self.songs.start()
        self.obs_watch = ObsWatch(self)  # verifies the OBS overlay when a stream starts
        self.obs_watch.start()
        self.twitch = TwitchChat(self.twitch_auth, self.session, self.twitch_cmds.handle)
        self.twitch_timer_task = asyncio.create_task(self.twitch_cmds.timer_loop())
        self.twitch_lobby_task = asyncio.create_task(self.twitch_cmds.lobby_loop())
        self.started_at = time.time()
        asyncio.create_task(self.leave_banned_guilds())
        try:
            from admin import start_admin
            self.admin_runner = await start_admin(self)
        except Exception:
            log.exception("Admin site didn't start")
        self.twitch.wanted = self.db.twitch_channels()
        self.twitch.start()
        try:
            app = await self.application_info()
            self.owner_ids = {m.id for m in app.team.members} if app.team else {app.owner.id}
        except discord.HTTPException:
            log.warning("Couldn't read the application owner; Twitch bot setup will be unavailable.")
        try:
            self.web_runner = await start_web(self, link_account=link_account, link_error=LinkError,
                                                start_link_check=start_link_check, finish_link_check=finish_link_check, link_known=link_known,
                                              current_rank=current_rank)
        except OSError as ex:
            log.error("Website couldn't start: %s", ex)
        self.tree.add_command(link_group)
        self.skingame.register(self.tree)
        shop.register(self.tree, self.db)
        synced = False
        if DEV_GUILD_ID:
            guild = discord.Object(id=int(DEV_GUILD_ID))
            self.tree.copy_global_to(guild=guild)
            try:
                await self.tree.sync(guild=guild)
                synced = True
            except discord.Forbidden:
                log.warning("Can't register commands in DEV_GUILD_ID %s: the bot isn't in that server "
                            "(invite it, or clear DEV_GUILD_ID). Registering globally instead.", DEV_GUILD_ID)
                self.tree.clear_commands(guild=guild)
        if not synced:
            await self.tree.sync()
        poller.change_interval(minutes=POLL_MINUTES)
        poller.start()

    async def not_banned(self, inter: discord.Interaction) -> bool:
        """Every slash command passes through here: blocked users and servers get a short notice instead."""
        if self.db.is_banned("user", inter.user.id) or (inter.guild_id and self.db.is_banned("guild", inter.guild_id)):
            try:
                await inter.response.send_message("You've been blocked from using LumenBot.", ephemeral=True)
            except discord.HTTPException:
                pass
            return False
        return True

    async def leave_banned_guilds(self):
        await self.wait_until_ready()
        for g in list(self.guilds):
            if self.db.is_banned("guild", g.id):
                log.info("Leaving banned server %s (%s)", g.name, g.id)
                await g.leave()

    async def sync_twitch(self):
        """Call after a streamer connects / disconnects / toggles their channel."""
        if self.twitch:
            await self.twitch.set_channels(self.db.twitch_channels())

    async def close(self):
        poller.cancel()
        if self.twitch:
            await self.twitch.stop()
        if self.web_runner:
            await self.web_runner.cleanup()
        if self.session:
            await self.session.close()
        await super().close()

    async def render(self, game: str, m: dict, highlight: set) -> discord.File | None:
        sb = m.get("scoreboard")
        if not sb or not sb.get("players"):
            return None
        try:
            if game == "lol":
                buf = await render_lol(self.assets, self.session, sb, highlight, m["queue"])
            else:
                buf = await render_val(self.assets, self.session, sb, highlight)
            return discord.File(buf, filename="scoreboard.png")
        except Exception:
            log.exception("Scoreboard render failed for %s", m["match_id"])
            return None

    async def last_game_post(self, game: str, acc_row) -> tuple[discord.Embed, discord.File | None] | None:
        """Scoreboard card for an account's most recent tracked game (for /lastgame)."""
        rows = [row(r) for r in self.db.matches(game, acc_row["puuid"], limit=30)]
        if not rows:
            return None
        stored = rows[0]
        acc = {"puuid": acc_row["puuid"], "name": acc_row["riot_name"], "tag": acc_row["riot_tag"]}
        m = None
        try:
            if game == "lol":
                m = await self.lol.match(stored["match_id"], acc["puuid"], acc_row["region"])
            else:
                m = await self.val.match(stored["match_id"], acc["puuid"])
        except ApiError as ex:
            log.warning("Couldn't fetch match %s for /lastgame: %s", stored["match_id"], ex)
        if m is None:
            m = stored  # fall back to what we saved: card without the scoreboard image
        # LP/RR and rank only exist in our database, not in the match data.
        m.update(delta=stored["delta"], rank_after=stored["rank_after"], ranked=bool(stored["ranked"]),
                 queue=stored["queue"])
        file = await self.render(game, m, {acc["puuid"]})
        embed = match_post_embed(self.assets, game, [(acc, m)], {acc["puuid"]: rows}, has_image=file is not None)
        return embed, file

    async def post_twitch_results(self, game: str, entries: list[tuple[dict, dict]]):
        """One chat line per finished game, in the chat of every streamer who plays on that account."""
        if game != "lol" or not self.twitch:
            return
        names = {cid: name for cid, name in self.assets.champs.values()}
        for acc, m in entries:
            if not should_post(m):
                continue
            for login in self.db.twitch_result_channels(acc["puuid"]):
                try:
                    await self.twitch.say(login, result_line(m, acc["puuid"], lambda c: names.get(c, c)))
                except Exception:
                    log.exception("Twitch result post to #%s failed", login)

    async def announce_match(self, game: str, entries: list[tuple[dict, dict]]):
        """entries = [(tracked account, its parsed match)] for everyone tracked in one game."""
        histories = {acc["puuid"]: [row(r) for r in self.db.matches(game, acc["puuid"], limit=30)]
                     for acc, _ in entries}
        guilds: dict[int, list] = {}
        key = mode_key(game, entries[0][1])
        for acc, m in entries:
            for guild_id, discord_id in acc["links"]:
                if key is None or key not in self.db.get_modes(guild_id)[game]:
                    continue  # this server doesn't post this game mode
                featured = self.db.get_featured(guild_id)
                if featured is not None and featured != discord_id:
                    continue  # this server only posts its featured player's games
                if not any(a["puuid"] == acc["puuid"] for a, _ in guilds.get(guild_id, [])):
                    guilds.setdefault(guild_id, []).append((acc, m))
        for guild_id, ents in guilds.items():
            channel_id = self.db.get_channel(guild_id)
            channel = self.get_channel(channel_id) if channel_id else None
            if channel is None:
                continue
            highlight = {acc["puuid"] for acc, _ in ents}
            file = await self.render(game, ents[0][1], highlight)
            embed = match_post_embed(self.assets, game, ents, histories, has_image=file is not None)
            try:
                kwargs = {"file": file} if file else {}
                await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none(), **kwargs)
            except discord.HTTPException as ex:
                log.warning("Couldn't post to %s: %s", channel_id, ex)


bot = LumenBot()


MENTION_COOLDOWN: dict[tuple[int, int], float] = {}


def mentions_me(message: discord.Message) -> bool:
    """Tagged directly (@LumenBot) or through the bot's own role. A reply that only pings the bot doesn't count."""
    me = bot.user
    if f"<@{me.id}>" in message.content or f"<@!{me.id}>" in message.content:
        return True
    own_role = message.guild.self_role if message.guild else None
    return bool(own_role and own_role in message.role_mentions)


def mention_embed(message: discord.Message) -> discord.Embed:
    user = message.author
    e = discord.Embed(title=f"👋 Hey {user.display_name}!", color=BRAND,
                      description="I'm **LumenBot**. I post your League of Legends and Valorant games here the moment they end, "
                                  "with the full scoreboard, K/D/A and LP or RR.")
    rows = bot.db.user_accounts(message.guild.id, user.id) if message.guild else []
    if rows:
        lines = []
        several = {g for g in ("lol", "val") if sum(1 for r in rows if r["game"] == g) > 1}
        for r in rows:
            icon = "🟦" if r["game"] == "lol" else "🟥"
            rank = current_rank(r["game"], r["puuid"]) or "Unranked"
            star = " ⭐" if r["game"] in several and r["main"] else ""
            lines.append(f"{icon} **{r['riot_name']}#{r['riot_tag']}**{star} · {rank}")
        e.add_field(name="Your accounts", value="\n".join(lines), inline=False)
        e.add_field(name="Try these", value="`/lastgame` · `/stats` · `/recent` · `/leaderboard`", inline=False)
    else:
        e.add_field(name="Get started", value="Link your Riot account with `/link lol` or `/link valorant`. "
                                              "Your last games are imported straight away.", inline=False)
        e.add_field(name="Try these", value="`/leaderboard` · `/lastgame` · `/game skinguess`", inline=False)
    e.add_field(name="Mini games", value="`/game dailyskin` for coins · `/shop` · `/wallet`", inline=False)
    if message.guild and not bot.db.get_channel(message.guild.id) and user.guild_permissions.manage_guild:
        e.add_field(name="⚙️ Admin tip", value="No match channel is set yet. Pick one with `/setchannel`.", inline=False)
    site = os.getenv("PUBLIC_URL", "").rstrip("/")
    if site:
        e.add_field(name="Links", value=f"[Dashboard]({site}/dashboard) · [Twitch bot]({site}/twitch) · [All commands]({site}/#commands)",
                    inline=False)
    e.set_thumbnail(url=bot.user.display_avatar.url)
    return e


def chat_context(message: discord.Message) -> dict:
    """Real data some small-talk answers use: the person's ranks, and how busy this server is."""
    gid = message.guild.id
    lines = []
    for r in sorted(bot.db.user_accounts(gid, message.author.id), key=lambda r: r["game"]):
        icon, game = ("🟦", "LoL") if r["game"] == "lol" else ("🟥", "Valorant")
        lines.append(f"{icon} {game} · {r['riot_name']}#{r['riot_tag']} · {current_rank(r['game'], r['puuid']) or 'Unranked'}")
    players = bot.db.conn.execute("SELECT COUNT(DISTINCT discord_id) FROM accounts WHERE guild_id=?", (gid,)).fetchone()[0]
    last = bot.db.conn.execute("SELECT MAX(m.played_at) FROM matches m JOIN accounts a ON a.puuid=m.puuid AND a.game=m.game "
                               "WHERE a.guild_id=?", (gid,)).fetchone()[0]
    ago = None
    if last:
        s = time.time() - last
        ago = f"{max(1, int(s // 60))}m ago" if s < 3600 else f"{int(s // 3600)}h ago" if s < 86400 else f"{int(s // 86400)}d ago"
    return {"name": message.author.display_name, "rank_lines": lines, "players": players, "last_game_ago": ago}


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild or not mentions_me(message):
        return
    if bot.db.is_banned("user", message.author.id) or bot.db.is_banned("guild", message.guild.id):
        return
    key = (message.channel.id, message.author.id)
    if time.time() - MENTION_COOLDOWN.get(key, 0) < 4:
        return                                   # don't let one person spam it
    MENTION_COOLDOWN[key] = time.time()
    if len(MENTION_COOLDOWN) > 5000:
        MENTION_COOLDOWN.clear()
    answer = smalltalk.reply(message.content, chat_context(message))
    kwargs = {"embed": mention_embed(message)} if answer is smalltalk.CARD else {"content": answer[:1900]}
    try:
        await message.reply(mention_author=False, allowed_mentions=discord.AllowedMentions.none(), **kwargs)
    except discord.HTTPException:
        # Replying needs "Read Message History", which the invite doesn't ask for: post normally instead.
        try:
            await message.channel.send(allowed_mentions=discord.AllowedMentions.none(), **kwargs)
        except discord.HTTPException as ex:
            log.info("Couldn't answer a mention in %s: %s", message.channel.id, ex)


@bot.event
async def on_guild_join(guild: discord.Guild):
    if bot.db.is_banned("guild", guild.id):
        log.info("Banned server %s (%s) added the bot again: leaving", guild.name, guild.id)
        await guild.leave()


@bot.event
async def on_guild_remove(guild: discord.Guild):
    bot.db.remove_guild(guild.id)
    log.info("Removed from server %s: deleted its data", guild.id)


@tasks.loop(minutes=5)
async def poller():
    found: dict[tuple[str, str], list] = {}  # (game, match_id) -> [(acc, match)], so shared games post once
    for acc in bot.db.tracked():
        game = acc["game"]
        if (game == "lol" and not RIOT_API_KEY) or (game == "val" and not HENRIK_API_KEY):
            continue
        try:
            if game == "lol":
                try:
                    new = await sync_lol(bot.db, bot.lol, acc)
                except ApiError as ex:
                    if ex.status != 400 or "decrypt" not in str(ex).lower():
                        raise
                    # Saved PUUID came from a different API key: look it up again and move the data over.
                    fresh = await bot.lol.account(acc["name"], acc["tag"], acc["region"])
                    bot.db.migrate_puuid("lol", acc["puuid"], fresh["puuid"])
                    log.info("Refreshed PUUID for %s#%s after API key change", acc["name"], acc["tag"])
                    acc["puuid"] = fresh["puuid"]
                    new = await sync_lol(bot.db, bot.lol, acc)
            else:
                new = await sync_val(bot.db, bot.val, acc)
            if new:
                log.info("%s %s#%s: %d new match(es)", game, acc["name"], acc["tag"], len(new))
                for m in new:
                    if m["queue"] != "Remake":
                        found.setdefault((game, m["match_id"]), []).append((acc, m))
        except ApiError as ex:
            log.warning("Poll failed for %s %s#%s: %s", game, acc["name"], acc["tag"], ex)
        except Exception:
            log.exception("Unexpected error polling %s#%s", acc["name"], acc["tag"])
    for (game, _mid), entries in sorted(found.items(), key=lambda kv: kv[1][0][1]["played_at"]):
        try:
            await bot.announce_match(game, entries)
        except Exception:
            log.exception("Posting match %s failed", _mid)
        try:
            await bot.post_twitch_results(game, entries)
        except Exception:
            log.exception("Twitch result for %s failed", _mid)


@poller.before_loop
async def _wait_ready():
    await bot.wait_until_ready()


def current_rank(game: str, puuid: str) -> str | None:
    if game == "lol":
        snap = bot.db.get_snapshot("lol", puuid, "RANKED_SOLO_5x5") or bot.db.get_snapshot("lol", puuid, "RANKED_FLEX_SR")
        if snap:
            return snap["display"]
    for r in bot.db.matches(game, puuid, limit=50):
        if r["rank_after"]:
            return r["rank_after"]
    return None


def linked_embed(game: str, name: str, tag: str, region: str, puuid: str, imported: int) -> discord.Embed:
    rank = current_rank(game, puuid)
    e = discord.Embed(title=f"✅ {GAME_NAMES[game]} account linked",
                      description=f"**{name}#{tag}** · `{region.upper()}`", color=WIN)
    e.add_field(name="🏅 Rank", value=rank or "Unranked")
    e.add_field(name="📥 Imported", value=f"{imported} recent games")
    e.set_footer(text="New games will be posted automatically.")
    if icon := bot.assets.rank_icon(game, rank):
        e.set_thumbnail(url=icon)
    return e


# ---------------- linking (shared by /link and the website) ----------------
class LinkError(Exception):
    pass


FREE_ICONS = list(range(0, 29))   # the starter profile icons every League account owns


def icon_url(icon_id: int) -> str:
    v = getattr(bot.assets, "lol_version", None)
    if v:
        return f"https://ddragon.leagueoflegends.com/cdn/{v}/img/profileicon/{icon_id}.png"
    return f"https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/default/v1/profile-icons/{icon_id}.jpg"


async def _resolve(game: str, riot_id: str, region: str | None) -> tuple[str, str, str, str]:
    """Riot ID -> (name, tag, region, puuid), with friendly errors."""
    if game == "lol" and not RIOT_API_KEY or game == "val" and not HENRIK_API_KEY:
        raise LinkError(f"{GAME_NAMES[game]} tracking isn't set up.")
    if game == "lol" and region not in PLATFORM_TO_REGION:
        raise LinkError("Pick your League server (for example euw1 or na1).")
    if game == "val" and region and region not in VAL_REGIONS:
        raise LinkError("Unknown Valorant region.")
    try:
        name, tag = parse_riot_id(riot_id)
        if game == "lol":
            account = await bot.lol.account(name, tag, region)
            return account.get("gameName", name), account.get("tagLine", tag), region, account["puuid"]
        account = await bot.val.account(name, tag)
        return account["name"], account["tag"], region or account["region"], account["puuid"]
    except ValueError as ex:
        raise LinkError(str(ex))
    except ApiError as ex:
        raise LinkError("Couldn't find that Riot ID." if ex.status == 404 else f"Riot API error ({ex.status}).")


def _check_limit(guild_id: int, user_id: int, game: str, puuid: str):
    if not bot.db.get_account(guild_id, user_id, game, pick=puuid) and \
            bot.db.count_accounts(guild_id, user_id, game) >= bot.db.MAX_ACCOUNTS:
        raise LinkError(f"You can link up to {bot.db.MAX_ACCOUNTS} {GAME_NAMES[game]} accounts per server. "
                        f"Unlink one first with /unlink.")


async def _save_link(guild_id: int, user_id: int, game: str, name: str, tag: str, region: str, puuid: str) -> dict:
    """Save the link and import recent games."""
    bot.db.link(guild_id, user_id, game, name, tag, region, puuid)
    main = bot.db.get_account(guild_id, user_id, game)
    acc = {"puuid": puuid, "region": region, "name": name, "tag": tag}
    try:
        seeded = await (sync_lol(bot.db, bot.lol, acc, seed=True) if game == "lol"
                        else sync_val(bot.db, bot.val, acc, seed=True))
    except ApiError as ex:
        log.warning("Seed failed: %s", ex)
        seeded = []
    return {"game": game, "name": name, "tag": tag, "region": region, "puuid": puuid, "imported": len(seeded),
            "main": main["puuid"] == puuid, "main_name": f"{main['riot_name']}#{main['riot_tag']}",
            "count": bot.db.count_accounts(guild_id, user_id, game)}


async def link_account(guild_id: int, user_id: int, game: str, riot_id: str, region: str | None) -> dict:
    """Valorant: look up and link straight away. League links go through the profile-icon check instead."""
    if game == "lol":
        raise LinkError("League accounts are linked with a quick profile-icon check.")
    name, tag, region, puuid = await _resolve(game, riot_id, region)
    _check_limit(guild_id, user_id, game, puuid)
    return await _save_link(guild_id, user_id, game, name, tag, region, puuid)


async def link_known(guild_id: int, user_id: int, game: str, puuid: str) -> dict:
    """Link an account this person already linked in another server, in one click."""
    row = next((r for r in bot.db.known_accounts(user_id, game) if r["puuid"] == puuid), None)
    if not row:
        raise LinkError("That account isn't linked to you in any other server.")
    if bot.db.get_account(guild_id, user_id, game, pick=puuid):
        raise LinkError(f"{row['riot_name']}#{row['riot_tag']} is already linked to you in this server.")
    _check_limit(guild_id, user_id, game, puuid)
    return await _save_link(guild_id, user_id, game, row["riot_name"], row["riot_tag"], row["region"], puuid)


async def start_link_check(guild_id: int, user_id: int, riot_id: str, region: str | None) -> dict:
    """Step 1 of a League link: pick 3 free starter icons the account isn't using and remember them for 15 minutes."""
    name, tag, region, puuid = await _resolve("lol", riot_id, region)
    if bot.db.get_account(guild_id, user_id, "lol", pick=puuid):
        raise LinkError(f"{name}#{tag} is already linked to you in this server.")
    _check_limit(guild_id, user_id, "lol", puuid)
    if bot.db.owns_account(user_id, "lol", puuid):    # already proven in another server: no need to check again
        return dict(await _save_link(guild_id, user_id, "lol", name, tag, region, puuid), linked=True)
    try:
        current = await bot.lol.profile_icon(puuid, region)
    except ApiError as ex:
        raise LinkError(f"Couldn't read that account's profile icon (Riot API error {ex.status}). Try again in a minute.")
    icons = random.sample([i for i in FREE_ICONS if i != current], 3)
    bot.db.link_check_save(guild_id, user_id, name, tag, region, puuid, icons)
    return {"name": name, "tag": tag, "region": region, "icons": [{"id": i, "url": icon_url(i)} for i in icons],
            "current": {"id": current, "url": icon_url(current)}, "minutes": bot.db.LINK_CHECK_TTL // 60}


async def finish_link_check(guild_id: int, user_id: int) -> dict:
    """Step 2: link only if the account now wears one of the 3 icons."""
    c = bot.db.link_check_get(guild_id, user_id)
    if not c:
        raise LinkError("That check has expired. Start linking again to get new icons.")
    try:
        icon = await bot.lol.profile_icon(c["puuid"], c["region"])
    except ApiError as ex:
        raise LinkError(f"Couldn't read your profile icon (Riot API error {ex.status}). Try again in a minute.")
    if icon not in c["icons"]:
        raise LinkError("Riot still shows a different profile icon. Change it to one of the 3 icons in the League "
                        "client, wait a few seconds, then try again.")
    _check_limit(guild_id, user_id, "lol", c["puuid"])
    bot.db.link_check_clear(guild_id, user_id)
    return await _save_link(guild_id, user_id, "lol", c["riot_name"], c["riot_tag"], c["region"], c["puuid"])


def link_done_embed(r: dict) -> discord.Embed:
    e = linked_embed(r["game"], r["name"], r["tag"], r["region"], r["puuid"], r["imported"])
    if r["count"] > 1:
        e.add_field(name="⭐ Main account", inline=False, value=(
            "This is your main: commands use it unless you pick another account." if r["main"] else
            f"Your main is still **{r['main_name']}**. Pick this one with the `account` option on "
            f"`/stats`, `/recent` and `/lastgame`, or make it your main with `/main`."))
    return e


def icon_check_embeds(c: dict) -> list[discord.Embed]:
    head = discord.Embed(title="🖼️ One quick check before linking", color=BRAND, description=(
        f"To prove **{c['name']}#{c['tag']}** is yours, set your League profile icon to **any one** of these "
        f"3 free starter icons (every account has them).\n\n"
        f"**In the League client:** click your profile icon at the top right, pick one of these, then close the window.\n"
        f"Then press **I've changed it**. You have {c['minutes']} minutes, and you can switch your icon back afterwards."))
    return [head] + [discord.Embed(title=f"Option {n}", color=BRAND).set_thumbnail(url=i["url"])
                     for n, i in enumerate(c["icons"], 1)]


class IconCheckView(discord.ui.View):
    def __init__(self, guild_id: int, user_id: int):
        super().__init__(timeout=bot.db.LINK_CHECK_TTL)
        self.guild_id, self.user_id = guild_id, user_id

    @discord.ui.button(label="I've changed it", emoji="✅", style=discord.ButtonStyle.success)
    async def done(self, inter: discord.Interaction, button: discord.ui.Button):
        if inter.user.id != self.user_id:
            return await inter.response.send_message(embed=notice("This check isn't yours."), ephemeral=True)
        await inter.response.defer()
        try:
            r = await finish_link_check(self.guild_id, self.user_id)
        except LinkError as ex:
            return await inter.followup.send(embed=notice(f"❌ {ex}"), ephemeral=True)
        self.stop()
        await inter.edit_original_response(embeds=[link_done_embed(r)], view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, inter: discord.Interaction, button: discord.ui.Button):
        bot.db.link_check_clear(self.guild_id, self.user_id)
        self.stop()
        await inter.response.edit_message(embeds=[notice("Linking cancelled.")], view=None)


def dashboard_url(guild_id: int) -> str | None:
    site = os.getenv("PUBLIC_URL", "").rstrip("/")
    return f"{site}/dashboard?server={guild_id}" if site else None


# ---------------- /link ----------------
link_group = app_commands.Group(name="link", description="Link your Riot account", guild_only=True)


async def _link_lol(inter: discord.Interaction, riot_id: str, region: str):
    have = bot.db.game_accounts(inter.guild_id, inter.user.id, "lol")
    if have:                                   # extra accounts are added on the dashboard, with the icon check
        url = dashboard_url(inter.guild_id)
        e = notice(f"You already have **{have[0]['riot_name']}#{have[0]['riot_tag']}** linked here. To link another "
                   f"League account, use the dashboard: it walks you through the quick profile-icon check."
                   + ("" if url else " Ask the bot owner for the dashboard link."))
        view = discord.ui.View()
        if url:
            view.add_item(discord.ui.Button(label="Open the dashboard", url=url, emoji="🔗"))
        return await inter.response.send_message(embed=e, view=view, ephemeral=True)
    await inter.response.defer(ephemeral=True, thinking=True)
    try:
        c = await start_link_check(inter.guild_id, inter.user.id, riot_id, region)
    except LinkError as ex:
        return await inter.followup.send(embed=notice(f"❌ {ex}"))
    if c.get("linked"):                        # verified in another server already
        return await inter.followup.send(embed=link_done_embed(c))
    await inter.followup.send(embeds=icon_check_embeds(c), view=IconCheckView(inter.guild_id, inter.user.id))


async def _link_command(inter: discord.Interaction, game: str, riot_id: str, region: str | None):
    if game == "lol":
        return await _link_lol(inter, riot_id, region)
    await inter.response.defer(ephemeral=True, thinking=True)
    try:
        r = await link_account(inter.guild_id, inter.user.id, game, riot_id, region)
    except LinkError as ex:
        return await inter.followup.send(embed=notice(f"❌ {ex}"))
    await inter.followup.send(embed=link_done_embed(r))


@link_group.command(name="lol", description="Link your League of Legends account")
@app_commands.describe(riot_id="Your Riot ID, e.g. Faker#KR1", server="Your LoL server")
@app_commands.choices(server=[app_commands.Choice(name=p, value=p) for p in PLATFORM_TO_REGION])
async def link_lol(inter: discord.Interaction, riot_id: str, server: app_commands.Choice[str]):
    await _link_command(inter, "lol", riot_id, server.value)


@link_group.command(name="valorant", description="Link your Valorant account")
@app_commands.describe(riot_id="Your Riot ID, e.g. TenZ#0505", region="Leave empty to auto-detect")
@app_commands.choices(region=[app_commands.Choice(name=r, value=r) for r in VAL_REGIONS])
async def link_val(inter: discord.Interaction, riot_id: str, region: app_commands.Choice[str] | None = None):
    await _link_command(inter, "val", riot_id, region.value if region else None)


# ---------------- picking one of several accounts ----------------
async def account_autocomplete(inter: discord.Interaction, current: str):
    """The accounts of the chosen user (or you), for the chosen game if one is picked. Main first, marked ⭐."""
    ns = inter.namespace
    user = getattr(ns, "user", None)
    game = getattr(ns, "game", None)
    game = getattr(game, "value", game)
    rows = bot.db.user_accounts(inter.guild_id, user.id if user else inter.user.id)
    cur = (current or "").lower()
    out = []
    for r in rows:
        if game and r["game"] != game:
            continue
        label = f"{'⭐ ' if r['main'] else ''}{r['riot_name']}#{r['riot_tag']} · {GAME_NAMES[r['game']]}"
        if cur in label.lower():
            out.append(app_commands.Choice(name=label[:100], value=r["puuid"][:100]))
    return out[:25]


def pick_account(inter: discord.Interaction, user, game: str, account: str | None):
    """(account row, error text). With no `account`, the person's main."""
    acc = bot.db.get_account(inter.guild_id, user.id, game, pick=account)
    if acc:
        return acc, None
    if account and bot.db.get_account(inter.guild_id, user.id, game):
        return None, f"{user.display_name} doesn't have that {GAME_NAMES[game]} account linked here."
    return None, f"{user.display_name} hasn't linked a {GAME_NAMES[game]} account. Use `/link`."


# ---------------- other commands ----------------
@bot.tree.command(name="unlink", description="Unlink one account, a game's accounts, or everything")
@app_commands.guild_only()
@app_commands.choices(game=GAME_CHOICES)
@app_commands.describe(account="Just this account (leave empty to unlink every account for the game)",
                       game="Only this game's accounts")
@app_commands.autocomplete(account=account_autocomplete)
async def unlink(inter: discord.Interaction, game: app_commands.Choice[str] | None = None, account: str | None = None):
    g = game.value if game else None
    if account:
        row_ = next((r for r in bot.db.user_accounts(inter.guild_id, inter.user.id)
                     if account in (r["puuid"], f"{r['riot_name']}#{r['riot_tag']}") and (not g or r["game"] == g)), None)
        if not row_:
            return await inter.response.send_message(embed=notice("You don't have that account linked here."), ephemeral=True)
        bot.db.unlink(inter.guild_id, inter.user.id, row_["game"], row_["puuid"])
        left = bot.db.get_account(inter.guild_id, inter.user.id, row_["game"])
        extra = f" Your main is now **{left['riot_name']}#{left['riot_tag']}**." if left and row_["main"] else ""
        return await inter.response.send_message(
            embed=notice(f"🔓 Unlinked **{row_['riot_name']}#{row_['riot_tag']}**.{extra}"), ephemeral=True)
    n = bot.db.unlink(inter.guild_id, inter.user.id, g)
    await inter.response.send_message(
        embed=notice(f"🔓 Unlinked {n} account(s)." if n else "You had nothing linked."), ephemeral=True)


@bot.tree.command(name="main", description="Choose which account commands use by default")
@app_commands.guild_only()
@app_commands.describe(account="The account to make your main")
@app_commands.autocomplete(account=account_autocomplete)
async def main_cmd(inter: discord.Interaction, account: str):
    row_ = next((r for r in bot.db.user_accounts(inter.guild_id, inter.user.id)
                 if account in (r["puuid"], f"{r['riot_name']}#{r['riot_tag']}")), None)
    if not row_:
        return await inter.response.send_message(embed=notice("You don't have that account linked here."), ephemeral=True)
    bot.db.set_main(inter.guild_id, inter.user.id, row_["game"], row_["puuid"])
    await inter.response.send_message(embed=notice(
        f"⭐ **{row_['riot_name']}#{row_['riot_tag']}** is now your main {GAME_NAMES[row_['game']]} account.", WIN), ephemeral=True)


@bot.tree.command(name="accounts", description="Show linked accounts")
@app_commands.guild_only()
async def accounts(inter: discord.Interaction, user: discord.Member | None = None):
    user = user or inter.user
    rows = bot.db.user_accounts(inter.guild_id, user.id)
    e = discord.Embed(title="🔗 Linked accounts", color=BRAND)
    e.set_author(name=user.display_name, icon_url=user.display_avatar.url)
    if not rows:
        e.description = "Nothing linked yet. Use `/link lol` or `/link valorant`."
    several = {g for g in ("lol", "val") if sum(1 for r in rows if r["game"] == g) > 1}
    for r in rows:
        rank = current_rank(r["game"], r["puuid"])
        star = " · ⭐ main" if r["game"] in several and r["main"] else ""
        e.add_field(name=GAME_NAMES[r["game"]] + star, inline=False,
                    value=f"**{r['riot_name']}#{r['riot_tag']}** · `{r['region'].upper()}`\n🏅 {rank or 'Unranked'}")
    if several:
        e.set_footer(text="Commands use your ⭐ main. Change it with /main, or pick an account with the account option.")
    await inter.response.send_message(embed=e, ephemeral=True)


@bot.tree.command(name="setchannel", description="Post match updates in this channel")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def setchannel(inter: discord.Interaction, channel: discord.TextChannel | None = None):
    channel = channel or inter.channel
    bot.db.set_channel(inter.guild_id, channel.id)
    await inter.response.send_message(embed=notice(f"📣 Match updates will be posted in {channel.mention}.", WIN))


class ModesSelect(discord.ui.Select):
    def __init__(self, game: str, current: list[str]):
        super().__init__(placeholder="Choose which modes get posted", min_values=0,
                         max_values=len(MODES[game]),
                         options=[discord.SelectOption(label=name[:100], value=k, default=k in current)
                                  for k, name in MODES[game]])
        self.game = game

    async def callback(self, inter: discord.Interaction):
        modes = bot.db.set_modes(inter.guild_id, self.game, self.values)
        chosen = ", ".join(mode_label(self.game, k) for k in modes[self.game]) or "nothing (posts are off)"
        await inter.response.edit_message(embed=notice(f"✅ **{GAME_NAMES[self.game]}** posts: {chosen}"), view=None)


class ModesView(discord.ui.View):
    def __init__(self, game: str, current: list[str]):
        super().__init__(timeout=300)
        self.add_item(ModesSelect(game, current))


@bot.tree.command(name="modes", description="Choose which game modes get posted automatically")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.choices(game=GAME_CHOICES)
async def modes_cmd(inter: discord.Interaction, game: app_commands.Choice[str]):
    current = bot.db.get_modes(inter.guild_id)[game.value]
    names = ", ".join(mode_label(game.value, k) for k in current) or "nothing (posts are off)"
    e = notice(f"**{GAME_NAMES[game.value]}** games posted right now: {names}\n"
               f"Pick the modes below. Everyone still counts for `/stats`, `/lastgame` and the leaderboard.")
    await inter.response.send_message(embed=e, view=ModesView(game.value, current), ephemeral=True)


@bot.tree.command(name="stats", description="Progress, K/D/A and LP/RR over a period")
@app_commands.guild_only()
@app_commands.choices(game=GAME_CHOICES, period=PERIOD_CHOICES)
@app_commands.describe(account="Which linked account (default: the main)")
@app_commands.autocomplete(account=account_autocomplete)
async def stats(inter: discord.Interaction, game: app_commands.Choice[str],
                period: app_commands.Choice[str] | None = None, user: discord.Member | None = None,
                account: str | None = None):
    user = user or inter.user
    g, p = game.value, (period.value if period else "7d")
    acc, err = pick_account(inter, user, g, account)
    if not acc:
        return await inter.response.send_message(embed=notice(err), ephemeral=True)
    rows = [row(r) for r in bot.db.matches(g, acc["puuid"], since=since_ts(p))]
    await inter.response.send_message(
        embed=stats_embed(bot.assets, g, acc, user, rows, period_name(p), current_rank(g, acc["puuid"])))


@bot.tree.command(name="recent", description="Last 10 tracked games")
@app_commands.guild_only()
@app_commands.choices(game=GAME_CHOICES)
@app_commands.describe(account="Which linked account (default: the main)")
@app_commands.autocomplete(account=account_autocomplete)
async def recent(inter: discord.Interaction, game: app_commands.Choice[str], user: discord.Member | None = None,
                 account: str | None = None):
    user = user or inter.user
    g = game.value
    acc, err = pick_account(inter, user, g, account)
    if not acc:
        return await inter.response.send_message(embed=notice(err), ephemeral=True)
    rows = [row(r) for r in bot.db.matches(g, acc["puuid"], limit=10)]
    if not rows:
        return await inter.response.send_message(embed=notice("No tracked games yet."), ephemeral=True)
    await inter.response.send_message(embed=recent_embed(bot.assets, g, acc, user, rows))


@bot.tree.command(name="lastgame", description="Show the full scoreboard of the most recent game")
@app_commands.guild_only()
@app_commands.choices(game=GAME_CHOICES)
@app_commands.describe(game="Which game", user="Whose last game (default: you)",
                       account="Which linked account (default: the main)")
@app_commands.autocomplete(account=account_autocomplete)
async def lastgame(inter: discord.Interaction, game: app_commands.Choice[str], user: discord.Member | None = None,
                   account: str | None = None):
    user = user or inter.user
    g = game.value
    acc, err = pick_account(inter, user, g, account)
    if not acc:
        return await inter.response.send_message(embed=notice(err), ephemeral=True)
    await inter.response.defer(thinking=True)
    post = await bot.last_game_post(g, acc)
    if post is None:
        return await inter.followup.send(embed=notice("No tracked games yet. Play one and try again! 🎮"))
    embed, file = post
    kwargs = {"file": file} if file else {}
    await inter.followup.send(embed=embed, allowed_mentions=discord.AllowedMentions.none(), **kwargs)


@bot.tree.command(name="leaderboard", description="Who gained the most LP/RR")
@app_commands.guild_only()
@app_commands.choices(game=GAME_CHOICES, period=PERIOD_CHOICES)
async def leaderboard(inter: discord.Interaction, game: app_commands.Choice[str],
                      period: app_commands.Choice[str] | None = None):
    g, p = game.value, (period.value if period else "7d")
    since = since_ts(p)
    board = []
    for acc in bot.db.guild_accounts(inter.guild_id, g):
        rows = [r for r in bot.db.matches(g, acc["puuid"], since=since) if r["ranked"]]
        if not rows:
            continue
        k, d, a = (sum(r[x] for r in rows) for x in ("kills", "deaths", "assists"))
        board.append({
            "discord_id": acc["discord_id"],
            "name": f"{acc['riot_name']}#{acc['riot_tag']}",
            "net": sum(r["delta"] for r in rows if r["delta"] is not None),
            "games": len(rows),
            "wins": sum(1 for r in rows if r["win"] == 1),
            "kda": kda(k, d, a),
            "rank": current_rank(g, acc["puuid"]),
        })
    if not board:
        return await inter.response.send_message(embed=notice("Nobody has played ranked in that period. 💤"))
    board.sort(key=lambda b: b["net"], reverse=True)
    await inter.response.send_message(embed=leaderboard_embed(g, period_name(p), board))


if __name__ == "__main__":
    bot.run(DISCORD_TOKEN, log_handler=None)

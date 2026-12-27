"""LumenBot website: landing page, Discord sign-in and the dashboard API.

Runs inside the bot process (so it shares the database and the live Discord connection)
on 127.0.0.1, with Caddy in front of it for HTTPS.
"""
import asyncio
import json
import logging
import os
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode

import aiohttp
from aiohttp import web

from embeds import GAME_NAMES, UNIT, kda, row
from lol import PLATFORM_TO_REGION
from modes import MODES
from catalog import title_text
from valorant import REGIONS as VAL_REGIONS

log = logging.getLogger("lumenbot.web")

WEB_DIR = Path(__file__).parent / "web"
COOKIE = "lb_session"
STATE_COOKIE = "lb_state"
NEXT_COOKIE = "lb_next"
TWITCH_STATE_COOKIE = "lb_tw_state"
SPOTIFY_STATE_COOKIE = "lb_sp_state"
TWITCH_AUTHORIZE = "https://id.twitch.tv/oauth2/authorize"
from twitch_cmds import TW_LIMITS, check_custom, check_timer   # one set of rules for the dashboard and for !addcom in chat
DISCORD_API = "https://discord.com/api/v10"
MANAGE_GUILD, ADMINISTRATOR = 0x20, 0x8


def redirect(url: str) -> web.Response:
    return web.Response(status=302, headers={"Location": url})


class Web:
    def __init__(self, bot, *, link_account, link_error, current_rank, start_link_check=None, finish_link_check=None, link_known=None):
        self.bot = bot
        self.link_known = link_known
        self.db = bot.db
        self.link_account = link_account
        self.start_link_check = start_link_check
        self.finish_link_check = finish_link_check
        self.LinkError = link_error
        self.current_rank = current_rank
        self.client_id = os.getenv("DISCORD_CLIENT_ID", "")
        self.client_secret = os.getenv("DISCORD_CLIENT_SECRET", "")
        self.public_url = os.getenv("PUBLIC_URL", "").rstrip("/")
        self._tw_test: dict[int, float] = {}
        self._cooldown: dict[int, float] = {}
        self._names: dict[tuple[int, int], tuple[str, float]] = {}
        self._stats: dict = {}
        self._stats_at = 0.0

    # ---------------- helpers ----------------
    @property
    def login_ready(self) -> bool:
        return bool(self.client_id and self.client_secret and self.public_url)

    @property
    def redirect_uri(self) -> str:
        return f"{self.public_url}/auth/callback"

    def invite_url(self) -> str:
        return (f"https://discord.com/oauth2/authorize?client_id={self.client_id}"
                "&scope=bot+applications.commands&permissions=19456")

    def session(self, request):
        s = self.db.get_session(request.cookies.get(COOKIE))
        if s and self.db.is_banned("user", s["discord_id"]):
            return None
        return s

    def require_session(self, request):
        s = self.session(request)
        if not s:
            raise web.HTTPUnauthorized(text='{"error":"Please sign in again."}', content_type="application/json")
        return s

    @staticmethod
    def require_csrf(request):
        if request.headers.get("X-LumenBot") != "1":
            raise web.HTTPForbidden(text='{"error":"Bad request."}', content_type="application/json")

    def guild_for(self, s, gid: str):
        """The guild only if the signed-in user is in it and the bot is too."""
        g = next((g for g in s["guilds"] if g["id"] == gid), None)
        live = self.bot.get_guild(int(gid)) if gid.isdigit() else None
        if not g or not live:
            raise web.HTTPNotFound(text='{"error":"Server not found."}', content_type="application/json")
        return g, live

    @staticmethod
    def page(name: str):
        return web.FileResponse(WEB_DIR / name)

    # ---------------- pages ----------------
    async def index(self, request):
        return self.page("index.html")

    async def signup(self, request):
        if self.session(request):
            raise web.HTTPFound("/dashboard")
        return self.page("signup.html")

    async def dashboard(self, request):
        if not self.session(request):
            raise web.HTTPFound("/signup")
        return self.page("dashboard.html")

    async def terms(self, request):
        return self.page("terms.html")

    async def privacy(self, request):
        return self.page("privacy.html")

    async def config(self, request):
        return web.json_response({"invite_url": self.invite_url(), "login_ready": self.login_ready})

    def stats(self) -> dict:
        """Public counters for the landing page (cached for a minute)."""
        now = time.time()
        if now - self._stats_at > 60 or not self._stats:
            c = self.db.conn
            self._stats = {
                "servers": len(self.bot.guilds),
                "players": c.execute("SELECT COUNT(DISTINCT discord_id) FROM accounts").fetchone()[0],
                "games": c.execute("SELECT COUNT(DISTINCT game || match_id) FROM matches").fetchone()[0],
            }
            self._stats_at = now
        return self._stats

    async def api_stats(self, request):
        resp = web.json_response(self.stats())
        resp.headers["Cache-Control"] = "public, max-age=60"
        return resp

    # ---------------- Discord sign-in ----------------
    async def login(self, request):
        if not self.login_ready:
            raise web.HTTPFound("/signup?error=setup")
        state = secrets.token_urlsafe(24)
        url = "https://discord.com/oauth2/authorize?" + urlencode({
            "client_id": self.client_id, "response_type": "code", "redirect_uri": self.redirect_uri,
            "scope": "identify guilds", "state": state, "prompt": "none"})
        resp = redirect(url)
        resp.set_cookie(STATE_COOKIE, state, max_age=600, httponly=True, secure=True, samesite="Lax")
        nxt = request.query.get("next", "")
        if nxt in ("/twitch", "/dashboard"):
            resp.set_cookie(NEXT_COOKIE, nxt, max_age=600, httponly=True, secure=True, samesite="Lax")
        return resp

    async def callback(self, request):
        code, state = request.query.get("code"), request.query.get("state")
        if not code or not state or state != request.cookies.get(STATE_COOKIE):
            raise web.HTTPFound("/signup?error=denied")
        s = self.bot.session
        try:
            async with s.post(f"{DISCORD_API}/oauth2/token", data={
                    "client_id": self.client_id, "client_secret": self.client_secret,
                    "grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri}) as r:
                tok = await r.json()
                if r.status != 200:
                    log.warning("OAuth token exchange failed: %s %s", r.status, tok.get("error"))
                    raise web.HTTPFound("/signup?error=login")
            auth = {"Authorization": f"Bearer {tok['access_token']}"}
            async with s.get(f"{DISCORD_API}/users/@me", headers=auth) as r:
                me = await r.json()
            async with s.get(f"{DISCORD_API}/users/@me/guilds", headers=auth) as r:
                guilds = await r.json() if r.status == 200 else []
        except aiohttp.ClientError:
            raise web.HTTPFound("/signup?error=login")

        # Keep only servers LumenBot is in: we never store the rest of someone's server list.
        mine = []
        for g in guilds:
            if self.bot.get_guild(int(g["id"])) is None:
                continue
            perms = int(g.get("permissions", 0))
            mine.append({"id": g["id"], "name": g["name"], "icon": g.get("icon"),
                         "manage": bool(g.get("owner") or perms & MANAGE_GUILD or perms & ADMINISTRATOR)})
        token = secrets.token_urlsafe(32)
        if self.db.is_banned("user", me["id"]):
            raise web.HTTPFound("/signup?error=banned")
        self.db.create_session(token, int(me["id"]), me.get("global_name") or me["username"], me.get("avatar"), mine)
        nxt = request.cookies.get(NEXT_COOKIE)
        resp = redirect(nxt if nxt in ("/twitch", "/dashboard") else "/dashboard")
        resp.set_cookie(COOKIE, token, max_age=7 * 86400, httponly=True, secure=True, samesite="Lax")
        resp.del_cookie(STATE_COOKIE)
        resp.del_cookie(NEXT_COOKIE)
        return resp

    # ---------------- Twitch ----------------
    async def twitch_page(self, request):
        return self.page("twitch.html")

    @property
    def twitch_redirect_uri(self) -> str:
        return f"{self.public_url}/twitch/callback"

    def _twitch_authorize(self, kind: str, scope: str) -> web.Response:
        auth = self.bot.twitch_auth
        if not auth or not auth.configured or not self.public_url:
            raise web.HTTPFound("/twitch?error=setup")
        state = f"{kind}.{secrets.token_urlsafe(24)}"
        params = {"client_id": auth.client_id, "redirect_uri": self.twitch_redirect_uri, "response_type": "code",
                  "scope": scope, "state": state}
        if kind == "bot":
            params["force_verify"] = "true"      # make sure the right (bot) Twitch account is picked
        resp = redirect(f"{TWITCH_AUTHORIZE}?{urlencode(params)}")
        resp.set_cookie(TWITCH_STATE_COOKIE, state, max_age=600, httponly=True, secure=True, samesite="Lax")
        return resp

    async def twitch_connect(self, request):
        """A streamer connects their own channel (identity only, no permissions)."""
        if not self.session(request):
            raise web.HTTPFound("/login?next=/twitch")
        return self._twitch_authorize("streamer", "")

    async def twitch_mod_login(self, request):
        """A Twitch mod proves which channels they moderate (read-only scope), to manage LumenBot there."""
        if not self.session(request):
            raise web.HTTPFound("/login?next=/dashboard")
        return self._twitch_authorize("mod", "user:read:moderated_channels")

    async def twitch_rewards_login(self, request):
        """The streamer lets LumenBot create and run a channel-points redeem (and refund it when a sound can't play)."""
        s = self.session(request)
        if not s:
            raise web.HTTPFound("/login?next=/dashboard")
        if not self.db.twitch_get(s["discord_id"]):
            raise web.HTTPFound("/twitch")
        from rewards import SCOPE
        return self._twitch_authorize("srreward" if request.query.get("for") == "songs" else "rewards", SCOPE)

    async def spotify_login(self, request):
        """The streamer signs in to Spotify, so Spotify song requests play in their own Spotify app."""
        s = self.session(request)
        if not s:
            raise web.HTTPFound("/login?next=/dashboard")
        if not self.db.twitch_get(s["discord_id"]):
            raise web.HTTPFound("/twitch")
        if not self.bot.spotify.configured:
            raise web.HTTPFound("/dashboard?twitch&spotify=off")
        state = secrets.token_urlsafe(24)
        resp = web.HTTPFound(self.bot.spotify.authorize_url(state))
        resp.set_cookie(SPOTIFY_STATE_COOKIE, state, max_age=600, httponly=True, secure=True, samesite="Lax")
        return resp

    async def spotify_callback(self, request):
        from spotify import SpotifyError
        s = self.session(request)
        code, state = request.query.get("code"), request.query.get("state", "")
        if not s or not code or not state or state != request.cookies.get(SPOTIFY_STATE_COOKIE) \
                or not self.db.twitch_get(s["discord_id"]):
            raise web.HTTPFound("/dashboard?twitch&spotify=denied")
        try:
            await self.bot.spotify.connect(s["discord_id"], code)
            result = "connected"
        except SpotifyError as ex:
            log.info("Spotify connect failed for %s: %s", s["discord_id"], ex)
            result = "notallowed" if "isn't allowed" in str(ex) else "failed"
        except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, ValueError):
            result = "failed"
        resp = web.HTTPFound(f"/dashboard?twitch&spotify={result}")
        resp.del_cookie(SPOTIFY_STATE_COOKIE)
        if result == "connected":
            asyncio.create_task(self.bot.songs.advance(s["discord_id"]))
            asyncio.create_task(self.bot.rewards.song_refresh_prompt(s["discord_id"]))
        return resp

    async def twitch_bot_login(self, request):
        """The bot owner logs LumenBot's Twitch account in once, so it can read and send chat."""
        s = self.session(request)
        if not s:
            raise web.HTTPFound("/login?next=/twitch")
        if s["discord_id"] not in self.bot.owner_ids:
            raise web.HTTPFound("/twitch?error=owner")
        return self._twitch_authorize("bot", "chat:read chat:edit")

    async def twitch_callback(self, request):
        code, state = request.query.get("code"), request.query.get("state", "")
        s = self.session(request)
        if not code or not state or state != request.cookies.get(TWITCH_STATE_COOKIE) or not s:
            raise web.HTTPFound("/twitch?error=denied")
        kind = state.split(".", 1)[0]
        auth = self.bot.twitch_auth
        try:
            tok = await auth.exchange_code(code, self.twitch_redirect_uri)
            user = await auth.whoami(tok["access_token"])
            modded = await auth.moderated_channels(tok["access_token"], user["id"]) if kind == "mod" else []
        except (RuntimeError, aiohttp.ClientError) as ex:
            log.warning("Twitch sign-in failed: %s", ex)
            raise web.HTTPFound("/twitch?error=login")
        if kind == "bot":
            if s["discord_id"] not in self.bot.owner_ids:
                raise web.HTTPFound("/twitch?error=owner")
            auth.save_bot(tok, user["login"], user["id"])
            if self.bot.twitch and self.bot.twitch.ws and not self.bot.twitch.ws.closed:
                await self.bot.twitch.ws.close()      # reconnect as the new bot account
            done = "/twitch?bot=connected"
        elif kind in ("rewards", "srreward"):
            from rewards import RewardError
            link = self.db.twitch_get(s["discord_id"])
            if not link or self.db.twitch_blocked(link):
                raise web.HTTPFound("/twitch?error=denied")
            if user["id"] != link["twitch_id"]:
                raise web.HTTPFound("/dashboard?twitch&reward=wrongaccount")
            self.db.reward_connect(s["discord_id"], user["id"], tok["access_token"], tok.get("refresh_token"))
            done = "/dashboard?twitch&reward=allowed"
            if kind == "srreward":                 # came from the Song requests card: make the song redeem
                sr = self.db.songreward_get(s["discord_id"])
                if not sr or not sr["reward_id"]:
                    try:
                        await self.bot.rewards.song_create(s["discord_id"])
                        done = "/dashboard?twitch&reward=srcreated"
                    except RewardError as ex:
                        self.db.songreward_set(s["discord_id"], last_error=str(ex))
                    except aiohttp.ClientError:
                        self.db.songreward_set(s["discord_id"], last_error="Couldn't reach Twitch. Try creating the redeem again.")
            elif not self.db.reward_get(s["discord_id"])["reward_id"]:
                try:
                    await self.bot.rewards.create(s["discord_id"])
                    done = "/dashboard?twitch&reward=created"
                except RewardError as ex:
                    self.db.reward_set(s["discord_id"], last_error=str(ex))
                except aiohttp.ClientError:
                    self.db.reward_set(s["discord_id"], last_error="Couldn't reach Twitch. Try creating the redeem again.")
        elif kind == "mod":
            if self.db.is_banned("twitch", user["id"]):
                raise web.HTTPFound("/dashboard?moderror=banned")
            self.db.mod_access_save(s["discord_id"], user["id"], user["login"], [c["broadcaster_id"] for c in modded])
            n = len(self.db.modded_links(s["discord_id"]))
            log.info("Mod access verified for %s (%s): %d LumenBot channels", s["discord_id"], user["login"], n)
            done = f"/dashboard?modverified={n}"
        else:
            if self.db.is_banned("twitch", user["id"]):
                raise web.HTTPFound("/twitch?error=banned")
            self.db.twitch_connect(s["discord_id"], user["id"], user["login"])
            accs = self.db.lol_accounts_of(s["discord_id"])
            link = self.db.twitch_get(s["discord_id"])
            if len(accs) == 1 and not link["puuid"]:
                self.db.twitch_set_account(s["discord_id"], accs[0])
            await self.bot.sync_twitch()
            done = "/twitch?connected=1"
        resp = redirect(done)
        resp.del_cookie(TWITCH_STATE_COOKIE)
        return resp

    async def api_twitch(self, request):
        s = self.session(request)
        auth, chat = self.bot.twitch_auth, self.bot.twitch
        b = auth.bot if auth else None
        data = {
            "signed_in": bool(s), "ready": bool(auth and auth.configured and b),
            "configured": bool(auth and auth.configured),
            "bot_login": b["login"] if b else None, "bot_status": chat.status if chat else "off",
        }
        if s:
            link = self.db.twitch_get(s["discord_id"])
            data["link"] = None if not link else {
                "login": link["twitch_login"], "enabled": bool(link["enabled"]), "results": bool(link["results"]), "lobby": bool(link["lobby"]), "puuid": link["puuid"],
                "account": f"{link['riot_name']}#{link['riot_tag']}" if link["puuid"] else None,
                "joined": bool(chat and link["twitch_login"] in chat.joined)}
            acc = self.db.mod_access_get(s["discord_id"])
            data["modded"] = [{"login": r["twitch_login"]} for r in self.db.modded_links(s["discord_id"])]
            data["mod_check"] = None if not acc else {
                "login": acc["twitch_login"], "expired": time.time() - acc["verified_at"] > self.db.MOD_VERIFY_TTL}
            data["accounts"] = [{"puuid": a["puuid"], "name": f"{a['riot_name']}#{a['riot_tag']}",
                                 "region": a["region"]} for a in self.db.lol_accounts_of(s["discord_id"])]
        return web.json_response(data)

    async def api_twitch_update(self, request):
        self.require_csrf(request)
        s = self.require_session(request)
        if not self.db.twitch_get(s["discord_id"]):
            return web.json_response({"error": "Connect your Twitch channel first."}, status=400)
        body = await request.json()
        action = body.get("action")
        if action == "account":
            acc = next((a for a in self.db.lol_accounts_of(s["discord_id"]) if a["puuid"] == body.get("puuid")), None)
            if not acc:
                return web.json_response({"error": "Link that League account first."}, status=400)
            self.db.twitch_set_account(s["discord_id"], acc)
        elif action == "lobby":
            self.db.twitch_set_lobby(s["discord_id"], bool(body.get("enabled")))
        elif action == "results":
            self.db.twitch_set_results(s["discord_id"], bool(body.get("enabled")))
        elif action == "enable":
            if body.get("enabled") and self.db.twitch_blocked(self.db.twitch_get(s["discord_id"])):
                return web.json_response({"error": "This channel has been blocked from LumenBot."}, status=403)
            self.db.twitch_set_enabled(s["discord_id"], bool(body.get("enabled")))
        elif action == "unlink":
            try:
                await self.bot.rewards.disconnect(s["discord_id"])
            except Exception:
                log.exception("Removing the channel-points redeem failed")
            self._forget_files(self.db.user_sound_delete(s["discord_id"]))
            self.bot.songs.hub.kick(s["discord_id"])
            self.db.twitch_unlink(s["discord_id"])
        else:
            return web.json_response({"error": "Unknown action."}, status=400)
        await self.bot.sync_twitch()
        return web.json_response({"ok": True})

    # ---------------- Twitch chat customisation (dashboard) ----------------
    def _tw_link(self, request, channel: str | None = None):
        """(session, the channel's link, 'owner' | 'mod'). A channel other than your own needs verified mod access."""
        s = self.require_session(request)
        link = self.db.twitch_get(s["discord_id"])
        channel = (channel or "").lower().lstrip("#")
        if channel and not (link and link["twitch_login"] == channel):
            link = next((r for r in self.db.modded_links(s["discord_id"]) if r["twitch_login"] == channel), None)
            if not link:
                raise web.HTTPForbidden(text='{"error":"You can’t manage that channel. Verify your mod status with Twitch again."}',
                                        content_type="application/json")
            return s, link, "mod"
        if not link:
            raise web.HTTPNotFound(text='{"error":"Connect your Twitch channel first."}', content_type="application/json")
        return s, link, "owner"

    async def api_twitch_custom(self, request):
        from twitch_cmds import BUILTINS
        from sounds import channel_sounds, sound_list
        s, link, role = self._tw_link(request, request.query.get("channel"))
        if role == "owner":
            await self._reward_refresh(link["discord_id"])
        off = self.db.twitch_disabled(link)
        owner = link["discord_id"]
        chat = self.bot.twitch
        return web.json_response({
            "channel": link["twitch_login"], "enabled": bool(link["enabled"]), "results": bool(link["results"]),
            "account": f"{link['riot_name']}#{link['riot_tag']}" if link["puuid"] else None,
            "joined": bool(chat and link["twitch_login"] in chat.joined), "bot_login": (self.bot.twitch_auth.bot or {}).get("login") if self.bot.twitch_auth else None,
            "role": role, "mods_manage": bool(link["mods_manage"]),
            "sections": {**{k: k not in self.db.twitch_sections_off(link) for k in self.db.SECTIONS},
                         "sounds": not (self.db.sound_get(owner) and not self.db.sound_get(owner)["enabled"]),
                         "songs": bool(self.bot.songs.settings(owner)["enabled"])},
            "builtins": [{"key": k, "desc": d, "on": k not in off} for k, d in BUILTINS],
            "commands": [{"id": c["id"], "name": c["name"], "response": c["response"], "cooldown": c["cooldown"],
                          "enabled": bool(c["enabled"]), "uses": c["uses"]} for c in self.db.twitch_customs(owner)],
            "timers": [{"id": t["id"], "message": t["message"], "every": t["every_min"], "min_lines": t["min_lines"],
                        "enabled": bool(t["enabled"]), "last_sent": t["last_sent"]} for t in self.db.twitch_timers(owner)],
            "limits": TW_LIMITS,
            "sound": dict(self._sound_view(link, role), sounds=await sound_list(channel_sounds(self.db, owner)),
                          library=await self._sound_library(owner)),
        })

    async def api_twitch_sound_file(self, request):
        """A sound file, so the streamer or a mod can preview it in the browser."""
        from sounds import USER_DIR, channel_sounds, sound_files
        _, link, _ = self._tw_link(request, request.query.get("channel"))
        uid, q = link["discord_id"], request.query
        path = None
        if q.get("n", "").isdigit():                 # the channel's numbered list
            files = channel_sounds(self.db, uid)
            if 1 <= int(q["n"]) <= len(files):
                path = files[int(q["n"]) - 1]["path"]
        elif q.get("d", "").isdigit():               # a default sound, also when it's switched off
            files = sound_files()
            if 1 <= int(q["d"]) <= len(files):
                path = files[int(q["d"]) - 1]
        elif q.get("u", "").isdigit():               # one of the channel's uploads
            row = self.db.user_sound_get(uid, int(q["u"]))
            path = USER_DIR / row["file"] if row else None
        if not path or not path.is_file():
            raise web.HTTPNotFound()
        resp = web.FileResponse(path)
        resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    async def _sound_library(self, uid):
        """Default sounds with on/off, and the channel's own uploads, for the dashboard."""
        from sounds import MAX_USER_SOUNDS, sound_files, sound_label, sound_length
        cfg = self.db.sound_get(uid)
        off = set(json.loads(cfg["defaults_off"])) if cfg and cfg["defaults_off"] else set()
        return {
            "defaults": [{"d": i, "file": p.name, "name": sound_label(p), "on": p.name not in off,
                          "seconds": await sound_length(p)} for i, p in enumerate(sound_files(), 1)],
            "own": [{"id": r["id"], "name": r["name"], "seconds": r["seconds"]} for r in self.db.user_sounds(uid)],
            "max_own": MAX_USER_SOUNDS,
        }

    async def api_twitch_sound_upload(self, request):
        """A streamer (or their mod) uploads a sound for their channel. Duplicates are caught by fingerprint:
        a default sound is switched on instead, a sound the channel already has is refused, and a sound another
        channel uploaded is reused rather than stored twice."""
        import tempfile
        import chatfilter
        from sounds import (MAX_UPLOAD, MAX_USER_SOUNDS, USER_DIR, SoundError, channel_sounds, default_hashes,
                            file_hash, import_sound)
        self.require_csrf(request)
        s, link, role = self._tw_link(request, request.query.get("channel"))
        uid = link["discord_id"]
        err = lambda m, st=400: web.json_response({"error": m}, status=st)
        if len(self.db.user_sounds(uid)) >= MAX_USER_SOUNDS:
            return err(f"A channel can have up to {MAX_USER_SOUNDS} of its own sounds. Delete one first.")
        if time.time() - self._tw_test.get(("upload", uid), 0) < 5:
            return err("Give it a few seconds before uploading another.", 429)
        self._tw_test[("upload", uid)] = time.time()
        if not request.content_type.startswith("multipart/"):
            return err("Pick a sound file.")
        USER_DIR.mkdir(parents=True, exist_ok=True)
        fd, tmpname = tempfile.mkstemp(dir=USER_DIR, prefix="up-", suffix=".tmp")
        tmp, out = Path(tmpname), USER_DIR / f"enc-{secrets.token_hex(8)}.mp3"
        try:
            name, orig, size = "", "", 0
            with os.fdopen(fd, "wb") as f:
                reader = await request.multipart()
                while (part := await reader.next()) is not None:
                    if part.name == "name":
                        name = (await part.read_chunk(400)).decode("utf-8", "ignore")
                    elif part.name == "file":
                        orig = part.filename or ""
                        while chunk := await part.read_chunk(65536):
                            size += len(chunk)
                            if size > MAX_UPLOAD:
                                return err("That file is too big. Sounds can be up to 3 MB.", 413)
                            f.write(chunk)
            if not size:
                return err("Pick a sound file.")
            name = " ".join((name.strip() or re.sub(r"[_\-]+", " ", Path(orig).stem)).split())[:40] or "my sound"
            if chatfilter.mask(name) != name:
                return err("That name isn't allowed.")
            src = await asyncio.to_thread(file_hash, tmp)

            def number_of(kind, key):
                return next((i for i, e in enumerate(channel_sounds(self.db, uid), 1) if e["kind"] == kind and e["key"] == key), None)
            dflt = (await asyncio.to_thread(default_hashes)).get(src)
            if dflt:                                   # one of the default sounds
                cfg = self.db.sound_get(uid)
                off = set(json.loads(cfg["defaults_off"])) if cfg and cfg["defaults_off"] else set()
                if dflt in off:
                    self.db.sound_defaults_off(uid, off - {dflt})
                    return web.json_response({"ok": True, "duplicate": True,
                                              "message": f"That's already a default sound, so it's been switched back on as #{number_of('default', dflt)}."})
                return err(f"That's already default sound #{number_of('default', dflt)}, so there's no need to upload it.")
            mine = next((r for r in self.db.user_sounds(uid) if r["src_hash"] == src), None)
            if mine:
                return err(f"You've already uploaded that sound (#{number_of('own', mine['id'])} {mine['name']}).")
            other = self.db.user_sound_by_hash(src_hash=src)
            if other and (USER_DIR / other["file"]).is_file():   # another channel has it: reuse the stored file
                sid = self.db.user_sound_add(uid, name, other["file"], src, other["seconds"], s["username"])
            else:
                seconds = await import_sound(tmp, out)
                stored = f"{(await asyncio.to_thread(file_hash, out))[:32]}.mp3"
                if any(r["file"] == stored for r in self.db.user_sounds(uid)):
                    return err("You've already uploaded that sound.")
                if (USER_DIR / stored).is_file():
                    out.unlink()
                else:
                    out.replace(USER_DIR / stored)
                sid = self.db.user_sound_add(uid, name, stored, src, seconds, s["username"])
        except SoundError as ex:
            return err(str(ex))
        finally:
            tmp.unlink(missing_ok=True)
            out.unlink(missing_ok=True)
        log.info("%s uploaded sound %r for #%s", s["discord_id"], name, link["twitch_login"])
        return web.json_response({"ok": True, "n": number_of("own", sid), "name": name})

    def _forget_files(self, files):
        from sounds import USER_DIR
        for f in files:
            (USER_DIR / f).unlink(missing_ok=True)

    def _sound_view(self, link, role):
        from twitch_cmds import SOUND_WHO
        from sounds import channel_sounds
        uid = link["discord_id"]
        cfg = self.db.sound_get(uid)
        view = {"who_options": SOUND_WHO, "count": len(channel_sounds(self.db, uid)), "who": "everyone", "cooldown": 120, "enabled": True,
                "obs": self.bot.overlay.connected(uid)}
        if cfg:
            view.update(who=cfg["who"], cooldown=cfg["cooldown"], enabled=bool(cfg["enabled"]))
        if role == "owner":                      # the link is a secret: only the streamer sees it
            view["url"] = f"/overlay/{self.db.sound_token(uid)}"
        r = self.db.reward_get(uid)
        view["reward"] = None if not r else {
            "allowed": bool(r["access_token"]), "made": bool(r["reward_id"]), "title": r["title"], "cost": r["cost"],
            "cooldown": r["cooldown"], "per_stream": r["per_stream"], "per_user": r["per_user"],
            "ask_number": bool(r["ask_number"]), "enabled": bool(r["enabled"]),
            "listening": bool(r["sub_id"]), "error": r["last_error"] if role == "owner" else None}
        return view

    # ---------------- song requests ----------------
    def _song_row(self, r, i=None):
        return {"id": r["id"], "n": i, "source": r["source"], "url": r["url"], "title": r["title"], "author": r["author"],
                "seconds": r["seconds"], "by": r["user_name"], "status": r["status"]}

    async def api_twitch_obs(self, request):
        """Is the channel live, and is its OBS overlay open? The dashboard asks every few seconds."""
        _, link, _ = self._tw_link(request, request.query.get("channel"))
        return web.json_response(self.bot.obs_watch.view(link["discord_id"]))

    async def api_twitch_songs(self, request):
        from songs import LIMITS, SONG_WHO
        s, link, role = self._tw_link(request, request.query.get("channel"))
        uid, songs = link["discord_id"], self.bot.songs
        st = songs.settings(uid)
        cur = self.db.song_current(uid)
        at, length = songs.position(uid, cur)
        data = {
            "settings": {k: st[k] for k in ("enabled", "who", "max_seconds", "per_user", "queue_max", "cooldown", "voteskip",
                                             "approval", "announce", "youtube", "soundcloud", "volume", "paused", "video", "card_clear",
                                             "spotify", "explicit")},
            "blocked": st["blocked_list"], "who_options": SONG_WHO, "limits": LIMITS,
            "connected": songs.hub.connected(uid),
            "spotify": self._spotify_view(uid, role),
            "redeem": self._song_redeem_view(uid, role),
            "now": dict(self._song_row(cur), at=at, length=length) if cur else None,
            "queue": [self._song_row(r, i) for i, r in enumerate(self.db.song_queue(uid), 1)],
            "history": [self._song_row(r) for r in self.db.song_history(uid)],
        }
        if role == "owner":
            data["url"] = f"/overlay/{self.db.sound_token(uid)}/songs"
        return web.json_response(data)

    def _song_redeem_view(self, uid, role):
        r, sr = self.db.reward_get(uid), self.db.songreward_get(uid)
        made = bool(sr and sr["reward_id"])
        if role != "owner":
            return {"made": made, "title": sr["title"], "cost": sr["cost"], "enabled": bool(sr["enabled"])} if made else None
        view = {"allowed": bool(r and r["access_token"]), "lost": bool(r and not r["access_token"]), "made": made,
                "listening": bool(sr and sr["sub_id"]), "error": sr["last_error"] if sr else None}
        for k in ("title", "cost", "cooldown", "per_stream", "per_user"):
            view[k] = sr[k] if sr else None
        view["enabled"] = bool(sr["enabled"]) if sr else True
        return view

    def _spotify_view(self, uid, role):
        sp = self.bot.spotify
        row = self.db.spotify_get(uid)
        view = {"configured": sp.configured, "connected": sp.connected(uid), "lost": bool(row and not row["access_token"])}
        if row and role == "owner":
            view.update(name=row["name"], premium=row["product"] == "premium")
        return view

    async def _song_action(self, uid, role, action, body, err, as_int):
        from songs import LIMITS, SONG_WHO
        songs = self.bot.songs
        sid = body.get("id")
        if action == "song_save":
            pick = lambda k, d: (lambda v: v if v in LIMITS[k] else d)(as_int(body.get(k), -1, 100000, d))
            words = body.get("blocked") or []
            if isinstance(words, str):
                words = re.split(r"[,\n]", words)
            words = sorted({" ".join(str(w).lower().split())[:40] for w in words if str(w).strip()})[:50]
            if not body.get("youtube") and not body.get("soundcloud") and not body.get("spotify"):
                return err("Allow at least one of YouTube, SoundCloud or Spotify.")
            self.db.song_settings_save(
                uid, who=body.get("who") if body.get("who") in SONG_WHO else "everyone",
                max_seconds=pick("max_seconds", 360), per_user=pick("per_user", 2), queue_max=pick("queue_max", 25),
                cooldown=pick("cooldown", 30), voteskip=pick("voteskip", 3), approval=int(bool(body.get("approval"))),
                announce=int(bool(body.get("announce"))), youtube=int(bool(body.get("youtube"))),
                soundcloud=int(bool(body.get("soundcloud"))), video=int(bool(body.get("video", True))), blocked=json.dumps(words),
                card_clear=as_int(body.get("card_clear"), 0, 100, 0), spotify=int(bool(body.get("spotify"))),
                explicit=int(bool(body.get("explicit", True))))
            songs.hub.send(uid, "video", {"video": int(bool(body.get("video", True))), "card_clear": as_int(body.get("card_clear"), 0, 100, 0)})
            await songs.advance(uid)
            asyncio.create_task(self.bot.rewards.song_refresh_prompt(uid))
        elif action == "song_spotify_disconnect":
            if role != "owner":
                return err("Only the streamer can disconnect Spotify.")
            cur = self.db.song_current(uid)
            if cur and cur["source"] == "spotify":
                await songs.skip(uid)
            self.db.spotify_remove(uid)
            asyncio.create_task(self.bot.rewards.song_refresh_prompt(uid))
        elif action == "song_video":
            self.db.song_settings_save(uid, video=int(bool(body.get("on"))))
            songs.hub.send(uid, "video", {"video": int(bool(body.get("on")))})
        elif action == "song_volume":
            v = as_int(body.get("volume"), 0, 100, 40)
            self.db.song_settings_save(uid, volume=v)
            songs.hub.send(uid, "volume", {"volume": v})
        elif action == "song_pause":
            await songs.set_paused(uid, bool(body.get("paused")))
        elif action == "song_skip":
            if not self.db.song_current(uid):
                return err("Nothing is playing.")
            await songs.skip(uid)
        elif action == "song_remove":
            row = self.db.song_get(uid, sid)
            if not row or row["status"] not in ("queued", "approval"):
                return err("That song isn't in the queue any more.")
            self.db.song_set_status(sid, "removed")
            songs.push_queue(uid)
        elif action == "song_approve":
            row = self.db.song_get(uid, sid)
            if not row or row["status"] != "approval":
                return err("That song isn't waiting for approval.")
            self.db.song_set_status(sid, "queued")
            await songs.advance(uid)
        elif action == "song_move":
            if body.get("where") not in ("up", "down", "top") or not self.db.song_move(uid, sid, body.get("where")):
                return err("That song isn't in the queue any more.")
            songs.push_queue(uid)
        elif action == "song_clear":
            self.db.song_clear(uid)
            songs.push_queue(uid)
        else:
            return err("Unknown action.")
        return web.json_response({"ok": True})

    async def songs_page(self, request):
        self._overlay_row(request)
        resp = self._private(web.FileResponse(WEB_DIR / "songs.html"))
        resp.headers["Referrer-Policy"] = "strict-origin"      # YouTube's player needs to know the site; the secret path is never sent
        return resp

    async def songs_events(self, request):
        row = self._overlay_row(request)
        uid, token = row["discord_id"], row["overlay_token"]
        hub = self.bot.songs.hub
        q = hub.subscribe(uid)
        if q is None:
            raise web.HTTPTooManyRequests(text="Too many song players are open for this channel.")
        resp = self._private(web.StreamResponse(headers={"Content-Type": "text/event-stream", "X-Accel-Buffering": "no",
                                                         "Content-Encoding": "identity"}))
        try:
            await resp.prepare(request)
            await resp.write(b"retry: 5000\nevent: hello\ndata: {}\n\n")
            asyncio.create_task(self.bot.songs.connected(uid))
            while True:
                try:
                    item = await asyncio.wait_for(q.get(), 25)
                except asyncio.TimeoutError:
                    if not self.db.sound_by_token(token):
                        await resp.write(b"event: bye\ndata: {}\n\n")
                        break
                    await resp.write(b": ping\n\n")
                    continue
                if item is None:
                    await resp.write(b"event: bye\ndata: {}\n\n")
                    break
                kind, data = item
                await resp.write(f"event: {kind}\ndata: {json.dumps(data)}\n\n".encode())
        except (ConnectionResetError, ConnectionError):
            pass
        finally:
            hub.unsubscribe(uid, q)
        return resp

    async def songs_report(self, request):
        row = self._overlay_row(request)
        try:
            body = json.loads((await request.content.read(2048)) or b"{}")
        except ValueError:
            raise web.HTTPBadRequest()
        if isinstance(body, dict) and body.get("kind") == "diag":
            log.info("Song player opened for %s: aac=%r opus=%r mp3=%r mse_aac=%r ua=%s", row["twitch_login"],
                     *(str(body.get(k, ""))[:20] for k in ("aac", "opus", "mp3", "mse_aac")), str(body.get("ua", ""))[:160])
            return self._private(web.Response(status=204))
        if not isinstance(body, dict) or body.get("kind") not in ("started", "ended", "error", "position") or type(body.get("id")) is not int:
            raise web.HTTPBadRequest()
        await self.bot.songs.report(row["discord_id"], body)
        return self._private(web.Response(status=204))

    async def _reward_refresh(self, uid):
        """Pick up changes made on Twitch (at most once a minute per streamer)."""
        if time.time() - self._tw_test.get(("reward", uid), 0) < 60:
            return
        self._tw_test[("reward", uid)] = time.time()
        try:
            await asyncio.wait_for(self.bot.rewards.check(uid), 5)
        except Exception as ex:
            log.info("Reward check for %s: %s", uid, ex)

    async def twitch_eventsub(self, request):
        """Twitch EventSub webhook: channel-points redemptions of LumenBot's redeem."""
        body = await request.read()
        try:
            status, text = await self.bot.rewards.webhook(request.headers, body)
        except (ValueError, KeyError):
            return web.Response(status=400)
        return web.Response(status=status, text=text or None, content_type="text/plain" if text else None)

    # ---------------- OBS overlay for !playsound (no sign-in: the secret link is the key) ----------------
    def _overlay_row(self, request):
        row = self.db.sound_by_token(request.match_info["token"])
        if not row:
            raise web.HTTPNotFound(text="This overlay link isn't valid. Copy the current one from the LumenBot dashboard.")
        return row

    @staticmethod
    def _private(resp, cache="no-store"):
        resp.headers["Cache-Control"] = cache
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Robots-Tag"] = "noindex"
        return resp

    async def overlay_page(self, request):
        self._overlay_row(request)
        return self._private(web.FileResponse(WEB_DIR / "overlay.html"))

    async def overlay_sound(self, request):
        from sounds import channel_sounds
        row = self._overlay_row(request)
        files = channel_sounds(self.db, row["discord_id"])
        n = request.match_info["n"]
        if not n.isdigit() or not 1 <= int(n) <= len(files):
            raise web.HTTPNotFound()
        return self._private(web.FileResponse(files[int(n) - 1]["path"]), "no-cache")

    async def overlay_events(self, request):
        """A live feed (server-sent events) the overlay page listens to; each !playsound arrives as a 'play' event."""
        row = self._overlay_row(request)
        uid, token = row["discord_id"], row["overlay_token"]
        q = self.bot.overlay.subscribe(uid)
        if q is None:
            raise web.HTTPTooManyRequests(text="Too many overlays are open for this channel.")
        resp = self._private(web.StreamResponse(headers={"Content-Type": "text/event-stream", "X-Accel-Buffering": "no",
                                                         "Content-Encoding": "identity"}))
        try:
            await resp.prepare(request)
            await resp.write(b"retry: 5000\nevent: hello\ndata: {}\n\n")
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), 25)
                except asyncio.TimeoutError:
                    if not self.db.sound_by_token(token):          # link replaced, unlinked or blocked
                        await resp.write(b"event: bye\ndata: {}\n\n")
                        break
                    await resp.write(b": ping\n\n")
                    continue
                if ev is None:
                    await resp.write(b"event: bye\ndata: {}\n\n")
                    break
                await resp.write(f"event: play\ndata: {json.dumps(ev)}\n\n".encode())
        except (ConnectionResetError, ConnectionError):
            pass
        finally:
            self.bot.overlay.unsubscribe(uid, q)
        return resp

    async def api_twitch_custom_update(self, request):
        from twitch_cmds import BUILTINS, RESERVED
        import chatfilter
        self.require_csrf(request)
        body = await request.json()
        s, link, role = self._tw_link(request, body.get("channel"))
        uid = link["discord_id"]                 # the streamer's settings, also when a mod edits them
        action = body.get("action")
        if role == "mod":
            log.info("Mod %s edited #%s: %s", s["discord_id"], link["twitch_login"], action)
        err = lambda m: web.json_response({"error": m}, status=400)

        def as_int(v, lo, hi, default):
            try:
                return max(lo, min(hi, int(v)))
            except (TypeError, ValueError):
                return default
        if action == "mods_manage":
            if role != "owner":
                return err("Only the streamer can change this.")
            self.db.twitch_set_mods_manage(uid, bool(body.get("enabled")))
        elif action == "section":                 # switch a whole dashboard section on or off
            key, on = body.get("key"), bool(body.get("on"))
            if key == "sounds":
                self.db.sound_set_enabled(uid, on)
            elif key == "songs":
                self.db.song_settings_save(uid, enabled=int(on))
                if on:
                    await self.bot.songs.advance(uid)
                else:
                    await self.bot.songs.skip(uid) if self.db.song_current(uid) else None
                    self.bot.songs.hub.send(uid, "idle")
            elif key in self.db.SECTIONS:
                self.db.twitch_set_section(uid, key, on)
            else:
                return err("Unknown section.")
        elif action == "builtin":
            keys = {k for k, _ in BUILTINS}
            off = self.db.twitch_disabled(link)
            key = body.get("key")
            if key not in keys:
                return err("Unknown command.")
            off.discard(key) if body.get("on") else off.add(key)
            self.db.twitch_set_disabled(uid, off)
        elif action == "cmd_save":
            name = str(body.get("name", "")).strip().lstrip("!").lower()
            resp = " ".join(str(body.get("response", "")).split())
            cid = body.get("id")
            problem = check_custom(self.db, uid, name, resp, cid)
            if problem:
                return err(problem)
            self.db.twitch_custom_save(uid, cid, name, resp, as_int(body.get("cooldown"), 3, 3600, 10),
                                       bool(body.get("enabled", True)))
        elif action == "cmd_toggle":
            c = next((c for c in self.db.twitch_customs(uid) if c["id"] == body.get("id")), None)
            if not c:
                return err("That command no longer exists.")
            self.db.twitch_custom_save(uid, c["id"], c["name"], c["response"], c["cooldown"], bool(body.get("enabled")))
        elif action == "cmd_delete":
            self.db.twitch_custom_delete(uid, body.get("id"))
        elif action in ("sound_play", "sound_test"):
            n = body.get("n") if action == "sound_play" else None
            if action == "sound_play" and (type(n) is not int):
                return err("Pick a sound.")
            cfg = self.db.sound_get(uid)
            if cfg and not cfg["enabled"]:
                return err("Sounds are switched off. Turn the section back on first.")
            if not self.bot.overlay.connected(uid):
                return err("Your OBS overlay isn't open. Add the overlay link to OBS first." if role == "owner"
                           else "The streamer's OBS overlay isn't open right now.")
            if time.time() - self._tw_test.get(("sound", uid), 0) < 2:
                return err("Give it a second.")
            self._tw_test[("sound", uid)] = time.time()
            ok, msg = self.bot.overlay.play(uid, n)
            return web.json_response({"ok": True, "played": msg}) if ok else err(msg)
        elif action == "sound_save":
            from twitch_cmds import SOUND_WHO
            who = body.get("who") if body.get("who") in SOUND_WHO else "everyone"
            self.db.sound_save(uid, who, as_int(body.get("cooldown"), 10, 3600, 120), bool(body.get("enabled", True)))
        elif action == "sound_default":            # switch one default sound (or all of them) on or off
            from sounds import sound_files
            names = {p.name for p in sound_files()}
            cfg = self.db.sound_get(uid)
            off = set(json.loads(cfg["defaults_off"])) if cfg and cfg["defaults_off"] else set()
            pick = names if body.get("all") else {body.get("file")} & names
            if not pick:
                return err("That sound no longer exists.")
            off = (off - pick) if body.get("on") else (off | pick)
            self.db.sound_defaults_off(uid, off & names)
        elif action == "usound_rename":
            name = " ".join(str(body.get("name", "")).split())[:40]
            if not name or chatfilter.mask(name) != name:
                return err("Pick another name.")
            if not self.db.user_sound_get(uid, body.get("id")):
                return err("That sound no longer exists.")
            self.db.user_sound_rename(uid, body.get("id"), name)
        elif action == "usound_delete":
            if not self.db.user_sound_get(uid, body.get("id")):
                return err("That sound no longer exists.")
            self._forget_files(self.db.user_sound_delete(uid, body.get("id")))
            if role == "mod":
                log.info("Mod %s deleted an uploaded sound on #%s", s["discord_id"], link["twitch_login"])
        elif action == "overlay_reset":
            if role != "owner":
                return err("Only the streamer can change this.")
            self.db.sound_token(uid, new=True)
            self.bot.overlay.kick(uid)
            self.bot.songs.hub.kick(uid)
        elif action.startswith("song_"):
            return await self._song_action(uid, role, action, body, err, as_int)
        elif action in ("songreward_save", "songreward_delete"):
            from rewards import COOLDOWNS, RewardError
            if role != "owner":
                return err("Only the streamer can change the channel-points redeem.")
            row = self.db.reward_get(uid)
            if not row or not row["access_token"]:
                return err("Allow LumenBot to manage your channel points first.")
            try:
                if action == "songreward_save":
                    title = " ".join(str(body.get("title", "")).split())
                    if not 1 <= len(title) <= 45:
                        return err("The redeem name needs 1 to 45 characters.")
                    if chatfilter.mask(title) != title:
                        return err("That name isn't allowed.")
                    cd = as_int(body.get("cooldown"), 0, 3600, 0)
                    o = {"title": title, "cost": as_int(body.get("cost"), 1, 1_000_000, 1000),
                         "cooldown": cd if cd in COOLDOWNS else 0, "per_stream": as_int(body.get("per_stream"), 0, 1000, 0),
                         "per_user": as_int(body.get("per_user"), 0, 100, 0), "enabled": bool(body.get("enabled", True))}
                    sr = self.db.songreward_get(uid)
                    if sr and sr["reward_id"]:
                        await self.bot.rewards.song_update(uid, o)
                    else:
                        await self.bot.rewards.song_create(uid, o)
                else:
                    await self.bot.rewards.song_delete(uid)
            except RewardError as ex:
                return err(str(ex))
            except aiohttp.ClientError:
                return err("Couldn't reach Twitch. Try again in a moment.")
        elif action in ("reward_save", "reward_delete", "reward_disconnect"):
            from rewards import COOLDOWNS, RewardError
            if role != "owner":
                return err("Only the streamer can change the channel-points redeem.")
            row = self.db.reward_get(uid)
            if not row or not row["access_token"]:
                return err("Allow LumenBot to manage your channel points first.")
            try:
                if action == "reward_save":
                    title = " ".join(str(body.get("title", "")).split())
                    if not 1 <= len(title) <= 45:
                        return err("The redeem name needs 1 to 45 characters.")
                    if chatfilter.mask(title) != title:
                        return err("That name isn't allowed.")
                    cd = as_int(body.get("cooldown"), 0, 3600, 30)
                    o = {"title": title, "cost": as_int(body.get("cost"), 1, 1_000_000, 500),
                         "cooldown": cd if cd in COOLDOWNS else 30, "ask_number": bool(body.get("ask_number", True)),
                         "per_stream": as_int(body.get("per_stream"), 0, 1000, 0),
                         "per_user": as_int(body.get("per_user"), 0, 100, 0), "enabled": bool(body.get("enabled", True))}
                    if row["reward_id"]:
                        await self.bot.rewards.update(uid, o)
                    else:
                        await self.bot.rewards.create(uid, o)
                elif action == "reward_delete":
                    await self.bot.rewards.delete(uid)
                else:
                    await self.bot.rewards.disconnect(uid)
            except RewardError as ex:
                return err(str(ex))
            except aiohttp.ClientError:
                return err("Couldn't reach Twitch. Try again in a moment.")
        elif action == "timer_save":
            msg = " ".join(str(body.get("message", "")).split())
            tid = body.get("id")
            problem = check_timer(self.db, uid, msg, tid)
            if problem:
                return err(problem)
            self.db.twitch_timer_save(uid, tid, msg, as_int(body.get("every"), TW_LIMITS["every_min"], TW_LIMITS["every_max"], 15),
                                      as_int(body.get("min_lines"), 0, 100, 5), bool(body.get("enabled", True)))
        elif action == "timer_toggle":
            t = self.db.twitch_timer_get(uid, body.get("id"))
            if not t:
                return err("That timed message no longer exists.")
            self.db.twitch_timer_save(uid, t["id"], t["message"], t["every_min"], t["min_lines"], bool(body.get("enabled")))
        elif action == "timer_delete":
            self.db.twitch_timer_delete(uid, body.get("id"))
        elif action == "timer_send":
            t = self.db.twitch_timer_get(uid, body.get("id"))
            chat = self.bot.twitch
            if not t:
                return err("That timed message no longer exists.")
            if "timers" in self.db.twitch_sections_off(link):
                return err("Timed messages are switched off. Turn the section back on first.")
            if not link["enabled"] or not chat or link["twitch_login"] not in chat.joined:
                return err("LumenBot isn't in your chat right now. Switch it on first.")
            last = self._tw_test.get(uid, 0)
            if time.time() - last < 10:
                return err("Give it a few seconds before sending another.")
            self._tw_test[uid] = time.time()
            await chat.say(link["twitch_login"], await self.bot.twitch_cmds.fill(t["message"], link))
            self.db.twitch_timer_sent(t["id"])
        else:
            return err("Unknown action.")
        return web.json_response({"ok": True})

    async def logout(self, request):
        token = request.cookies.get(COOKIE)
        if token:
            self.db.delete_session(token)
        resp = redirect("/")
        resp.del_cookie(COOKIE)
        return resp

    # ---------------- API ----------------
    def _avatar(self, s):
        if s.get("avatar"):
            return f"https://cdn.discordapp.com/avatars/{s['discord_id']}/{s['avatar']}.png?size=128"
        return f"https://cdn.discordapp.com/embed/avatars/{(s['discord_id'] >> 22) % 6}.png"

    @staticmethod
    def _guild_icon(g):
        return f"https://cdn.discordapp.com/icons/{g['id']}/{g['icon']}.png?size=128" if g.get("icon") else None

    async def api_me(self, request):
        s = self.require_session(request)
        guilds = [{"id": g["id"], "name": g["name"], "icon": self._guild_icon(g), "manage": g["manage"]}
                  for g in s["guilds"] if self.bot.get_guild(int(g["id"]))]
        return web.json_response({
            "user": {"id": str(s["discord_id"]), "name": s["username"], "avatar": self._avatar(s)},
            "guilds": guilds, "invite_url": self.invite_url(), "bot_servers": len(self.bot.guilds),
            "wallet": {k: v for k, v in self.db.wallet(s["discord_id"]).items()
                       if k in ("coins", "streak", "best_streak", "daily_solves", "daily_played", "practice_solves",
                                "today_done", "hints", "freezes")},
            "regions": {"lol": list(PLATFORM_TO_REGION), "val": VAL_REGIONS},
        })

    def _account_view(self, game, acc):
        a = self.bot.assets
        rank = self.current_rank(game, acc["puuid"])
        since = int(time.time()) - 7 * 86400
        rows = [row(r) for r in self.db.matches(game, acc["puuid"], limit=60)]
        week = [r for r in rows if r["played_at"] >= since]
        wins = sum(1 for r in week if r["win"] == 1)
        losses = sum(1 for r in week if r["win"] == 0)
        k, d, s = (sum(r[x] for r in week) for x in ("kills", "deaths", "assists"))
        net = sum(r["delta"] for r in week if r["ranked"] and r["delta"] is not None)
        return {
            "game": game, "game_name": GAME_NAMES[game], "unit": UNIT[game],
            "name": acc["riot_name"], "tag": acc["riot_tag"], "region": acc["region"],
            "rank": rank or "Unranked", "rank_icon": a.rank_icon(game, rank),
            "week": {"games": len(week), "wins": wins, "losses": losses,
                     "winrate": round(100 * wins / max(wins + losses, 1)), "kda": kda(k, d, s) if week else "—",
                     "net": net},
            "recent": [{
                "win": r["win"], "champion": a.pick_name(game, r["champion"]),
                "icon": a.pick_icon(game, r["champion"]), "k": r["kills"], "d": r["deaths"], "a": r["assists"],
                "queue": r["queue"], "delta": r["delta"] if r["ranked"] else None,
                "played_at": r["played_at"], "map": (r["extra"] or {}).get("map"),
            } for r in rows[:8]],
        }

    def _leaderboard(self, guild_id: int, game: str, me: int):
        since = int(time.time()) - 7 * 86400
        board = []
        for acc in self.db.guild_accounts(guild_id, game):
            rows = [r for r in self.db.matches(game, acc["puuid"], since=since) if r["ranked"]]
            rank = self.current_rank(game, acc["puuid"])
            k, d, a = (sum(r[x] for r in rows) for x in ("kills", "deaths", "assists"))
            board.append({
                "name": acc["riot_name"], "tag": acc["riot_tag"], "me": acc["discord_id"] == me,
                "net": sum(r["delta"] for r in rows if r["delta"] is not None), "games": len(rows),
                "wins": sum(1 for r in rows if r["win"] == 1), "kda": kda(k, d, a) if rows else "—",
                "rank": rank or "Unranked", "rank_icon": self.bot.assets.rank_icon(game, rank),
            })
        board.sort(key=lambda b: (b["games"] > 0, b["net"]), reverse=True)
        return board

    async def _member_name(self, live, uid: int) -> str | None:
        """Discord display name for a linked member (cached 10 min; no member intent needed)."""
        key = (live.id, uid)
        hit = self._names.get(key)
        if hit and time.time() - hit[1] < 600:
            return hit[0]
        m = live.get_member(uid)
        if m is None:
            try:
                m = await live.fetch_member(uid)
            except Exception:
                m = None
        name = m.display_name if m else None
        self._names[key] = (name, time.time())
        return name

    async def _members(self, live):
        out = []
        for uid, accs in self.db.guild_members(live.id).items():
            out.append({"id": str(uid), "name": await self._member_name(live, uid),
                        "riot": [{"game": g, "id": rid} for g, rid in accs]})
        return out

    async def api_guild(self, request):
        s = self.require_session(request)
        g, live = self.guild_for(s, request.match_info["gid"])
        gid, uid = int(g["id"]), s["discord_id"]
        accounts, linked, known = {}, {}, {}
        for game in ("lol", "val"):
            acc = self.db.get_account(gid, uid, game)
            accounts[game] = self._account_view(game, acc) if acc else None
            linked[game] = [{"name": r["riot_name"], "tag": r["riot_tag"], "region": r["region"], "puuid": r["puuid"],
                             "main": bool(r["main"]), "rank": self.current_rank(game, r["puuid"]) or "Unranked"}
                            for r in self.db.game_accounts(gid, uid, game)]
            here = {a["puuid"] for a in linked[game]}
            known[game] = [{"name": r["riot_name"], "tag": r["riot_tag"], "region": r["region"], "puuid": r["puuid"]}
                           for r in self.db.known_accounts(uid, game) if r["puuid"] not in here]
        channel_id = self.db.get_channel(gid)
        ch = live.get_channel(channel_id) if channel_id else None
        data = {
            "guild": {"id": g["id"], "name": live.name, "icon": self._guild_icon(g), "manage": g["manage"],
                      "members": live.member_count},
            "channel": {"id": str(ch.id), "name": ch.name} if ch else None,
            "accounts": accounts,
            "linked": linked,
            "known": known,
            "max_accounts": self.db.MAX_ACCOUNTS,
            "leaderboard": {game: self._leaderboard(gid, game, uid) for game in ("lol", "val")},
            "featured": str(self.db.get_featured(gid)) if self.db.get_featured(gid) else None,
            "modes": self.db.get_modes(gid),
            "mode_options": {game: [{"key": k, "name": n} for k, n in opts] for game, opts in MODES.items()},
            "members": await self._members(live),
            "coins": [{"name": r["name"], "title": title_text(r.get("title")), "coins": r["coins"],
                       "streak": r["streak"], "me": r["discord_id"] == uid} for r in self.db.top_coins(gid)],
            "coins_global": [{"name": r["name"], "title": title_text(r.get("title")), "coins": r["coins"], "streak": r["streak"],
                              "me": r["discord_id"] == uid} for r in self.db.top_coins_global()],
            "guessers": [{"name": r["name"], "title": title_text(r.get("title")), "solves": r["daily_solves"] + r["practice_solves"],
                          "daily": r["daily_solves"], "practice": r["practice_solves"],
                          "daily_played": r["daily_played"], "streak": r["streak"], "me": r["discord_id"] == uid}
                         for r in self.db.top_guessers(gid)],
        }
        if g["manage"]:
            me = live.me
            data["channels"] = [{"id": str(c.id), "name": c.name, "category": c.category.name if c.category else ""}
                                for c in live.text_channels
                                if c.permissions_for(me).send_messages and c.permissions_for(me).embed_links]
        return web.json_response(data)

    async def api_link(self, request):
        self.require_csrf(request)
        s = self.require_session(request)
        g, _ = self.guild_for(s, request.match_info["gid"])
        uid = s["discord_id"]
        if time.time() - self._cooldown.get(uid, 0) < 5:
            return web.json_response({"error": "Slow down a little and try again."}, status=429)
        self._cooldown[uid] = time.time()
        body = await request.json()
        game = body.get("game")
        if game not in ("lol", "val"):
            return web.json_response({"error": "Unknown game."}, status=400)
        try:
            if body.get("puuid") and self.link_known:   # one click: an account already linked in another server
                r = await self.link_known(int(g["id"]), uid, game, str(body["puuid"])[:100])
                return web.json_response({"ok": True, "imported": r["imported"], "reused": True})
            if game == "lol":                    # League: the profile-icon check comes first
                v = await self.start_link_check(int(g["id"]), uid, str(body.get("riot_id", ""))[:40],
                                                body.get("region") or None)
                if v.get("linked"):              # already verified in another server
                    return web.json_response({"ok": True, "imported": v["imported"], "reused": True})
                return web.json_response({"ok": True, "verify": v})
            r = await self.link_account(int(g["id"]), uid, game, str(body.get("riot_id", ""))[:40],
                                        body.get("region") or None)
        except self.LinkError as ex:
            return web.json_response({"error": str(ex)}, status=400)
        return web.json_response({"ok": True, "imported": r["imported"]})

    async def api_link_verify(self, request):
        self.require_csrf(request)
        s = self.require_session(request)
        g, _ = self.guild_for(s, request.match_info["gid"])
        uid = s["discord_id"]
        if time.time() - self._cooldown.get(("verify", uid), 0) < 3:
            return web.json_response({"error": "Give it a few seconds and try again."}, status=429)
        self._cooldown[("verify", uid)] = time.time()
        try:
            r = await self.finish_link_check(int(g["id"]), uid)
        except self.LinkError as ex:
            return web.json_response({"error": str(ex)}, status=400)
        return web.json_response({"ok": True, "imported": r["imported"], "name": r["name"], "tag": r["tag"]})

    async def api_unlink(self, request):
        self.require_csrf(request)
        s = self.require_session(request)
        g, _ = self.guild_for(s, request.match_info["gid"])
        body = await request.json()
        game, puuid = body.get("game"), body.get("puuid") or None
        if game not in ("lol", "val"):
            return web.json_response({"error": "Unknown game."}, status=400)
        if puuid and not self.db.get_account(int(g["id"]), s["discord_id"], game, pick=str(puuid)):
            return web.json_response({"error": "That account isn't linked here."}, status=400)
        self.db.unlink(int(g["id"]), s["discord_id"], game, str(puuid) if puuid else None)
        return web.json_response({"ok": True})

    async def api_main(self, request):
        self.require_csrf(request)
        s = self.require_session(request)
        g, _ = self.guild_for(s, request.match_info["gid"])
        body = await request.json()
        if body.get("game") not in ("lol", "val") or not self.db.set_main(int(g["id"]), s["discord_id"], body["game"],
                                                                          str(body.get("puuid") or "")):
            return web.json_response({"error": "That account isn't linked here."}, status=400)
        return web.json_response({"ok": True})

    async def api_channel(self, request):
        self.require_csrf(request)
        s = self.require_session(request)
        g, live = self.guild_for(s, request.match_info["gid"])
        if not g["manage"]:
            return web.json_response({"error": "You need Manage Server permission."}, status=403)
        cid = str((await request.json()).get("channel_id", ""))
        ch = live.get_channel(int(cid)) if cid.isdigit() else None
        if ch is None or ch not in live.text_channels:
            return web.json_response({"error": "Channel not found."}, status=400)
        self.db.set_channel(live.id, ch.id)
        return web.json_response({"ok": True, "channel": {"id": str(ch.id), "name": ch.name}})

    async def api_featured(self, request):
        self.require_csrf(request)
        s = self.require_session(request)
        g, live = self.guild_for(s, request.match_info["gid"])
        if not g["manage"]:
            return web.json_response({"error": "You need Manage Server permission."}, status=403)
        uid = str((await request.json()).get("user_id") or "")
        if not uid:
            self.db.set_featured(live.id, None)
            return web.json_response({"ok": True, "featured": None})
        if not uid.isdigit() or int(uid) not in self.db.guild_members(live.id):
            return web.json_response({"error": "That person hasn't linked an account in this server."}, status=400)
        self.db.set_featured(live.id, int(uid))
        return web.json_response({"ok": True, "featured": uid})

    async def api_modes(self, request):
        self.require_csrf(request)
        s = self.require_session(request)
        g, live = self.guild_for(s, request.match_info["gid"])
        if not g["manage"]:
            return web.json_response({"error": "You need Manage Server permission."}, status=403)
        body = await request.json()
        game = body.get("game")
        if game not in MODES or not isinstance(body.get("modes"), list):
            return web.json_response({"error": "Unknown game."}, status=400)
        modes = self.db.set_modes(live.id, game, [str(k) for k in body["modes"]])
        return web.json_response({"ok": True, "modes": modes})

    # ---------------- app ----------------
    def app(self) -> web.Application:
        @web.middleware
        async def headers(request, handler):
            resp = await handler(request)
            resp.headers.setdefault("X-Content-Type-Options", "nosniff")
            resp.headers.setdefault("Referrer-Policy", "same-origin")
            resp.headers.setdefault("X-Frame-Options", "DENY")
            return resp

        app = web.Application(middlewares=[headers], client_max_size=64 * 1024)
        app.add_routes([
            web.get("/", self.index), web.get("/signup", self.signup), web.get("/dashboard", self.dashboard),
            web.get("/terms", self.terms), web.get("/privacy", self.privacy),
            web.get("/login", self.login), web.get("/auth/callback", self.callback), web.get("/logout", self.logout),
            web.get("/api/config", self.config), web.get("/api/me", self.api_me),
            web.get("/api/stats", self.api_stats),
            web.get("/twitch", self.twitch_page), web.get("/twitch/connect", self.twitch_connect),
            web.get("/twitch/bot-login", self.twitch_bot_login), web.get("/twitch/mod", self.twitch_mod_login), web.get("/twitch/callback", self.twitch_callback),
            web.get("/twitch/rewards", self.twitch_rewards_login),
            web.get("/spotify/connect", self.spotify_login), web.get("/spotify/callback", self.spotify_callback), web.post("/twitch/eventsub", self.twitch_eventsub),
            web.get("/api/twitch", self.api_twitch), web.post("/api/twitch", self.api_twitch_update),
            web.get("/api/twitch/custom", self.api_twitch_custom),
            web.get("/api/twitch/sound-file", self.api_twitch_sound_file), web.post("/api/twitch/custom", self.api_twitch_custom_update),
            web.post("/api/twitch/sound-upload", self.api_twitch_sound_upload),
            web.get("/overlay/{token}", self.overlay_page), web.get("/overlay/{token}/events", self.overlay_events),
            web.get("/overlay/{token}/sound/{n}", self.overlay_sound),
            web.get("/overlay/{token}/songs", self.songs_page), web.get("/overlay/{token}/songs/events", self.songs_events),
            web.post("/overlay/{token}/songs/report", self.songs_report), web.get("/api/twitch/songs", self.api_twitch_songs), web.get("/api/twitch/obs", self.api_twitch_obs),
            web.get("/api/guild/{gid}", self.api_guild),
            web.post("/api/guild/{gid}/link", self.api_link),
            web.post("/api/guild/{gid}/link/verify", self.api_link_verify),
            web.post("/api/guild/{gid}/unlink", self.api_unlink),
            web.post("/api/guild/{gid}/main", self.api_main),
            web.post("/api/guild/{gid}/channel", self.api_channel),
            web.post("/api/guild/{gid}/featured", self.api_featured),
            web.post("/api/guild/{gid}/modes", self.api_modes),
        ])
        app.router.add_static("/static/", WEB_DIR / "static")
        return app


async def start_web(bot, **deps) -> web.AppRunner:
    runner = web.AppRunner(Web(bot, **deps).app(), access_log=None)
    await runner.setup()
    port = int(os.getenv("WEB_PORT", "8787"))
    await web.TCPSite(runner, "127.0.0.1", port).start()
    log.info("Website running on 127.0.0.1:%d", port)
    return runner

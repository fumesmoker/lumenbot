"""LumenBot admin site: a private control panel on its own port (Caddy serves it on admin.<domain>).

Login: ADMIN_USER + ADMIN_PASS_HASH from .env (scrypt hash, made by set_admin_password.py; the password
itself is never stored). Failed logins are rate-limited per IP and overall. Sessions live in memory,
so a restart logs you out.
"""
import base64
import hashlib
import hmac
import logging
import os
import secrets
import time
from pathlib import Path

import discord
from aiohttp import web

import chatfilter

log = logging.getLogger("lumenbot.admin")
HERE = Path(__file__).parent
COOKIE = "lb_admin"
SESSION_TTL = 12 * 3600
MAX_FAILS_IP, MAX_FAILS_ALL, FAIL_WINDOW = 5, 30, 15 * 60


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(h).decode()


def check_password(password: str, stored: str) -> bool:
    try:
        algo, salt_b64, hash_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        h = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(h, base64.b64decode(hash_b64))
    except (ValueError, TypeError):
        return False


class Admin:
    def __init__(self, bot):
        self.bot, self.db = bot, bot.db
        self.user = os.getenv("ADMIN_USER", "")
        self.pw_hash = os.getenv("ADMIN_PASS_HASH", "")
        self.sessions: dict[str, float] = {}
        self.fails: list[tuple[float, str]] = []

    # ---------- auth ----------
    @staticmethod
    def ip(request) -> str:
        fwd = request.headers.get("X-Forwarded-For", "")
        return fwd.split(",")[0].strip() or (request.remote or "?")

    def signed_in(self, request) -> bool:
        tok = request.cookies.get(COOKIE)
        exp = self.sessions.get(tok or "")
        if exp and exp > time.time():
            return True
        self.sessions.pop(tok or "", None)
        return False

    def need(self, request, post=False):
        if not self.signed_in(request):
            raise web.HTTPUnauthorized(text='{"error":"Please sign in."}', content_type="application/json")
        if post and request.headers.get("X-LumenBot-Admin") != "1":
            raise web.HTTPForbidden(text='{"error":"Bad request."}', content_type="application/json")

    async def login(self, request):
        if request.headers.get("X-LumenBot-Admin") != "1":
            raise web.HTTPForbidden()
        now, ip = time.time(), self.ip(request)
        self.fails = [(t, i) for t, i in self.fails if now - t < FAIL_WINDOW]
        if sum(1 for _, i in self.fails if i == ip) >= MAX_FAILS_IP or len(self.fails) >= MAX_FAILS_ALL:
            return web.json_response({"error": "Too many attempts. Try again in 15 minutes."}, status=429)
        body = await request.json()
        user, pw = str(body.get("username", "")), str(body.get("password", ""))
        ok = bool(self.user and self.pw_hash) and hmac.compare_digest(user.lower(), self.user.lower()) \
            and check_password(pw, self.pw_hash)
        if not ok:
            self.fails.append((now, ip))
            log.warning("Failed admin login from %s", ip)
            return web.json_response({"error": "Wrong username or password."}, status=401)
        tok = secrets.token_urlsafe(32)
        self.sessions = {t: e for t, e in self.sessions.items() if e > now}
        self.sessions[tok] = now + SESSION_TTL
        self.db.admin_log("login", None, f"from {ip}")
        resp = web.json_response({"ok": True})
        resp.set_cookie(COOKIE, tok, max_age=SESSION_TTL, httponly=True, secure=True, samesite="Strict", path="/")
        return resp

    async def logout(self, request):
        self.sessions.pop(request.cookies.get(COOKIE) or "", None)
        resp = web.json_response({"ok": True})
        resp.del_cookie(COOKIE, path="/")
        return resp

    async def page(self, request):
        return web.FileResponse(HERE / "web" / "admin.html")

    async def me(self, request):
        return web.json_response({"signed_in": self.signed_in(request), "configured": bool(self.user and self.pw_hash)})

    # ---------- data ----------
    def user_name(self, uid) -> str | None:
        u = self.bot.get_user(int(uid)) if str(uid).isdigit() else None
        return (u.global_name or u.name) if u else None

    async def overview(self, request):
        self.need(request)
        q = lambda sql, *a: self.db.conn.execute(sql, a).fetchone()[0]
        now = int(time.time())
        chat = self.bot.twitch
        links = self.db.conn.execute("SELECT twitch_login, enabled FROM twitch_links").fetchall()
        live = set()
        if self.bot.twitch_auth and links:
            try:
                live = await self.bot.twitch_auth.live_logins(l[0] for l in links)
            except Exception:
                pass
        return web.json_response({
            "bot": {"name": str(self.bot.user) if self.bot.user else "?", "latency_ms": round((self.bot.latency or 0) * 1000),
                    "uptime_s": int(time.time() - getattr(self.bot, "started_at", time.time())),
                    "twitch": chat.status if chat else "off", "twitch_bot": (self.bot.twitch_auth.bot or {}).get("login") if self.bot.twitch_auth else None},
            "servers": len(self.bot.guilds), "members": sum(g.member_count or 0 for g in self.bot.guilds),
            "users_linked": q("SELECT COUNT(DISTINCT discord_id) FROM accounts"),
            "accounts": {"lol": q("SELECT COUNT(DISTINCT puuid) FROM accounts WHERE game='lol'"),
                         "val": q("SELECT COUNT(DISTINCT puuid) FROM accounts WHERE game='val'")},
            "games": {"total": q("SELECT COUNT(*) FROM matches"), "day": q("SELECT COUNT(*) FROM matches WHERE played_at>?", now - 86400),
                      "week": q("SELECT COUNT(*) FROM matches WHERE played_at>?", now - 7 * 86400),
                      "lol": q("SELECT COUNT(*) FROM matches WHERE game='lol'"), "val": q("SELECT COUNT(*) FROM matches WHERE game='val'")},
            "twitch": {"channels": len(links), "enabled": sum(1 for l in links if l[1]),
                       "in_chat": len(chat.joined) if chat else 0, "live": len(live),
                       "custom": q("SELECT COUNT(*) FROM twitch_custom"), "timers": q("SELECT COUNT(*) FROM twitch_timers")},
            "games_mini": {"wallets": q("SELECT COUNT(*) FROM wallets"), "coins": q("SELECT COALESCE(SUM(coins),0) FROM wallets"),
                           "dailies_today": q("SELECT COUNT(*) FROM daily_plays WHERE day=?", time.strftime("%Y-%m-%d", time.gmtime()))},
            "bans": q("SELECT COUNT(*) FROM bans"),
            "web_sessions": q("SELECT COUNT(*) FROM web_sessions WHERE expires_at>?", now),
        })

    async def servers(self, request):
        self.need(request)
        rows = []
        for g in self.bot.guilds:
            cfg = self.db.get_channel(g.id)
            ch = self.bot.get_channel(cfg) if cfg else None
            rows.append({"id": str(g.id), "name": g.name, "icon": g.icon.url if g.icon else None,
                         "members": g.member_count or 0, "owner_id": str(g.owner_id), "owner": self.user_name(g.owner_id),
                         "joined": int(g.me.joined_at.timestamp()) if g.me and g.me.joined_at else None,
                         "channel": f"#{ch.name}" if ch else None,
                         "linked": self.db.conn.execute("SELECT COUNT(DISTINCT discord_id) FROM accounts WHERE guild_id=?", (g.id,)).fetchone()[0],
                         "banned": False})
        here = {r["id"] for r in rows}
        for b in self.db.bans():
            if b["kind"] == "guild" and b["target"] not in here:
                rows.append({"id": b["target"], "name": b["label"] or "(left)", "icon": None, "members": 0, "owner_id": None,
                             "owner": None, "joined": None, "channel": None, "linked": 0, "banned": True})
        for r in rows:
            r["banned"] = r["banned"] or self.db.is_banned("guild", r["id"])
        return web.json_response(sorted(rows, key=lambda r: (-r["members"], r["name"].lower())))

    async def channels(self, request):
        """Text channels in a server where LumenBot can post."""
        self.need(request)
        gid = request.match_info["gid"]
        g = self.bot.get_guild(int(gid)) if gid.isdigit() else None
        if not g:
            return web.json_response({"error": "LumenBot isn't in that server."}, status=404)
        posts = self.db.get_channel(g.id)
        out = []
        for c in g.text_channels:
            perms = c.permissions_for(g.me)
            if perms.view_channel and perms.send_messages:
                out.append({"id": str(c.id), "name": c.name, "category": c.category.name if c.category else "",
                            "embed": perms.embed_links, "posts": c.id == posts})
        return web.json_response({"channels": out})

    async def send_message(self, body: dict, target: str):
        """Post a message as LumenBot. Never pings anyone."""
        err = lambda m, s=400: web.json_response({"error": m}, status=s)
        gid = str(body.get("guild") or "")
        g = self.bot.get_guild(int(gid)) if gid.isdigit() else None
        ch = g.get_channel(int(target)) if g and target.isdigit() else None
        if not g or not isinstance(ch, discord.TextChannel):
            return err("Channel not found in that server.")
        perms = ch.permissions_for(g.me)
        if not (perms.view_channel and perms.send_messages):
            return err("LumenBot can't post in that channel.")
        text = str(body.get("text") or "").strip()
        title = str(body.get("title") or "").strip()[:256]
        as_embed = body.get("style") == "embed"
        if not text:
            return err("Write a message first.")
        if len(text) > (4000 if as_embed else 2000):
            return err(f"That's too long ({len(text)} characters; the limit is {4000 if as_embed else 2000}).")
        if as_embed and not perms.embed_links:
            return err("LumenBot doesn't have Embed Links in that channel. Send it as plain text instead.")
        try:
            if as_embed:
                msg = await ch.send(embed=discord.Embed(title=title or None, description=text, color=0xF1F1F1),
                                    allowed_mentions=discord.AllowedMentions.none())
            else:
                msg = await ch.send(text, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as ex:
            return err(f"Discord refused the message ({ex.status}).")
        preview = (title + ": " if title else "") + text
        self.db.admin_log("send_message", target, f"#{ch.name} in {g.name}: {preview[:300]}")
        return web.json_response({"ok": True, "url": msg.jump_url, "channel": ch.name})

    async def send_twitch(self, body: dict, login: str):
        """Post one chat message as the LumenBot Twitch account in a connected channel."""
        err = lambda m, s=400: web.json_response({"error": m}, status=s)
        login = login.lower().strip()
        chat = self.bot.twitch
        link = self.db.twitch_by_login(login)
        if not link:
            return err("That channel isn't connected to LumenBot.")
        if not chat or chat.status != "connected" or not chat.ws or chat.ws.closed:
            return err("The Twitch bot isn't connected right now.")
        if login not in chat.joined:
            return err("LumenBot isn't in that chat (the channel is paused, banned or switched off).")
        text = " ".join(str(body.get("text") or "").split())
        if not text:
            return err("Write a message first.")
        if len(text) > 480:
            return err(f"That's too long ({len(text)} characters; Twitch chat allows 480 here).")
        if text[0] in "/." and not text.lower().startswith("/me "):
            return err("Chat commands aren't allowed. Only /me is.")
        if not chatfilter.is_clean(text):
            return err("That has language LumenBot won't send (slurs or hateful words), so it wasn't sent.")
        chat.sent = type(chat.sent)(t for t in chat.sent if time.time() - t <= 30)
        if len(chat.sent) >= 18:
            return err("The bot has sent a lot of messages in the last 30 seconds. Try again shortly.")
        shown = text
        if text.lower().startswith("/me "):
            text = "\x01ACTION " + text[4:] + "\x01"   # how IRC sends a /me action
        await chat.say(login, text)
        self.db.admin_log("send_twitch", login, f"#{login}: {shown[:300]}")
        return web.json_response({"ok": True, "channel": login})

    async def twitch(self, request):
        self.need(request)
        chat = self.bot.twitch
        links = self.db.conn.execute("SELECT * FROM twitch_links ORDER BY linked_at DESC").fetchall()
        live = set()
        if self.bot.twitch_auth and links:
            try:
                live = await self.bot.twitch_auth.live_logins(l["twitch_login"] for l in links)
            except Exception:
                pass
        count = lambda t, uid: self.db.conn.execute(f"SELECT COUNT(*) FROM {t} WHERE discord_id=?", (uid,)).fetchone()[0]
        return web.json_response([{
            "discord_id": str(l["discord_id"]), "discord": self.user_name(l["discord_id"]), "login": l["twitch_login"],
            "twitch_id": l["twitch_id"], "account": f"{l['riot_name']}#{l['riot_tag']}" if l["puuid"] else None,
            "enabled": bool(l["enabled"]), "results": bool(l["results"]), "lobby": bool(l["lobby"]),
            "in_chat": bool(chat and l["twitch_login"] in chat.joined), "live": l["twitch_login"] in live,
            "custom": count("twitch_custom", l["discord_id"]), "timers": count("twitch_timers", l["discord_id"]),
            "banned": self.db.twitch_blocked(l), "linked_at": l["linked_at"]} for l in links])

    async def twitch_detail(self, request):
        self.need(request)
        uid = int(request.match_info["uid"])
        return web.json_response({
            "commands": [{"id": c["id"], "name": c["name"], "response": c["response"], "enabled": bool(c["enabled"]), "uses": c["uses"]}
                         for c in self.db.twitch_customs(uid)],
            "timers": [{"id": t["id"], "message": t["message"], "every": t["every_min"], "enabled": bool(t["enabled"])}
                       for t in self.db.twitch_timers(uid)]})

    async def users(self, request):
        self.need(request)
        ids = set()
        for sql in ("SELECT DISTINCT discord_id FROM accounts", "SELECT discord_id FROM wallets",
                    "SELECT discord_id FROM twitch_links", "SELECT target FROM bans WHERE kind='user'"):
            ids |= {str(r[0]) for r in self.db.conn.execute(sql)}
        out = []
        for uid in ids:
            if not uid.isdigit():
                continue
            accs = self.db.conn.execute("SELECT DISTINCT game, riot_name, riot_tag FROM accounts WHERE discord_id=?", (int(uid),)).fetchall()
            servers = self.db.conn.execute("SELECT COUNT(DISTINCT guild_id) FROM accounts WHERE discord_id=?", (int(uid),)).fetchone()[0]
            w = self.db.conn.execute("SELECT coins FROM wallets WHERE discord_id=?", (int(uid),)).fetchone()
            tw = self.db.conn.execute("SELECT twitch_login FROM twitch_links WHERE discord_id=?", (int(uid),)).fetchone()
            ban = self.db.conn.execute("SELECT label FROM bans WHERE kind='user' AND target=?", (uid,)).fetchone()
            out.append({"id": uid, "name": self.user_name(uid) or (ban["label"] if ban else None),
                        "accounts": [f"{'LoL' if a['game'] == 'lol' else 'VAL'} {a['riot_name']}#{a['riot_tag']}" for a in accs],
                        "servers": servers, "coins": w["coins"] if w else 0, "twitch": tw[0] if tw else None, "banned": bool(ban)})
        return web.json_response(sorted(out, key=lambda u: (not u["banned"], (u["name"] or "~").lower())))

    async def bans(self, request):
        self.need(request)
        return web.json_response([dict(b) for b in self.db.bans()])

    async def activity(self, request):
        self.need(request)
        return web.json_response([dict(r) for r in self.db.admin_log_list()])

    # ---------- actions ----------
    async def action(self, request):
        self.need(request, post=True)
        body = await request.json()
        act, target = body.get("action"), str(body.get("target") or "")
        reason = (str(body.get("reason") or "").strip() or None)
        label = str(body.get("label") or "")[:100] or None
        err = lambda m, s=400: web.json_response({"error": m}, status=s)
        if not target:
            return err("Missing target.")
        if act == "send_message":
            return await self.send_message(body, target)
        if act == "send_twitch":
            return await self.send_twitch(body, target)
        if act == "ban_guild":
            g = self.bot.get_guild(int(target)) if target.isdigit() else None
            self.db.ban("guild", target, label or (g.name if g else None), reason)
            if g:
                await g.leave()
        elif act == "leave_guild":
            g = self.bot.get_guild(int(target)) if target.isdigit() else None
            if not g:
                return err("LumenBot isn't in that server.")
            await g.leave()
        elif act in ("ban_user", "ban_twitch"):
            kind = "user" if act == "ban_user" else "twitch"
            if kind == "user" and not target.isdigit():
                return err("Bad user id.")
            self.db.ban(kind, target, label or (self.user_name(target) if kind == "user" else None), reason)
            await self.bot.sync_twitch()
        elif act in ("unban_guild", "unban_user", "unban_twitch"):
            self.db.unban(act.split("_", 1)[1], target)
        elif act in ("pause_twitch", "resume_twitch"):
            link = self.db.twitch_get(int(target)) if target.isdigit() else None
            if not link:
                return err("No Twitch channel for that user.")
            if act == "resume_twitch" and self.db.twitch_blocked(link):
                return err("This channel is banned. Unban it first.")
            self.db.twitch_set_enabled(int(target), act == "resume_twitch")
            await self.bot.sync_twitch()
        elif act in ("delete_custom", "delete_timer"):
            uid, _, item = target.partition(":")
            if not (uid.isdigit() and item.isdigit()):
                return err("Bad target.")
            (self.db.twitch_custom_delete if act == "delete_custom" else self.db.twitch_timer_delete)(int(uid), int(item))
        else:
            return err("Unknown action.")
        self.db.admin_log(act, target, "; ".join(x for x in (label, reason) if x) or None)
        return web.json_response({"ok": True})

    def app(self) -> web.Application:
        @web.middleware
        async def headers(request, handler):
            try:
                resp = await handler(request)
            except web.HTTPException as ex:
                resp = ex
            resp.headers.update({
                "X-Robots-Tag": "noindex, nofollow", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; img-src 'self' https: data:; style-src 'self' 'unsafe-inline'; "
                                           "script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'"})
            if isinstance(resp, web.HTTPException):
                raise resp
            return resp
        app = web.Application(middlewares=[headers], client_max_size=128 * 1024)
        app.add_routes([
            web.get("/", self.page), web.get("/api/me", self.me),
            web.post("/api/login", self.login), web.post("/api/logout", self.logout),
            web.get("/api/overview", self.overview), web.get("/api/servers", self.servers),
            web.get("/api/servers/{gid}/channels", self.channels),
            web.get("/api/twitch", self.twitch), web.get("/api/twitch/{uid}", self.twitch_detail),
            web.get("/api/users", self.users), web.get("/api/bans", self.bans), web.get("/api/activity", self.activity),
            web.post("/api/action", self.action),
        ])
        app.router.add_static("/static/", HERE / "web" / "static")
        app.router.add_get("/robots.txt", lambda r: web.Response(text="User-agent: *\nDisallow: /\n"))
        return app


async def start_admin(bot) -> web.AppRunner:
    runner = web.AppRunner(Admin(bot).app(), access_log=None)
    await runner.setup()
    port = int(os.getenv("ADMIN_PORT", "8788"))
    await web.TCPSite(runner, "127.0.0.1", port).start()     # only reachable through Caddy
    log.info("Admin site running on 127.0.0.1:%s%s", port, "" if os.getenv("ADMIN_PASS_HASH") else " (no password set yet)")
    return runner

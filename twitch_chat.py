"""Twitch side of LumenBot: a chat connection (Twitch IRC over WebSocket) plus the bot account's tokens.

The bot account logs in once through the website (owner only); its tokens are kept in the database and
refreshed automatically. Streamers connect their own channel from the dashboard; LumenBot then joins it.
"""
import asyncio
import json
import logging
import os
import random
import time
from collections import deque

import aiohttp

import chatfilter

log = logging.getLogger("lumenbot.twitch")

IRC_URL = "wss://irc-ws.chat.twitch.tv:443"
TOKEN_URL = "https://id.twitch.tv/oauth2/token"
VALIDATE_URL = "https://id.twitch.tv/oauth2/validate"
BOT_SCOPES = "chat:read chat:edit"


class TwitchAuth:
    """Client credentials from .env + the bot account's user token (stored in the kv table)."""

    def __init__(self, db, session: aiohttp.ClientSession):
        self.db, self.s = db, session
        self.client_id = os.getenv("TWITCH_CLIENT_ID", "")
        self.client_secret = os.getenv("TWITCH_CLIENT_SECRET", "")

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    @property
    def bot(self) -> dict | None:
        raw = self.db.kv_get("twitch_bot")
        return json.loads(raw) if raw else None

    def save_bot(self, tok: dict, login: str, user_id: str):
        self.db.kv_set("twitch_bot", json.dumps({
            "access_token": tok["access_token"], "refresh_token": tok.get("refresh_token"),
            "login": login, "user_id": user_id, "saved_at": int(time.time())}))

    async def exchange_code(self, code: str, redirect_uri: str) -> dict:
        async with self.s.post(TOKEN_URL, data={
                "client_id": self.client_id, "client_secret": self.client_secret, "code": code,
                "grant_type": "authorization_code", "redirect_uri": redirect_uri}) as r:
            tok = await r.json(content_type=None)
            if r.status != 200:
                raise RuntimeError(f"Twitch token exchange failed: {r.status} {tok.get('message')}")
            return tok

    async def whoami(self, access_token: str) -> dict:
        async with self.s.get("https://api.twitch.tv/helix/users", headers={
                "Authorization": f"Bearer {access_token}", "Client-Id": self.client_id}) as r:
            data = await r.json(content_type=None)
            if r.status != 200 or not data.get("data"):
                raise RuntimeError(f"Twitch user lookup failed: {r.status}")
            return data["data"][0]

    async def moderated_channels(self, access_token: str, user_id: str) -> list[dict]:
        """Channels this user moderates (needs the user:read:moderated_channels scope)."""
        out, cursor = [], None
        for _ in range(20):
            params = {"user_id": user_id, "first": "100"}
            if cursor:
                params["after"] = cursor
            async with self.s.get("https://api.twitch.tv/helix/moderation/channels", params=params, headers={
                    "Authorization": f"Bearer {access_token}", "Client-Id": self.client_id}) as r:
                data = await r.json(content_type=None)
                if r.status != 200:
                    raise RuntimeError(f"Twitch moderated-channels lookup failed: {r.status}")
            out += data.get("data", [])
            cursor = (data.get("pagination") or {}).get("cursor")
            if not cursor:
                break
        return out

    async def refresh(self) -> bool:
        b = self.bot
        if not b or not b.get("refresh_token"):
            return False
        async with self.s.post(TOKEN_URL, data={
                "client_id": self.client_id, "client_secret": self.client_secret,
                "grant_type": "refresh_token", "refresh_token": b["refresh_token"]}) as r:
            tok = await r.json(content_type=None)
            if r.status != 200:
                log.warning("Twitch token refresh failed (%s). The bot account needs to log in again.", r.status)
                return False
        self.save_bot(tok, b["login"], b["user_id"])
        return True

    async def app_token(self) -> str | None:
        """App access token (client credentials) for public Helix lookups such as "who is live"."""
        tok = getattr(self, "_app", None)
        if tok and tok[1] - time.time() > 300:
            return tok[0]
        if not self.configured:
            return None
        async with self.s.post(TOKEN_URL, data={"client_id": self.client_id, "client_secret": self.client_secret,
                                                "grant_type": "client_credentials"}) as r:
            data = await r.json(content_type=None)
            if r.status != 200:
                log.warning("Twitch app token failed: %s", r.status)
                return None
        self._app = (data["access_token"], time.time() + data.get("expires_in", 3600))
        return self._app[0]

    async def live_logins(self, logins) -> set[str]:
        """Which of these Twitch channels are streaming right now."""
        logins = sorted({l.lower() for l in logins if l})
        token = await self.app_token() if logins else None
        if not token:
            return set()
        live = set()
        for i in range(0, len(logins), 100):
            params = [("user_login", l) for l in logins[i:i + 100]] + [("first", "100")]
            async with self.s.get("https://api.twitch.tv/helix/streams", params=params,
                                  headers={"Authorization": f"Bearer {token}", "Client-Id": self.client_id}) as r:
                if r.status == 401:
                    self._app = None
                    return live
                if r.status != 200:
                    continue
                data = await r.json(content_type=None)
            live |= {s["user_login"].lower() for s in data.get("data", []) if s.get("type") == "live"}
        return live

    async def valid(self) -> bool:
        """Twitch asks apps to validate tokens at least hourly."""
        b = self.bot
        if not b:
            return False
        async with self.s.get(VALIDATE_URL, headers={"Authorization": f"OAuth {b['access_token']}"}) as r:
            if r.status == 200:
                return (await r.json()).get("expires_in", 0) > 300
        return False


def parse_irc(line: str) -> dict:
    """'@tags :prefix COMMAND #chan :text' -> dict."""
    msg = {"tags": {}, "prefix": "", "command": "", "params": [], "text": ""}
    if line.startswith("@"):
        raw, line = line[1:].split(" ", 1)
        for kv in raw.split(";"):
            k, _, v = kv.partition("=")
            msg["tags"][k] = v.replace("\\s", " ").replace("\\:", ";").replace("\\\\", "\\")
    if line.startswith(":"):
        msg["prefix"], line = line[1:].split(" ", 1)
    if " :" in line:
        line, msg["text"] = line.split(" :", 1)
    parts = line.split()
    msg["command"], msg["params"] = (parts[0], parts[1:]) if parts else ("", [])
    return msg


class TwitchChat:
    """One chat connection for every joined channel. handler(channel, user, text, tags) -> reply or None."""

    def __init__(self, auth: TwitchAuth, session: aiohttp.ClientSession, handler):
        self.auth, self.s, self.handler = auth, session, handler
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self.joined: set[str] = set()
        self.wanted: set[str] = set()
        self.sent: deque[float] = deque()          # timestamps, for Twitch's 20 msgs / 30 s limit
        self.last_in_channel: dict[str, float] = {}
        self.task: asyncio.Task | None = None
        self.status = "not started"
        self.lines: dict[str, int] = {}             # chat messages seen per channel (for timers)

    def start(self):
        if not self.task:
            self.task = asyncio.create_task(self.run())

    async def stop(self):
        if self.task:
            self.task.cancel()
        if self.ws:
            await self.ws.close()

    async def set_channels(self, channels: set[str]):
        """Join new channels and leave removed ones without reconnecting."""
        self.wanted = {c.lower() for c in channels}
        if not self.ws or self.ws.closed:
            return
        for c in sorted(self.wanted - self.joined):
            await self.ws.send_str(f"JOIN #{c}")
            self.joined.add(c)
            await asyncio.sleep(0.6)               # Twitch allows 20 joins / 10 s
        for c in sorted(self.joined - self.wanted):
            await self.ws.send_str(f"PART #{c}")
            self.joined.discard(c)

    async def run(self):
        delay = 2
        while True:
            try:
                if not self.auth.configured or not self.auth.bot:
                    self.status = "waiting for setup"
                    await asyncio.sleep(30)
                    continue
                if not await self.auth.valid() and not await self.auth.refresh():
                    self.status = "bot login expired"
                    await asyncio.sleep(60)
                    continue
                await self.session_loop()
                delay = 2
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                log.warning("Twitch chat disconnected: %s", ex)
            self.status = "reconnecting"
            await asyncio.sleep(delay + random.random())
            delay = min(delay * 2, 120)

    async def session_loop(self):
        b = self.auth.bot
        async with self.s.ws_connect(IRC_URL, heartbeat=None, timeout=aiohttp.ClientWSTimeout(ws_close=10)) as ws:
            self.ws, self.joined = ws, set()
            await ws.send_str("CAP REQ :twitch.tv/tags twitch.tv/commands")
            await ws.send_str(f"PASS oauth:{b['access_token']}")
            await ws.send_str(f"NICK {b['login']}")
            last_validate = time.time()
            async for frame in ws:
                if frame.type != aiohttp.WSMsgType.TEXT:
                    break
                for line in frame.data.split("\r\n"):
                    if line:
                        await self.on_line(line)
                if time.time() - last_validate > 3300:
                    last_validate = time.time()
                    if not await self.auth.valid():
                        await self.auth.refresh()
                        return                     # reconnect with the fresh token
        self.ws = None

    async def on_line(self, line: str):
        m = parse_irc(line)
        cmd = m["command"]
        if cmd == "PING":
            await self.ws.send_str(f"PONG :{m['text'] or 'tmi.twitch.tv'}")
        elif cmd == "001":                         # logged in
            self.status = "connected"
            log.info("Twitch chat connected as %s", self.auth.bot["login"])
            await self.set_channels(self.wanted)
        elif cmd == "NOTICE" and "authentication failed" in m["text"].lower():
            await self.auth.refresh()
            raise RuntimeError("login failed, refreshed token")
        elif cmd == "RECONNECT":
            raise RuntimeError("Twitch asked us to reconnect")
        elif cmd == "PRIVMSG":
            channel = m["params"][0].lstrip("#")
            user = m["tags"].get("display-name") or m["prefix"].split("!")[0]
            if user.lower() != (self.auth.bot or {}).get("login", "").lower():
                self.lines[channel] = self.lines.get(channel, 0) + 1
            if m["text"].startswith("!"):
                asyncio.create_task(self.answer(channel, user, m["text"].strip(), m["tags"]))

    async def answer(self, channel: str, user: str, text: str, tags: dict):
        try:
            reply = await self.handler(channel, user, text, tags)
        except Exception as ex:
            log.warning("Twitch command %r in #%s failed: %s", text[:40], channel, ex)
            reply = "Something went wrong getting that, try again in a moment."
        if reply:
            await self.say(channel, reply, reply_to=tags.get("id"))

    async def say(self, channel: str, text: str, reply_to: str | None = None):
        if not self.ws or self.ws.closed:
            return
        now = time.time()
        while self.sent and now - self.sent[0] > 30:
            self.sent.popleft()
        if len(self.sent) >= 18:                   # stay under 20 messages / 30 s for non-mod bots
            return
        gap = 1.1 - (now - self.last_in_channel.get(channel, 0))
        if gap > 0:
            await asyncio.sleep(gap)
        clean = chatfilter.mask(" ".join(text.split()))[:480]
        if clean != " ".join(text.split())[:480]:
            log.info("Masked hateful language in a message to #%s", channel)
        text = clean
        prefix = f"@reply-parent-msg-id={reply_to} " if reply_to else ""
        await self.ws.send_str(f"{prefix}PRIVMSG #{channel} :{text}")
        self.sent.append(time.time())
        self.last_in_channel[channel] = time.time()

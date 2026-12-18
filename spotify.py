"""Spotify for song requests.

The streamer connects their Spotify account on the dashboard (Spotify Premium is needed to control playback).
Requested Spotify tracks then play in the streamer's own Spotify app, in LumenBot's queue order: when one reaches
the front, LumenBot starts it with the Web API and checks every few seconds whether it's still playing, then moves
on. With Spotify connected, viewers can also request by name (!sr song name), using Spotify search.

Needs SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET in .env, from an app at https://developer.spotify.com/dashboard
with the redirect URI <PUBLIC_URL>/spotify/callback. While the app is in Spotify's development mode, only Spotify
accounts added under the app's "User Management" can connect.
"""
import asyncio
import base64
import logging
import os
import re
import time
from urllib.parse import urlencode

import aiohttp

log = logging.getLogger("lumenbot.spotify")

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
SCOPES = "user-read-playback-state user-modify-playback-state user-read-currently-playing"
_TRACK = re.compile(r"(?:open\.spotify\.com/(?:intl-[a-z-]+/)?track/|spotify:track:)([A-Za-z0-9]{22})", re.I)
_SHORT = re.compile(r"https?://spotify\.link/[A-Za-z0-9]+", re.I)


class SpotifyError(Exception):
    """Something to tell the viewer or streamer as it is."""


def parse(text: str):
    """('spotify', track id) | ('spotify-short', url) | None."""
    m = _TRACK.search(text or "")
    if m:
        return "spotify", m.group(1)
    m = _SHORT.search(text or "")
    return ("spotify-short", m.group(0)) if m else None


class Spotify:
    def __init__(self, bot):
        self.bot = bot
        self.db = bot.db
        self.client_id = os.getenv("SPOTIFY_CLIENT_ID", "")
        self.client_secret = os.getenv("SPOTIFY_CLIENT_SECRET", "")

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    @property
    def redirect_uri(self) -> str:
        return os.getenv("PUBLIC_URL", "").rstrip("/") + "/spotify/callback"

    def authorize_url(self, state: str) -> str:
        return AUTH_URL + "?" + urlencode({"client_id": self.client_id, "response_type": "code", "scope": SCOPES,
                                           "redirect_uri": self.redirect_uri, "state": state, "show_dialog": "true"})

    def _basic(self) -> str:
        return "Basic " + base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()

    async def _token(self, data: dict) -> dict:
        async with self.bot.session.post(TOKEN_URL, data=data, headers={"Authorization": self._basic()},
                                         timeout=aiohttp.ClientTimeout(total=10)) as r:
            tok = await r.json(content_type=None)
            if r.status != 200:
                raise SpotifyError(f"Spotify sign-in failed ({r.status}).")
            return tok

    async def connect(self, uid: int, code: str):
        """Finish the sign-in: store the tokens and who signed in."""
        tok = await self._token({"grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri})
        async with self.bot.session.get(API + "/me", headers={"Authorization": f"Bearer {tok['access_token']}"}) as r:
            me = await r.json(content_type=None) if r.status == 200 else None
            if r.status == 403:
                raise SpotifyError("This Spotify account isn't allowed to use LumenBot's Spotify app yet. "
                                   "The bot owner needs to add it in the Spotify developer dashboard.")
            if not me:
                raise SpotifyError(f"Couldn't read your Spotify account ({r.status}).")
        self.db.spotify_save(uid, me["id"], me.get("display_name") or me["id"], me.get("product") or "",
                             tok["access_token"], tok.get("refresh_token"), int(time.time()) + int(tok.get("expires_in", 3600)))
        log.info("Spotify connected for %s (%s, %s)", uid, me["id"], me.get("product"))
        return me

    async def _access(self, row) -> str:
        if row["expires_at"] - time.time() > 60:
            return row["access_token"]
        if not row["refresh_token"]:
            raise SpotifyError("Spotify needs to be connected again on the dashboard.")
        try:
            tok = await self._token({"grant_type": "refresh_token", "refresh_token": row["refresh_token"]})
        except SpotifyError:
            self.db.spotify_lost(row["discord_id"])
            raise SpotifyError("Spotify needs to be connected again on the dashboard.")
        self.db.spotify_tokens(row["discord_id"], tok["access_token"], tok.get("refresh_token") or row["refresh_token"],
                               int(time.time()) + int(tok.get("expires_in", 3600)))
        return tok["access_token"]

    async def api(self, uid: int, method: str, path: str, params=None, body=None, retry=True):
        """(status, json or {}) for a Web API call with the streamer's token."""
        row = self.db.spotify_get(uid)
        if not row or not row["access_token"]:
            raise SpotifyError("Spotify isn't connected for this channel.")
        token = await self._access(row)
        try:
            async with self.bot.session.request(method, API + path, params=params, json=body,
                                                headers={"Authorization": f"Bearer {token}"},
                                                timeout=aiohttp.ClientTimeout(total=10)) as r:
                data = await r.json(content_type=None) if r.status not in (202, 204) and r.content_length != 0 else {}
                status = r.status
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            raise SpotifyError("Couldn't reach Spotify right now.")
        if status == 401 and retry:
            self.db.spotify_tokens(uid, row["access_token"], row["refresh_token"], 0)     # force a refresh
            return await self.api(uid, method, path, params, body, retry=False)
        return status, data or {}

    def connected(self, uid) -> bool:
        row = self.db.spotify_get(uid)
        return bool(self.configured and row and row["access_token"])

    @staticmethod
    def _info(t: dict) -> dict:
        artists = ", ".join(a["name"] for a in t.get("artists", []))[:80]
        return {"source": "spotify", "ref": t["uri"], "url": (t.get("external_urls") or {}).get("spotify") or
                f"https://open.spotify.com/track/{t['id']}", "title": t["name"][:150], "author": artists,
                "seconds": round(t.get("duration_ms", 0) / 1000, 1), "explicit": bool(t.get("explicit")),
                "playable": t.get("is_playable", True)}

    async def track(self, uid, kind: str, ref: str) -> dict:
        if kind == "spotify-short":
            try:
                async with self.bot.session.get(ref, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=8)) as r:
                    found = parse(str(r.url))
            except (aiohttp.ClientError, asyncio.TimeoutError):
                found = None
            if not found or found[0] != "spotify":
                raise SpotifyError("That Spotify link doesn't lead to a single song.")
            ref = found[1]
        st, data = await self.api(uid, "GET", f"/tracks/{ref}", {"market": "from_token"})
        if st != 200:
            raise SpotifyError("Couldn't find that song on Spotify.")
        return self._info(data)

    async def search(self, uid, query: str) -> dict:
        st, data = await self.api(uid, "GET", "/search", {"q": query[:100], "type": "track", "limit": "1", "market": "from_token"})
        items = ((data.get("tracks") or {}).get("items") or []) if st == 200 else []
        if not items:
            raise SpotifyError("Couldn't find that song on Spotify. Try the artist and title, or paste a link.")
        return self._info(items[0])

    async def play(self, uid, uri: str):
        st, data = await self.api(uid, "PUT", "/me/player/play", body={"uris": [uri]})
        if st in (200, 202, 204):
            return
        reason = ((data.get("error") or {}).get("reason") or "") if isinstance(data, dict) else ""
        if st == 404 or reason == "NO_ACTIVE_DEVICE":
            raise SpotifyError("Spotify isn't open on any device. Open Spotify and play something once.")
        if st == 403:
            raise SpotifyError("Spotify Premium is needed to play requests.")
        raise SpotifyError(f"Spotify wouldn't play it ({st}).")

    async def pause(self, uid):
        try:
            await self.api(uid, "PUT", "/me/player/pause")
        except SpotifyError:
            pass

    async def resume(self, uid):
        try:
            await self.api(uid, "PUT", "/me/player/play")
        except SpotifyError:
            pass

    async def now(self, uid) -> dict | None:
        """What Spotify is playing: {uri, at, length, playing} or None."""
        st, data = await self.api(uid, "GET", "/me/player")
        if st != 200 or not data.get("item"):
            return None
        return {"uri": data["item"].get("uri"), "at": data.get("progress_ms", 0) / 1000,
                "length": data["item"].get("duration_ms", 0) / 1000, "playing": bool(data.get("is_playing"))}

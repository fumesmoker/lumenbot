"""Song requests: viewers request YouTube or SoundCloud links in chat, and they play on stream.

No API keys: a link is checked with the site's public oEmbed endpoint (title, artist, and whether it may be embedded),
and it plays in the official embedded player (YouTube IFrame player or SoundCloud widget) on a second OBS Browser
source, /overlay/<secret>/songs. That page reports back when a song starts (with its length), ends or fails, and the
server moves the queue along. Songs longer than the channel's limit, live streams and 30-second previews are skipped
as soon as they start, with a note in chat.
"""
import asyncio
import json
import logging
import re
import time
from urllib.parse import parse_qs, quote, urlparse

import aiohttp

import chatfilter
import spotify as sp

log = logging.getLogger("lumenbot.songs")

SONG_WHO = {"everyone": "Everyone", "subs": "Subs, VIPs and mods", "mods": "Mods only"}
DEFAULTS = {"enabled": 1, "who": "everyone", "max_seconds": 360, "per_user": 2, "queue_max": 25, "cooldown": 30,
            "voteskip": 3, "approval": 0, "announce": 1, "youtube": 1, "soundcloud": 1, "volume": 40, "paused": 0, "video": 1, "card_clear": 0, "spotify": 1, "explicit": 1,
            "blocked": "[]"}
LIMITS = {"max_seconds": [0, 120, 180, 240, 300, 360, 480, 600, 900], "per_user": [1, 2, 3, 5, 10],
          "queue_max": [10, 20, 25, 30, 50], "cooldown": [0, 15, 30, 60, 120, 300], "voteskip": [0, 2, 3, 5, 10]}
MAX_CLIENTS = 3
UA = {"User-Agent": "LumenBot (Twitch song requests)"}

_YT_ID = r"([A-Za-z0-9_-]{11})"
_URL = re.compile(r"https?://\S+|(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be|soundcloud\.com|on\.soundcloud\.com)/\S+", re.I)


class SongError(Exception):
    """A reason a request was refused, said to the viewer as it is."""


def mmss(seconds) -> str:
    s = int(seconds or 0)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def parse_link(text: str):
    """('youtube', video id) | ('soundcloud', url) | ('soundcloud-short', url) | None."""
    m = _URL.search(text or "")
    if not m:
        return None
    raw = m.group(0).rstrip(").,!?>]")
    if not raw.lower().startswith("http"):
        raw = "https://" + raw
    u = urlparse(raw)
    host = (u.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    parts = [p for p in u.path.split("/") if p]
    if host in ("youtube.com", "music.youtube.com"):
        vid = (parse_qs(u.query).get("v") or [""])[0]
        if not vid and len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
            vid = parts[1]
        return ("youtube", vid) if re.fullmatch(_YT_ID, vid or "") else None
    if host == "youtu.be" and parts and re.fullmatch(_YT_ID, parts[0]):
        return "youtube", parts[0]
    if host == "on.soundcloud.com" and len(parts) == 1:
        return "soundcloud-short", f"https://on.soundcloud.com/{parts[0]}"
    if host == "soundcloud.com" and len(parts) in (2, 3) and parts[1] not in ("sets", "albums", "tracks", "reposts",
                                                                              "likes", "following", "followers", "popular-tracks"):
        if len(parts) == 3 and not parts[2].startswith("s-"):        # /artist/track/s-xxxx is a private (secret) link
            return None
        return "soundcloud", "https://soundcloud.com/" + "/".join(parts)
    return None


class Hub:
    """Open song-player pages per streamer, and pushing events to them."""

    def __init__(self):
        self.clients: dict[int, set[asyncio.Queue]] = {}

    def connected(self, uid) -> int:
        return len(self.clients.get(uid, ()))

    def subscribe(self, uid):
        qs = self.clients.setdefault(uid, set())
        if len(qs) >= MAX_CLIENTS:
            return None
        q = asyncio.Queue(maxsize=20)
        qs.add(q)
        return q

    def unsubscribe(self, uid, q):
        qs = self.clients.get(uid)
        if qs:
            qs.discard(q)
            if not qs:
                del self.clients[uid]

    def send(self, uid, kind: str, data: dict | None = None):
        for q in list(self.clients.get(uid, ())):
            try:
                q.put_nowait((kind, data or {}))
            except asyncio.QueueFull:
                pass

    def kick(self, uid):
        for q in list(self.clients.get(uid, ())):
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                pass


class Songs:
    def __init__(self, bot):
        self.bot = bot
        self.db = bot.db
        self.hub = Hub()
        self.last_request: dict[tuple[int, str], float] = {}
        self.votes: dict[int, set[str]] = {}            # uid -> viewers who voted to skip the current song
        self.lock: dict[int, asyncio.Lock] = {}
        self.pos: dict[int, tuple[int, float, float, float]] = {}  # uid -> (song id, seconds in, length, when reported)
        self.watching: dict[int, asyncio.Task] = {}      # uid -> task following a Spotify song
        self.spotify_on: set[int] = set()                # channels where LumenBot started Spotify playback
        self.spotify_poll = 4

    @property
    def spotify(self):
        return getattr(self.bot, "spotify", None)

    def spotify_ready(self, uid) -> bool:
        return bool(self.spotify and self.spotify.connected(uid))

    def start(self):
        """After a restart: keep following Spotify songs that were playing."""
        for row in self.db.conn.execute("SELECT * FROM song_queue WHERE status='playing' AND source='spotify'").fetchall():
            self._watch(row["discord_id"], row)

    # ---------------- settings ----------------
    def settings(self, uid) -> dict:
        row = self.db.song_settings(uid)
        s = dict(DEFAULTS)
        if row:
            s.update({k: row[k] for k in row.keys() if k in DEFAULTS})
        s["blocked_list"] = json.loads(s["blocked"] or "[]")
        return s

    # ---------------- link lookup (public oEmbed, no key) ----------------
    async def lookup(self, kind: str, ref: str) -> dict:
        s = self.bot.session
        timeout = aiohttp.ClientTimeout(total=8)
        try:
            if kind == "soundcloud-short":
                async with s.get(ref, allow_redirects=True, timeout=timeout, headers=UA) as r:
                    found = parse_link(str(r.url).split("?")[0])
                if not found or found[0] != "soundcloud":
                    raise SongError("That SoundCloud link doesn't lead to a single track.")
                kind, ref = found
            if kind == "youtube":
                url = f"https://www.youtube.com/watch?v={ref}"
                api = f"https://www.youtube.com/oembed?format=json&url={quote(url, safe='')}"
            else:
                url = ref
                api = f"https://soundcloud.com/oembed?format=json&url={quote(url, safe='')}"
            async with s.get(api, timeout=timeout, headers=UA) as r:
                if r.status in (401, 403):
                    raise SongError("That one can't be played outside " + ("YouTube." if kind == "youtube" else "SoundCloud."))
                if r.status in (400, 404):
                    raise SongError("Couldn't find that " + ("video." if kind == "youtube" else "track. Private tracks need their secret link."))
                if r.status != 200:
                    raise SongError("Couldn't check that link right now, try again in a moment.")
                data = await r.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise SongError("Couldn't check that link right now, try again in a moment.")
        title, author = str(data.get("title") or "Untitled"), str(data.get("author_name") or "")
        play = ref
        if kind == "soundcloud":
            m = re.search(r"url=([^&\"]+)", data.get("html") or "")
            if not m:
                raise SongError("That SoundCloud link can't be played here.")
            from urllib.parse import unquote
            play = unquote(m.group(1))                        # https://api.soundcloud.com/tracks/123
            if author and title.endswith(f" by {author}"):
                title = title[: -len(f" by {author}")]
        return {"source": kind, "ref": play, "url": url, "title": title[:150], "author": author[:80]}

    # ---------------- chat ----------------
    async def request(self, link, user: str, user_id: str, arg: str, mod: bool, sub: bool, redeem: bool = False) -> str | None:
        """redeem: paid for with channel points, so who-can-request, the cooldown and the per-viewer limit don't apply."""
        uid = link["discord_id"]
        st = self.settings(uid)
        if not st["enabled"]:
            return None
        if redeem:
            mod = False
        elif st["who"] == "mods" and not mod:
            return None
        elif st["who"] == "subs" and not (mod or sub):
            return f"@{user} Song requests are for subs, VIPs and mods here."
        found = parse_link(arg) or sp.parse(arg)
        spot = bool(st["spotify"] and self.spotify_ready(uid))
        if not found and spot and arg.strip() and not _URL.search(arg):
            found = ("spotify-search", arg.strip())
        if not found:
            sources = [n for n, on in (("YouTube", st["youtube"]), ("SoundCloud", st["soundcloud"]), ("Spotify", spot)) if on]
            return f"@{user} Paste a {', '.join(sources[:-1]) + ' or ' + sources[-1] if len(sources) > 1 else sources[0]} link: !sr https://…"
        if found[0].startswith("spotify") and not spot:
            return f"@{user} Spotify requests aren't switched on here."
        if (found[0] == "youtube" and not st["youtube"]) or (found[0].startswith("soundcloud") and not st["soundcloud"]):
            return f"@{user} {'YouTube' if found[0] == 'youtube' else 'SoundCloud'} links are switched off here."
        if not mod and not redeem:
            wait = self.last_request.get((uid, user_id), 0) + st["cooldown"] - time.time()
            if wait > 0:
                return f"@{user} You can request again in {int(wait) + 1}s."
        queue = self.db.song_queue(uid)
        if len(queue) >= st["queue_max"]:
            return f"@{user} The queue is full ({st['queue_max']} songs). Try again later."
        if not mod and not redeem and sum(1 for q in queue if q["user_id"] == user_id) >= st["per_user"]:
            return f"@{user} You already have {st['per_user']} song{'s' if st['per_user'] > 1 else ''} in the queue."
        try:
            if found[0] == "spotify-search":
                info = await self.spotify.search(uid, found[1])
            elif found[0].startswith("spotify"):
                info = await self.spotify.track(uid, *found)
            else:
                info = await self.lookup(*found)
        except (SongError, sp.SpotifyError) as ex:
            return f"@{user} {ex}"
        if info["source"] == "spotify":
            if not info["playable"]:
                return f"@{user} That song isn't available on Spotify in the streamer's country."
            if info["explicit"] and not st["explicit"]:
                return f"@{user} Explicit songs are switched off here."
            if st["max_seconds"] and info["seconds"] > st["max_seconds"] + 1:
                return f"@{user} That song is {mmss(info['seconds'])}, longer than the {mmss(st['max_seconds'])} limit."
        text = f"{info['title']} {info['author']}".lower()
        if chatfilter.mask(text) != text or any(w and w in text for w in st["blocked_list"]):
            return f"@{user} That song isn't allowed here."
        dup = next((i for i, q in enumerate(queue, 1) if q["ref"] == info["ref"]), None)
        if dup:
            return f"@{user} That's already in the queue (#{dup})."
        status = "approval" if st["approval"] and not mod else "queued"
        self.db.song_add(uid, info, user, user_id, status)
        self.last_request[(uid, user_id)] = time.time()
        log.info("#%s: %s requested %s", link["twitch_login"], user, info["url"])
        name = f"{info['title']}" + (f" by {info['author']}" if info["author"] else "")
        if status == "approval":
            return f"@{user} 🎶 {name} is waiting for a mod to approve it."
        pos = len(self.db.song_queue(uid, only_ready=True))
        await self.advance(uid)
        return f"@{user} 🎶 Added {name} (#{pos} in the queue)."

    def now_playing(self, uid):
        return self.db.song_current(uid)

    def song_text(self, uid, user: str) -> str:
        cur = self.db.song_current(uid)
        if not cur:
            return f"@{user} Nothing's playing right now. Request one with !sr <link>"
        name = cur["title"] + (f" by {cur['author']}" if cur["author"] else "")
        return f"@{user} 🎶 Now playing: {name} (requested by {cur['user_name']}) {cur['url']}"

    def queue_text(self, uid, user: str) -> str:
        q = self.db.song_queue(uid, only_ready=True)
        if not q:
            return f"@{user} The queue is empty. Request a song with !sr <link>"
        parts = [f"#{i} {r['title'][:40]} ({r['user_name']})" for i, r in enumerate(q[:5], 1)]
        more = f" · +{len(q) - 5} more" if len(q) > 5 else ""
        return f"@{user} Up next: " + " · ".join(parts) + more

    def wrongsong(self, uid, user: str, user_id: str) -> str:
        mine = [r for r in self.db.song_queue(uid) if r["user_id"] == user_id]
        if not mine:
            return f"@{user} You don't have a song in the queue."
        self.db.song_set_status(mine[-1]["id"], "removed")
        self.push_queue(uid)
        return f"@{user} Removed {mine[-1]['title'][:60]} from the queue."

    async def voteskip(self, uid, user: str, user_id: str) -> str | None:
        st = self.settings(uid)
        cur = self.db.song_current(uid)
        if not st["voteskip"] or not cur:
            return None
        votes = self.votes.setdefault(cur["id"], set())
        votes.add(user_id)
        if len(votes) >= st["voteskip"]:
            await self.skip(uid, "voteskip")
            return f"🗳️ Vote passed, skipped {cur['title'][:60]}."
        return f"@{user} Vote to skip counted ({len(votes)}/{st['voteskip']})."

    # ---------------- playback ----------------
    def _lock(self, uid) -> asyncio.Lock:
        return self.lock.setdefault(uid, asyncio.Lock())

    def _event(self, row) -> dict:
        return {"id": row["id"], "source": row["source"], "ref": row["ref"], "title": row["title"], "author": row["author"],
                "by": row["user_name"], "url": row["url"]}

    def push_queue(self, uid):
        self.hub.send(uid, "queue", {"next": [r["title"] for r in self.db.song_queue(uid, only_ready=True)[:3]]})

    async def advance(self, uid, announce=True):
        """Start the next song if nothing is playing, the player is open and the queue isn't paused."""
        async with self._lock(uid):
            st = self.settings(uid)
            if not st["enabled"] or st["paused"] or self.db.song_current(uid):
                self.push_queue(uid)
                return
            nxt = next(iter(self.db.song_queue(uid, only_ready=True)), None)
            if not nxt or nxt["source"] != "spotify":
                await self._spotify_stop(uid)                 # don't let Spotify autoplay over the next song
            if not nxt:
                self.hub.send(uid, "idle")
                return
            if not self.hub.connected(uid):
                self.push_queue(uid)
                return                                        # waits for the OBS song source (it means the streamer is on)
            if nxt["source"] == "spotify":
                if not self.spotify_ready(uid):
                    self.push_queue(uid)
                    return                                    # waits until Spotify is connected again
                try:
                    await self.spotify.play(uid, nxt["ref"])
                except sp.SpotifyError as ex:
                    self.db.song_settings_save(uid, paused=1)
                    self.push_queue(uid)
                    await self.say(uid, f"⏸ Song requests paused: {ex} Then press Resume on the dashboard.")
                    return
                self.spotify_on.add(uid)
            self.db.song_set_status(nxt["id"], "playing")
            self.votes.pop(nxt["id"], None)
            self.hub.send(uid, "play", dict(self._event(nxt), seconds=nxt["seconds"], volume=st["volume"], video=st["video"],
                                            card_clear=st["card_clear"]))
            if nxt["source"] == "spotify":
                self._watch(uid, nxt)
            self.push_queue(uid)
        if announce and st["announce"]:
            name = nxt["title"] + (f" by {nxt['author']}" if nxt["author"] else "")
            await self.say(uid, f"🎶 Now playing: {name} (requested by {nxt['user_name']})")

    async def _spotify_stop(self, uid):
        if uid in self.spotify_on:
            self.spotify_on.discard(uid)
            if self.spotify_ready(uid):
                await self.spotify.pause(uid)

    def _watch(self, uid, row):
        old = self.watching.get(uid)
        if old and not old.done():
            old.cancel()
        self.spotify_on.add(uid)
        self.watching[uid] = asyncio.create_task(self._follow(uid, row["id"], row["ref"]))

    async def _follow(self, uid, song_id, uri):
        """Check Spotify every few seconds until the requested song has finished (or something else is playing)."""
        seen, last_at, misses = False, 0.0, 0
        while True:
            await asyncio.sleep(self.spotify_poll)
            cur = self.db.song_current(uid)
            if not cur or cur["id"] != song_id:
                return                                        # skipped or removed meanwhile
            if self.settings(uid)["paused"]:
                continue
            try:
                now = await self.spotify.now(uid)
            except sp.SpotifyError:
                now = None
            if not now:
                misses += 1
                if misses >= 8 and seen:                      # Spotify was closed for half a minute
                    break
                continue
            misses = 0
            if now["uri"] == uri:
                seen = True
                self.pos[uid] = (song_id, now["at"], now["length"], time.time())
                self.hub.send(uid, "pos", {"id": song_id, "at": now["at"], "length": now["length"], "playing": now["playing"]})
                if not now["playing"] and now["at"] < 1 and last_at > now["length"] - 12:
                    break                                     # played to the end and stopped
                last_at = now["at"]
            elif seen or misses > 3:
                break                                         # Spotify moved on to something else
        if (cur := self.db.song_current(uid)) and cur["id"] == song_id:
            self.db.song_set_status(song_id, "played")
            await self.advance(uid)

    async def skip(self, uid, why="skip"):
        cur = self.db.song_current(uid)
        if cur:
            self.db.song_set_status(cur["id"], "skipped")
            self.hub.send(uid, "stop", {"id": cur["id"]})
        await self.advance(uid)

    async def set_paused(self, uid, paused: bool):
        self.db.song_settings_save(uid, paused=int(paused))
        self.hub.send(uid, "pause" if paused else "resume")
        cur = self.db.song_current(uid)
        if cur and cur["source"] == "spotify" and self.spotify_ready(uid):
            await (self.spotify.pause(uid) if paused else self.spotify.resume(uid))
        if not paused:
            await self.advance(uid)

    async def say(self, uid, text: str):
        link = self.db.twitch_get(uid)
        chat = self.bot.twitch
        if link and link["enabled"] and chat and link["twitch_login"] in chat.joined:
            await chat.say(link["twitch_login"], text)

    async def connected(self, uid):
        """A player page opened: carry on with the current song, or start the queue."""
        cur = self.db.song_current(uid)
        st = self.settings(uid)
        if cur:
            self.hub.send(uid, "play", dict(self._event(cur), seconds=cur["seconds"], volume=st["volume"], video=st["video"], card_clear=st["card_clear"]))
            if st["paused"]:
                self.hub.send(uid, "pause")
            self.push_queue(uid)
        else:
            await self.advance(uid, announce=True)

    async def report(self, uid, body: dict):
        """What the player page saw: started (with the length), ended, or error."""
        cur = self.db.song_current(uid)
        if not cur or body.get("id") != cur["id"] or cur["source"] == "spotify":
            return
        kind, st = body.get("kind"), self.settings(uid)
        if kind == "started":
            secs = float(body.get("seconds") or 0)
            problem = None
            if cur["source"] == "youtube" and secs <= 0:
                problem = "it's a live stream"
            elif body.get("preview"):
                problem = "SoundCloud only lets it play a 30-second preview"
            elif st["max_seconds"] and secs > st["max_seconds"] + 1:
                problem = f"it's {mmss(secs)}, longer than the {mmss(st['max_seconds'])} limit"
            if problem:
                self.db.song_set_status(cur["id"], "rejected")
                self.hub.send(uid, "stop", {"id": cur["id"]})
                await self.say(uid, f"@{cur['user_name']} Skipped {cur['title'][:60]}: {problem}.")
                await self.advance(uid)
            else:
                self.db.song_set_seconds(cur["id"], secs)
        elif kind == "ended":
            self.db.song_set_status(cur["id"], "played")
            await self.advance(uid)
        elif kind == "error":
            self.db.song_set_status(cur["id"], "rejected")
            code = str(body.get("code", ""))
            why = {"101": "it can't be played outside YouTube", "150": "it can't be played outside YouTube (embedding is off or it's age-restricted)",
                   "100": "it isn't available any more", "2": "the link is broken", "5": "the player couldn't play it",
                   "stall": "it wouldn't play in OBS (no sound came through)", "sc": "SoundCloud wouldn't play it"}.get(code, "it couldn't be played")
            await self.say(uid, f"@{cur['user_name']} Skipped {cur['title'][:60]}: {why}.")
            await self.advance(uid)
        elif kind == "position":
            self.pos[uid] = (cur["id"], float(body.get("at") or 0), float(body.get("seconds") or cur["seconds"] or 0), time.time())

    def position(self, uid, cur) -> tuple[float, float]:
        """(seconds into the current song, its length), as last reported by the player."""
        p = self.pos.get(uid)
        if not cur or not p or p[0] != cur["id"]:
            return 0.0, float(cur["seconds"] or 0) if cur else 0.0
        paused = self.settings(uid)["paused"]
        return min(p[1] + (0 if paused else time.time() - p[3]), p[2] or 1e9), p[2]

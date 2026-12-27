"""Jumpscare sounds, played through the streamer's OBS.

The streamer adds a private overlay link (/overlay/<token>) to OBS as a Browser Source. That page keeps a live
connection open to the website; when someone types !playsound in chat (or clicks a pad on the dashboard),
the sound is pushed down that connection and the page plays it, so it goes straight into the stream audio.

Every channel has its own numbered list: the default sounds in the sounds/ folder (or SOUNDS_DIR, sorted by file
name) that the streamer hasn't switched off, then the streamer's own uploads (sounds-user/<discord id>/, or
USER_SOUNDS_DIR). Uploads are checked with ffprobe and re-encoded by ffmpeg before they're kept.
"""
import asyncio
import hashlib
import json
import logging
import os
import random
import re
import time
from pathlib import Path

log = logging.getLogger("lumenbot.sounds")

SOUNDS_DIR = Path(os.getenv("SOUNDS_DIR", Path(__file__).with_name("sounds")))
SOUND_TYPES = {".mp3", ".wav", ".ogg", ".opus", ".m4a", ".flac"}
MAX_SOUNDS = 40
MAX_SECONDS = 15          # the overlay stops anything longer
MAX_CLIENTS = 5           # open overlay pages per streamer (OBS, a second PC, a test tab…)
USER_DIR = Path(os.getenv("USER_SOUNDS_DIR", Path(__file__).with_name("sounds-user")))   # uploads, stored once each
ORIGINALS_DIR = SOUNDS_DIR.parent / "sounds-originals"     # untouched copies of default sounds that were boosted
MAX_USER_SOUNDS = 20      # uploads per channel
MAX_UPLOAD = 3 * 1024 * 1024
# ffprobe format names we accept for uploads (no playlists, images or anything that points elsewhere)
UPLOAD_FORMATS = {"mp3", "wav", "ogg", "flac", "aac", "mov,mp4,m4a,3gp,3g2,mj2", "matroska,webm"}


def sound_files() -> list[Path]:
    if not SOUNDS_DIR.is_dir():
        return []
    files = sorted(p for p in SOUNDS_DIR.iterdir() if p.is_file() and p.suffix.lower() in SOUND_TYPES)
    return files[:MAX_SOUNDS]


def channel_sounds(db, uid: int) -> list[dict]:
    """The numbered sounds for one channel: default sounds that are on, then the streamer's uploads.
    Each item: path, name, kind ('default' | 'own'), key (default file name, or the upload's id)."""
    off = set()
    cfg = db.sound_get(uid) if db else None
    if cfg and cfg["defaults_off"]:
        off = set(json.loads(cfg["defaults_off"]))
    out = [{"path": p, "name": sound_label(p), "kind": "default", "key": p.name} for p in sound_files() if p.name not in off]
    if db:
        for r in db.user_sounds(uid):
            p = USER_DIR / r["file"]
            if p.is_file():
                out.append({"path": p, "name": r["name"], "kind": "own", "key": r["id"]})
    return out


_LENGTHS: dict[tuple[str, float], float] = {}


def sound_label(p: Path) -> str:
    """'11-metal-pipe-boosted.mp3' -> 'metal pipe boosted'"""
    stem = p.stem.split("-", 1)[1] if "-" in p.stem and p.stem.split("-", 1)[0].isdigit() else p.stem
    return stem.replace("-", " ").replace("_", " ").strip()


async def sound_length(p: Path) -> float:
    key = (str(p), p.stat().st_mtime)
    if key not in _LENGTHS:
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            raw, _ = await asyncio.wait_for(proc.communicate(), 5)
            _LENGTHS[key] = round(float(raw.strip() or 0), 1)
        except Exception:
            _LENGTHS[key] = 0.0
    return min(_LENGTHS[key], MAX_SECONDS)


async def sound_list(entries: list[dict] | None = None) -> list[dict]:
    """Numbered sounds (a channel's list, or the default library) with a readable name and their length."""
    if entries is None:
        entries = [{"path": p, "name": sound_label(p), "kind": "default", "key": p.name} for p in sound_files()]
    return [{"n": i, "name": e["name"], "kind": e["kind"], "seconds": await sound_length(e["path"])}
            for i, e in enumerate(entries, 1)]


class Overlay:
    """Open OBS overlay pages, per streamer (their Discord id), and pushing sounds to them."""

    def __init__(self, db=None):
        self.db = db
        self.clients: dict[int, set[asyncio.Queue]] = {}

    def connected(self, uid: int) -> int:
        return len(self.clients.get(uid, ()))

    def subscribe(self, uid: int) -> asyncio.Queue | None:
        qs = self.clients.setdefault(uid, set())
        if len(qs) >= MAX_CLIENTS:
            return None
        q: asyncio.Queue = asyncio.Queue(maxsize=10)
        qs.add(q)
        return q

    def unsubscribe(self, uid: int, q: asyncio.Queue):
        qs = self.clients.get(uid)
        if qs:
            qs.discard(q)
            if not qs:
                del self.clients[uid]

    def kick(self, uid: int):
        """Close every open overlay of a streamer (their link was replaced or access was blocked)."""
        for q in list(self.clients.get(uid, ())):
            self._put(q, None)

    @staticmethod
    def _put(q: asyncio.Queue, item):
        try:
            q.put_nowait(item)
        except asyncio.QueueFull:
            pass

    def play(self, uid: int, number: int | None = None, by: str = "") -> tuple[bool, str]:
        """Send one sound to the streamer's overlay. Returns (ok, message)."""
        files = channel_sounds(self.db, uid)
        if not files:
            return False, "No sounds are switched on for this channel."
        if number is not None and not 1 <= number <= len(files):
            return False, f"Pick a sound from 1 to {len(files)}."
        if not self.connected(uid):
            return False, "The streamer's OBS overlay isn't open right now."
        n = number or random.randint(1, len(files))
        pick = files[n - 1]
        event = {"n": n, "name": pick["name"], "v": int(pick["path"].stat().st_mtime), "by": by[:40]}
        for q in list(self.clients.get(uid, ())):
            self._put(q, event)
        log.info("Overlay sound #%s (%s) for %s", n, pick["path"].name, uid)
        return True, f"sound #{n}"


class ObsWatch:
    """Notices when a channel goes live and verifies that its OBS overlay is connected. OBS can open a little after
    the stream does, so a missing overlay keeps being checked; the dashboard shows the result."""
    EVERY = 60          # seconds between "who is live" checks
    GRACE = 180         # how long OBS gets to connect before the check says it's missing
    OFFLINE_AFTER = 3   # misses in a row before a stream counts as over (one failed lookup isn't the end of a stream)

    def __init__(self, bot):
        self.bot = bot
        self.live: dict[int, dict] = {}     # discord id -> {since, verified, missing, misses}
        self.task: asyncio.Task | None = None

    def start(self):
        if not self.task:
            self.task = asyncio.create_task(self._loop())

    async def _loop(self):
        await asyncio.sleep(20)
        while True:
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("OBS check failed")
            await asyncio.sleep(self.EVERY)

    async def check(self):
        links = {r["discord_id"]: r["twitch_login"].lower() for r in
                 self.bot.db.conn.execute("SELECT discord_id, twitch_login FROM twitch_links WHERE enabled=1")}
        live = await self.bot.twitch_auth.live_logins(links.values())
        now = time.time()
        for uid in [u for u in self.live if u not in links]:
            del self.live[uid]
        for uid, login in links.items():
            st = self.live.get(uid)
            if login not in live:
                if st:
                    st["misses"] += 1
                    if st["misses"] >= self.OFFLINE_AFTER:
                        del self.live[uid]
                continue
            if not st:
                st = self.live[uid] = {"since": now, "verified": None, "missing": False, "misses": 0}
                log.info("#%s went live, checking its OBS overlay", login)
            st["misses"] = 0
            if self.bot.overlay.connected(uid):
                if not st["verified"]:
                    st["verified"] = now
                    log.info("OBS overlay verified for #%s", login)
                st["missing"] = False
            elif not st["missing"] and now - st["since"] >= self.GRACE:
                st["missing"] = True
                log.info("OBS overlay isn't open for #%s, which is live", login)

    def view(self, uid: int) -> dict:
        """What the dashboard shows. 'obs' is always the connection right now."""
        obs, st = bool(self.bot.overlay.connected(uid)), self.live.get(uid)
        return {"obs": obs, "live": bool(st), "missing": bool(st and st["missing"] and not obs)}


# ---------------- uploads ----------------
class SoundError(Exception):
    """A problem with an uploaded sound, to show the streamer as it is."""


async def _run(*args, timeout=30) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise SoundError("That file took too long to process. Try a shorter or simpler file.")
    return proc.returncode, out, err


async def import_sound(src: Path, dest: Path) -> float:
    """Check an uploaded file is real audio, then save it as an mp3: cut to MAX_SECONDS, metadata removed,
    and its loudest point levelled to about -1 dB so it's as loud as the other sounds. Returns its length."""
    bad = SoundError("That file isn't a sound LumenBot can use. Try an mp3, wav, ogg, m4a or flac.")
    rc, out, _ = await _run("ffprobe", "-v", "error", "-protocol_whitelist", "file", "-show_entries",
                            "format=format_name,duration:stream=codec_type", "-of", "json", str(src), timeout=15)
    try:
        info = json.loads(out) if rc == 0 else {}
        fmt = info["format"]["format_name"]
        dur = float(info["format"].get("duration") or 0)
    except (ValueError, KeyError):
        raise bad
    if fmt not in UPLOAD_FORMATS or not any(st.get("codec_type") == "audio" for st in info.get("streams", [])):
        raise bad
    if dur < 0.1:
        raise SoundError("That sound is too short.")
    common = ["ffmpeg", "-nostdin", "-hide_banner", "-protocol_whitelist", "file", "-i", str(src),
              "-t", str(MAX_SECONDS), "-vn", "-sn", "-dn"]
    rc, _, err = await _run(*common, "-af", "volumedetect", "-f", "null", "-")
    m = re.search(rb"max_volume: (-?[\d.]+) dB", err)
    if rc != 0 or not m:
        raise bad
    peak = float(m.group(1))
    if peak < -60:
        raise SoundError("That sound is silent.")
    gain = max(-20.0, min(30.0, -1.0 - peak))
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part.mp3")
    rc, _, err = await _run(*common, "-map_metadata", "-1", "-af", f"volume={gain:.1f}dB,alimiter=limit=0.97:level=false",
                            "-ac", "2", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "160k", "-y", str(tmp))
    if rc != 0 or not tmp.is_file() or tmp.stat().st_size < 1000:
        tmp.unlink(missing_ok=True)
        raise bad
    tmp.replace(dest)
    return round(min(dur, MAX_SECONDS), 1)


def file_hash(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


_DEFAULT_HASHES: dict[str, tuple[float, dict[str, str]]] = {}


def default_hashes() -> dict[str, str]:
    """Fingerprint -> default sound file name, for the default sounds and the originals they were made from."""
    files = sound_files()
    by_num = {p.name.split("-", 1)[0]: p.name for p in files}
    extra = sorted(ORIGINALS_DIR.iterdir()) if ORIGINALS_DIR.is_dir() else []
    stamp = sum(p.stat().st_mtime for p in files + extra) + len(files) + len(extra)
    hit = _DEFAULT_HASHES.get("all")
    if hit and hit[0] == stamp:
        return hit[1]
    out = {}
    for p in files:
        out[file_hash(p)] = p.name
    for p in extra:
        name = by_num.get(p.name.split("-", 1)[0])
        if name and p.is_file():
            out.setdefault(file_hash(p), name)
    _DEFAULT_HASHES["all"] = (stamp, out)
    return out

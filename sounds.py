"""Jumpscare sounds, played through the streamer's OBS.

The streamer adds a private overlay link (/overlay/<token>) to OBS as a Browser Source. That page keeps a live
connection open to the website; when someone types !playsound in chat (or clicks a pad on the dashboard),
the sound is pushed down that connection and the page plays it, so it goes straight into the stream audio.

The sound files live in the sounds/ folder next to this file (or SOUNDS_DIR), numbered by their sorted file names.
"""
import asyncio
import logging
import os
import random
from pathlib import Path

log = logging.getLogger("lumenbot.sounds")

SOUNDS_DIR = Path(os.getenv("SOUNDS_DIR", Path(__file__).with_name("sounds")))
SOUND_TYPES = {".mp3", ".wav", ".ogg", ".opus", ".m4a", ".flac"}
MAX_SOUNDS = 40
MAX_SECONDS = 15          # the overlay stops anything longer
MAX_CLIENTS = 5           # open overlay pages per streamer (OBS, a second PC, a test tab…)


def sound_files() -> list[Path]:
    if not SOUNDS_DIR.is_dir():
        return []
    files = sorted(p for p in SOUNDS_DIR.iterdir() if p.is_file() and p.suffix.lower() in SOUND_TYPES)
    return files[:MAX_SOUNDS]


_LENGTHS: dict[tuple[str, float], float] = {}


def sound_label(p: Path) -> str:
    """'11-metal-pipe-boosted.mp3' -> 'metal pipe boosted'"""
    stem = p.stem.split("-", 1)[1] if "-" in p.stem and p.stem.split("-", 1)[0].isdigit() else p.stem
    return stem.replace("-", " ").replace("_", " ").strip()


async def sound_list() -> list[dict]:
    """Numbered sounds with a readable name and their length (cached per file)."""
    out = []
    for i, p in enumerate(sound_files(), 1):
        key = (p.name, p.stat().st_mtime)
        if key not in _LENGTHS:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                raw, _ = await asyncio.wait_for(proc.communicate(), 5)
                _LENGTHS[key] = round(float(raw.strip() or 0), 1)
            except Exception:
                _LENGTHS[key] = 0.0
        out.append({"n": i, "name": sound_label(p), "seconds": min(_LENGTHS[key], MAX_SECONDS)})
    return out


class Overlay:
    """Open OBS overlay pages, per streamer (their Discord id), and pushing sounds to them."""

    def __init__(self):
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
        files = sound_files()
        if not files:
            return False, "No sounds have been added yet."
        if number is not None and not 1 <= number <= len(files):
            return False, f"Pick a sound from 1 to {len(files)}."
        if not self.connected(uid):
            return False, "The streamer's OBS overlay isn't open right now."
        pick = files[number - 1] if number else random.choice(files)
        n = files.index(pick) + 1
        event = {"n": n, "name": sound_label(pick), "v": int(pick.stat().st_mtime), "by": by[:40]}
        for q in list(self.clients.get(uid, ())):
            self._put(q, event)
        log.info("Overlay sound #%s (%s) for %s", n, pick.name, uid)
        return True, f"sound #{n}"

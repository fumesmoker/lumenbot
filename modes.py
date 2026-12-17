"""Which game modes a server wants posted automatically."""

MODES = {
    "lol": [
        ("solo", "Ranked Solo/Duo"),
        ("flex", "Ranked Flex"),
        ("normal", "Normals (Draft, Blind, Quickplay, Swiftplay)"),
        ("aram", "ARAM"),
        ("arena", "Arena"),
        ("other", "Other modes (URF, events…)"),
    ],
    "val": [
        ("competitive", "Competitive"),
        ("premier", "Premier"),
        ("unrated", "Unrated"),
        ("swiftplay", "Swiftplay"),
        ("spikerush", "Spike Rush"),
        ("deathmatch", "Deathmatch & Team Deathmatch"),
        ("other", "Other modes (Escalation, Replication…)"),
    ],
}
DEFAULT_MODES = {"lol": ["solo"], "val": ["competitive"]}

_LOL = {420: "solo", 440: "flex", 400: "normal", 430: "normal", 480: "normal", 490: "normal",
        450: "aram", 2400: "aram", 1700: "arena", 1710: "arena"}
_VAL = {"competitive": "competitive", "premier": "premier", "unrated": "unrated", "swiftplay": "swiftplay",
        "spikerush": "spikerush", "deathmatch": "deathmatch", "teamdeathmatch": "deathmatch", "hurm": "deathmatch"}


def mode_key(game: str, m: dict) -> str | None:
    """The mode bucket of a parsed match. None = never post (remakes, custom games)."""
    if game == "lol":
        if m.get("queue") == "Remake" or not m.get("queue_id"):
            return None
        return _LOL.get(m["queue_id"], "other")
    key = (m.get("mode_id") or m.get("queue") or "").lower().replace(" ", "").replace("_", "")
    if key in ("custom", ""):
        return None
    return _VAL.get(key, "other")


def clean(game: str, keys) -> list[str]:
    valid = [k for k, _ in MODES[game]]
    return [k for k in valid if k in set(keys or [])]


def label(game: str, key: str) -> str:
    return dict(MODES[game]).get(key, key)

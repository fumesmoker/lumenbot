"""The one-line game result LumenBot posts in a streamer's Twitch chat when a game ends."""
import time

from modes import mode_key

ROLE_NAMES = {"TOP": "Top", "JUNGLE": "Jungle", "MIDDLE": "Mid", "BOTTOM": "ADC", "UTILITY": "Support"}
POST_MODES = {"solo", "flex", "normal"}     # lane games only: no ARAM / Arena / customs
MAX_AGE = 45 * 60                           # don't post old games after a restart or a long outage


def short(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def should_post(m: dict, now: float | None = None) -> bool:
    if m.get("win") is None or mode_key("lol", m) not in POST_MODES:
        return False
    return (now or time.time()) - m["played_at"] <= MAX_AGE


def result_line(m: dict, puuid: str, champ_name) -> str:
    """e.g. miruku · 🏆 WIN · Sona Support · 0/7/17 · 53% KP · 9.0k dmg · 3.1 vision/min · 24:49 · +19 LP → Emerald II 45 LP"""
    sb = m["scoreboard"]
    me = next(p for p in sb["players"] if p["puuid"] == puuid)
    mins = max(sb["duration"] / 60, 1)
    team_kills = (sb["teams"].get(me["team"]) or {}).get("kills") or sum(
        p["kills"] for p in sb["players"] if p["team"] == me["team"])
    role = ROLE_NAMES.get(m["extra"].get("role", ""), "")
    parts = [f"{me['name']} · {'🏆 WIN' if m['win'] else '💀 LOSS'}",
             f"{champ_name(m['champion'])} {role}".strip(),
             f"{m['kills']}/{m['deaths']}/{m['assists']}"]
    if team_kills:
        parts.append(f"{round(100 * (m['kills'] + m['assists']) / team_kills)}% KP")
    parts.append(f"{short(me['damage'])} dmg")
    parts.append(f"{me['vision'] / mins:.1f} vision/min" if role == "Support" else f"{me['cs'] / mins:.1f} CS/min")
    parts.append(f"{int(sb['duration'] // 60)}:{int(sb['duration'] % 60):02d}")
    if m.get("ranked"):
        d, after = m.get("delta"), m.get("rank_after")
        if d is not None and after:
            over = f" over {m['delta_games']} games" if m.get("delta_games", 1) > 1 else ""
            parts.append(f"{d:+d} LP{over} → {after}")
        elif after:
            parts.append(after)
        if m.get("tier_change"):
            parts.append("⬆️ PROMOTED!" if (d or 0) > 0 else "⬇️ Demoted")
    else:
        parts.append(m["queue"])
    return " · ".join(parts)

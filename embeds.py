"""All the Discord embeds the bot sends."""
import json
from collections import defaultdict
from datetime import datetime, timezone

import discord

from assets import Assets, LOL_ROLES, parse_lol_rank, parse_val_rank

GAME_NAMES = {"lol": "League of Legends", "val": "Valorant"}
UNIT = {"lol": "LP", "val": "RR"}
WIN, LOSS, DRAW = 0x3BA55D, 0xED4245, 0x80848E
BRAND = 0x5865F2
GOLD = 0xF1C40F


# ---------------- small helpers ----------------
def row(r) -> dict:
    """sqlite Row or dict -> plain dict with extra parsed."""
    d = dict(r)
    if isinstance(d.get("extra"), str):
        d["extra"] = json.loads(d["extra"] or "{}")
    d.setdefault("extra", {})
    return d


def bar(value: float, total: float, length: int = 10) -> str:
    filled = 0 if total <= 0 else max(0, min(length, round(length * value / total)))
    return "▰" * filled + "▱" * (length - filled)


def kda(k, d, a) -> str:
    return "Perfect" if d == 0 else f"{(k + a) / d:.2f}"


def delta_str(n: int | None, unit: str, bold: bool = True) -> str:
    if n is None:
        return "—"
    arrow = "▲" if n > 0 else "▼" if n < 0 else "•"
    s = f"{arrow} {'+' if n > 0 else ''}{n} {unit}"
    return f"**{s}**" if bold else s


def result_square(win) -> str:
    return "🟩" if win in (1, True) else "🟥" if win in (0, False) else "⬜"


def form(rows: list[dict], n: int = 10) -> str:
    """Oldest → newest, so it reads left to right."""
    return "".join(result_square(r["win"]) for r in reversed(rows[:n]))


def streak(rows: list[dict]) -> tuple[int, bool | None]:
    """Current streak from newest backwards: (length, won?)."""
    decided = [r for r in rows if r["win"] is not None]
    if not decided:
        return 0, None
    first = bool(decided[0]["win"])
    n = 0
    for r in decided:
        if bool(r["win"]) != first:
            break
        n += 1
    return n, first


def rank_line(game: str, rank_text: str | None) -> str | None:
    """Rank plus a progress bar through the current division."""
    if not rank_text:
        return None
    if game == "lol":
        p = parse_lol_rank(rank_text)
        if not p:
            return rank_text
        tier, div, lp = p
        name = f"{tier.title()} {div}" if div else tier.title()
        if div:
            return f"**{name}** · {lp} LP\n`{bar(lp, 100)}`"
        return f"**{name}** · {lp} LP"
    p = parse_val_rank(rank_text)
    if not p:
        return rank_text
    name, rr = p
    if name.lower().startswith("radiant") or name.lower().startswith("immortal"):
        return f"**{name}** · {rr} RR"
    return f"**{name}** · {rr} RR\n`{bar(rr, 100)}`"


def short_rank(game: str, rank_text: str | None) -> str:
    if not rank_text:
        return "Unranked"
    if game == "lol":
        p = parse_lol_rank(rank_text)
        if p:
            return f"{p[0].title()} {p[1] or ''} {p[2]} LP".replace("  ", " ")
        return rank_text
    return rank_text


def fmt_num(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def ts(unix: int) -> datetime:
    return datetime.fromtimestamp(unix, tz=timezone.utc)


# ---------------- match post ----------------
def match_embed(assets: Assets, game: str, m: dict, acc: dict, discord_id: int,
                history: list[dict]) -> discord.Embed:
    """history = this account's matches, newest first, including m."""
    win = m.get("win")
    color = WIN if win is True else LOSS if win is False else DRAW
    headline = "🏆 VICTORY" if win is True else "💀 DEFEAT" if win is False else "🤝 DRAW"
    ex = m.get("extra") or {}
    champ = assets.pick_name(game, m.get("champion"))
    unit = UNIT[game]

    # describe the game
    bits = [f"**{champ}**"]
    if game == "lol":
        if ex.get("role") in LOL_ROLES:
            bits.append(LOL_ROLES[ex["role"]])
        dur = ex.get("duration", 0)
        bits.append(f"{dur // 60}:{dur % 60:02d}")
    else:
        if ex.get("map"):
            bits.append(ex["map"])
        if ex.get("score"):
            bits.append(ex["score"].replace("-", " – "))
    desc = [" · ".join(bits)]

    upto = [h for h in history if h["played_at"] <= m["played_at"]]
    n, won = streak(upto)
    if n >= 3:
        desc.append(f"🔥 **{n} game win streak!**" if won else f"🧊 {n} game losing streak")

    e = discord.Embed(title=f"{headline}  ·  {m['queue']}", description="\n".join(desc), color=color,
                      timestamp=ts(m["played_at"]))
    rank_after = m.get("rank_after")
    e.set_author(name=f"{acc['name']}#{acc['tag']}", icon_url=assets.rank_icon(game, rank_after))
    if icon := assets.pick_icon(game, m.get("champion")):
        e.set_thumbnail(url=icon)

    k, d, a = m["kills"], m["deaths"], m["assists"]
    e.add_field(name="⚔️ K / D / A", value=f"**{k} / {d} / {a}**\n`{kda(k, d, a)} KDA`")
    if game == "lol":
        mins = max(ex.get("duration", 0) / 60, 1)
        cs = ex.get("cs", 0)
        e.add_field(name="🌾 CS", value=f"**{cs}**\n`{cs / mins:.1f} / min`")
        e.add_field(name="💥 Damage", value=f"**{fmt_num(ex.get('damage', 0))}**\n`{ex.get('damage', 0) / mins:.0f} / min`")
    else:
        e.add_field(name="🎯 ACS", value=f"**{ex.get('acs', 0)}**\n`HS {ex.get('hs', 0)}%`")
        e.add_field(name="🗺️ Score", value=f"**{ex.get('score') or '—'}**")

    if m.get("ranked"):
        val = delta_str(m.get("delta"), unit)
        if m.get("delta_games", 1) > 1:
            val += f"\n`over last {m['delta_games']} games`"
        e.add_field(name=f"📈 {unit}", value=val)
        if line := rank_line(game, rank_after):
            e.add_field(name="🏅 Rank", value=line)
        if m.get("tier_change"):
            old, new = m["tier_change"]
            up = (m.get("delta") or 0) >= 0
            e.add_field(name="🎉 PROMOTED!" if up else "📉 Demoted", inline=False,
                        value=f"{short_rank(game, old)}  ➜  **{short_rank(game, new)}**")
            e.color = GOLD if up else e.color
    if game == "val" and (banner := assets.map_banner(ex.get("map"))):
        e.set_image(url=banner)
    e.set_footer(text=GAME_NAMES[game])
    return e


# ---------------- /stats ----------------
def stats_embed(assets: Assets, game: str, acc, member: discord.abc.User, rows: list[dict],
                period_name: str, current_rank: str | None) -> discord.Embed:
    unit = UNIT[game]
    e = discord.Embed(title=f"📊 {GAME_NAMES[game]} · {period_name}",
                      color=assets.rank_color(game, current_rank) or BRAND)
    e.set_author(name=f"{acc['riot_name']}#{acc['riot_tag']}", icon_url=member.display_avatar.url)
    if icon := assets.rank_icon(game, current_rank):
        e.set_thumbnail(url=icon)

    e.description = rank_line(game, current_rank) or "Unranked"

    if not rows:
        e.add_field(name="No games yet", value="No tracked games in this period. Go queue up! 🎮")
        return e

    n = len(rows)
    wins = sum(1 for r in rows if r["win"] == 1)
    losses = sum(1 for r in rows if r["win"] == 0)
    wr = 100 * wins / max(wins + losses, 1)
    k, d, a = (sum(r[x] for r in rows) for x in ("kills", "deaths", "assists"))

    e.add_field(name="🎮 Games", value=f"**{n}**\n`{wins}W  {losses}L`")
    e.add_field(name="📈 Winrate", value=f"**{wr:.0f}%**\n`{bar(wr, 100)}`")
    e.add_field(name="⚔️ Avg K / D / A", value=f"**{k / n:.1f} / {d / n:.1f} / {a / n:.1f}**\n`{kda(k, d, a)} KDA`")

    ranked = [r for r in rows if r["ranked"]]
    if ranked:
        deltas = [r["delta"] for r in ranked if r["delta"] is not None]
        e.add_field(name=f"💹 Net {unit}", value=f"{delta_str(sum(deltas), unit)}\n`{len(ranked)} ranked games`")
        with_rank = [r for r in ranked if r["rank_after"]]
        if len(with_rank) >= 2 and with_rank[-1]["rank_after"] != with_rank[0]["rank_after"]:
            e.add_field(name="🧗 Progress", inline=False,
                        value=f"{short_rank(game, with_rank[-1]['rank_after'])}  ➜  "
                              f"**{short_rank(game, with_rank[0]['rank_after'])}**")

    s, won = streak(rows)
    streak_txt = (f"\n🔥 {s} win streak" if won else f"\n🧊 {s} loss streak") if s >= 2 else ""
    e.add_field(name="🕑 Recent form", value=form(rows) + streak_txt, inline=False)

    by = defaultdict(lambda: {"g": 0, "w": 0, "k": 0, "d": 0, "a": 0})
    for r in rows:
        c = by[r["champion"]]
        c["g"] += 1
        c["w"] += r["win"] == 1
        c["k"] += r["kills"]; c["d"] += r["deaths"]; c["a"] += r["assists"]
    top3 = sorted(by.items(), key=lambda kv: kv[1]["g"], reverse=True)[:3]
    lines = [f"**{assets.pick_name(game, c)}** · {v['g']}g · {100 * v['w'] / v['g']:.0f}% WR · "
             f"{kda(v['k'], v['d'], v['a'])} KDA" for c, v in top3]
    e.add_field(name="⭐ Most played", value="\n".join(lines), inline=False)

    best = max(rows, key=lambda r: ((r["kills"] + r["assists"]) / max(r["deaths"], 1), r["kills"]))
    e.add_field(name="💎 Best game", inline=False,
                value=f"{result_square(best['win'])} **{assets.pick_name(game, best['champion'])}** "
                      f"`{best['kills']}/{best['deaths']}/{best['assists']}` · "
                      f"{kda(best['kills'], best['deaths'], best['assists'])} KDA · <t:{best['played_at']}:R>")
    e.set_footer(text=f"{GAME_NAMES[game]} · tracked by LumenBot")
    return e


# ---------------- /recent ----------------
def recent_embed(assets: Assets, game: str, acc, member: discord.abc.User, rows: list[dict]) -> discord.Embed:
    unit = UNIT[game]
    lines = []
    for r in rows:
        ex = r["extra"]
        where = f" · {ex['map']}" if ex.get("map") else ""
        delta = f" · {delta_str(r['delta'], unit, bold=False)}" if r["delta"] is not None else ""
        lines.append(
            f"{result_square(r['win'])} **{assets.pick_name(game, r['champion'])}** "
            f"`{r['kills']}/{r['deaths']}/{r['assists']}` · {r['queue']}{where}{delta} · <t:{r['played_at']}:R>")
    wins = sum(1 for r in rows if r["win"] == 1)
    losses = sum(1 for r in rows if r["win"] == 0)
    n = len(rows)
    e = discord.Embed(title=f"🕑 Last {n} game{'s' if n != 1 else ''}  ·  {wins}W {losses}L",
                      description=f"{form(rows)}\n\n" + "\n".join(lines), color=BRAND)
    e.set_author(name=f"{acc['riot_name']}#{acc['riot_tag']}", icon_url=member.display_avatar.url)
    if icon := assets.pick_icon(game, rows[0]["champion"]):
        e.set_thumbnail(url=icon)
    e.set_footer(text=GAME_NAMES[game])
    return e


# ---------------- /leaderboard ----------------
def leaderboard_embed(game: str, period_name: str, board: list[dict]) -> discord.Embed:
    unit = UNIT[game]
    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for i, b in enumerate(board[:15]):
        place = medals[i] if i < 3 else f"`#{i + 1}`"
        wr = 100 * b["wins"] / max(b["games"], 1)
        lines.append(f"{place} **{b['name']}** — {delta_str(b['net'], unit)}\n"
                     f"╰ {short_rank(game, b['rank'])} · {b['games']}g · {wr:.0f}% WR · {b['kda']} KDA")
    e = discord.Embed(title=f"🏆 {GAME_NAMES[game]} Leaderboard", description="\n\n".join(lines), color=GOLD)
    e.set_footer(text=f"{period_name} · ranked games only")
    e.timestamp = discord.utils.utcnow()
    return e


# ---------------- automatic post with scoreboard image ----------------
def match_post_embed(assets: Assets, game: str, entries: list[tuple[dict, dict]],
                     histories: dict[str, list[dict]], has_image: bool) -> discord.Embed:
    """entries = [(acc, match)] for every tracked player of this server in the same game."""
    acc0, m0 = entries[0]
    unit = UNIT[game]
    win = m0.get("win")
    sb = m0.get("scoreboard") or {}
    arena = game == "lol" and sb.get("arena")
    if arena:
        me = next((p for p in sb.get("players", []) if p["puuid"] == acc0["puuid"]), {})
        headline = f"🏟️ #{me.get('placement', '?')} PLACE"
    else:
        headline = "🏆 VICTORY" if win is True else "💀 DEFEAT" if win is False else "🤝 DRAW"
    color = WIN if win is True else LOSS if win is False else DRAW
    if any(m.get("tier_change") and (m.get("delta") or 0) >= 0 for _, m in entries):
        color = GOLD

    lines = []
    for acc, m in entries:
        k, d, a = m["kills"], m["deaths"], m["assists"]
        parts = [f"{result_square(m.get('win'))} **{acc['name']}**#{acc['tag']}",
                 f"**{assets.pick_name(game, m.get('champion'))}**", f"`{k}/{d}/{a}`"]
        if m.get("ranked") and m.get("delta") is not None:
            parts.append(delta_str(m["delta"], unit))
        lines.append("  ·  ".join(parts))
        sub = []
        if m.get("ranked") and m.get("rank_after"):
            sub.append(f"🏅 {short_rank(game, m['rank_after'])}")
        if m.get("delta_games", 1) > 1:
            sub.append(f"over last {m['delta_games']} games")
        if m.get("tier_change"):
            old, new = m["tier_change"]
            up = (m.get("delta") or 0) >= 0
            sub.append(f"🎉 **Promoted to {short_rank(game, new)}!**" if up else f"📉 Demoted to {short_rank(game, new)}")
        hist = histories.get(acc["puuid"], [])
        n, won = streak([h for h in hist if h["played_at"] <= m["played_at"]])
        if n >= 3:
            sub.append(f"🔥 {n} win streak" if won else f"🧊 {n} loss streak")
        if sub:
            lines.append("╰ " + "  ·  ".join(sub))
    e = discord.Embed(title=f"{headline}  ·  {m0['queue']}", description="\n".join(lines), color=color,
                      timestamp=ts(m0["played_at"]))
    e.set_author(name=f"{acc0['name']}#{acc0['tag']}",
                 icon_url=assets.rank_icon(game, m0.get("rank_after")))
    if icon := assets.pick_icon(game, m0.get("champion")):
        e.set_thumbnail(url=icon)
    if has_image:
        e.set_image(url="attachment://scoreboard.png")
    ex = m0.get("extra") or {}
    if game == "lol":
        dur = ex.get("duration", 0)
        e.set_footer(text=f"League of Legends  ·  {dur // 60}:{dur % 60:02d}")
    else:
        e.set_footer(text=f"Valorant  ·  {ex.get('map', '')}  ·  {ex.get('score', '')}".rstrip(" ·"))
    return e

"""Small talk for when someone tags LumenBot with a message ("@LumenBot hi", "how are you", ...).

reply(text, ctx) returns a text answer, CARD to show the info card instead, or a fallback line.
Rule-based on purpose: instant, free and predictable. ctx gives the bits of real data some answers use.
"""
import random
import re

import chatfilter

CARD = object()       # "show the help card"

_R = lambda *ps: re.compile("|".join(ps), re.IGNORECASE)

# (pattern, replies). The first pattern that matches wins, so specific ones come first.
RULES = [
    ("help", _R(r"\bhelp\b", r"\bcommands?\b", r"what can (?:you|u) do", r"how (?:do|does) (?:i|you|this) (?:use|work)"), None),
    ("myrank", _R(r"\b(?:what'?s|whats|what is|show|check|tell me)\b.*\bmy (?:rank|elo|lp|rr)\b", r"^my (?:rank|elo)\b",
                  r"\bam i (?:good|bad|hardstuck|washed)\b", r"\bmy elo\b"), None),
    ("doing", _R(r"\bwhat(?:'?s| is| are)? (?:you|u|ya) (?:doing|up to|been up to)\b", r"\bwyd\b", r"\bwhat'?s up\b", r"\bwassup\b", r"\bsup\b\??$"), None),
    ("howareyou", _R(r"\bhow (?:are|r) (?:you|u|ya)\b", r"\bhru\b", r"\bhow'?s it going\b", r"\bhow (?:you|u) doing\b",
                     r"\bhow'?s (?:your|ur) day\b", r"\byou (?:good|ok|okay|alright)\b"),
     ["I'm doing great, {name}! Just watching scoreboards roll in 📊 How about you?",
      "All systems green ✅ Fed, warded and ready. How are you doing, {name}?",
      "Living the dream: no ping, no tilt, just stats. You good, {name}?",
      "Better now that you're here, {name} 😎 How's the climb going?"]),
    ("who", _R(r"\bwho (?:are|r) (?:you|u)\b", r"\bwhat (?:are|r) (?:you|u)\b", r"\bwho made (?:you|u)\b", r"\bare (?:you|u) (?:a )?(?:bot|human|real|ai)\b"),
     ["I'm LumenBot 🤖 I track League and Valorant games for this server and post the scoreboard the moment a game ends.",
      "A bot with one job: watching your ranked games so you don't have to screenshot them 📸 Tag me with `help` to see what I can do.",
      "100% bot, 0% tilt. I post games, keep the leaderboard, and run the daily skin guess 🎨"]),
    ("greeting", _R(r"^(?:hi+|hello+|hey+|heya|hiya|yo+|howdy|hola|ello|oi|greetings|morning|evening|good (?:morning|afternoon|evening|day))\b"),
     ["Hey {name}! 👋", "Hi {name}! Ready to climb? 🧗", "Yo {name} 😄 What's up?", "Hello {name}! Good to see you 👋",
      "Heyy {name}! Queue up, I'm watching 👀"]),
    ("thanks", _R(r"\b(?:thanks|thank (?:you|u)|thx|ty|tysm|cheers|appreciate)\b"),
     ["Anytime, {name}! 💙", "No problem! Happy to help 😊", "You got it, {name} 🙌", "Glad I could help!"]),
    ("love", _R(r"\b(?:good bot|best bot|love (?:you|u)|ily|you'?re (?:the best|awesome|great|cool)|nice bot)\b"),
     ["Aww, thanks {name}! 💙", "Stop, I'm blushing 🤖💙", "Best bot for the best server 😎", "*happy beep boop* 💙"]),
    ("insult", _R(r"\b(?:bad bot|you suck|u suck|trash bot|stupid bot|useless|garbage)\b"),
     ["Ouch 😢 I'll try harder. Probably a jungle diff.", "Rude. I'm telling the leaderboard 📉", "Report me then, I'm used to it 😔",
      "I'm just the messenger, {name}. Blame your teammates 🙃"]),
    ("gg", _R(r"^\s*gg\b", r"\bggwp\b", r"\bgg wp\b", r"\bwe won\b", r"\bi won\b"),
     ["GG WP! 🏆", "GG! Was it a hard carry? 💪", "GGs {name}! Run `/lastgame` and let's see the damage 📊"]),
    ("lost", _R(r"\bi lost\b", r"\bwe lost\b", r"\blose streak\b", r"\blosing streak\b", r"\bi'?m tilted\b", r"\btilted\b", r"\bff\b"),
     ["Unlucky {name} 😔 Shake it off, the next one's yours.", "Take a breather, grab some water, then go again 💧",
      "Losses happen. Mute all, play your game 🔇", "It's never your fault, {name}. Probably the jungler 🌲"]),
    ("onemore", _R(r"\bone more\b", r"\bshould i (?:play|queue|keep)\b", r"\bshould i go to (?:bed|sleep)\b"),
     ["One more game™ 😏 You know how this ends.", "If you're tilted: sleep. If you're winning: one more 😎",
      "Go to bed, {name}. The ladder will still be there tomorrow 🛏️"]),
    ("joke", _R(r"\bjoke\b", r"\bmake me laugh\b", r"\bsay something funny\b"),
     ["Why did the jungler cross the map? To not gank your lane 🌲", "My favourite champion? Whoever's winning lane 😌",
      "I'd tell you a Valorant joke, but you'd just peek it alone and die 💀",
      "My support friend says they 'enable the team'. Their K/D/A says 0/9/27 😇",
      "Why don't junglers ever get lost? They don't. They just don't come 🙃"]),
    ("bye", _R(r"\b(?:bye+|goodbye|cya|see (?:you|ya|u)|later|gn|good ?night|night night)\b"),
     ["See you, {name}! 👋", "Bye {name}! Go get that LP 📈", "Night {name} 🌙 I'll keep watching the games.", "Later! 👋"]),
    ("coin", _R(r"\b(?:flip a coin|coin ?flip|heads or tails)\b"), "coin"),
    ("roll", _R(r"\broll(?: a)? (?:dice|die|d6)\b", r"^roll\b"), "roll"),
    ("best", _R(r"\bwho'?s (?:the )?(?:best|goat|top)\b", r"\bbest player\b"),
     ["Check `/leaderboard`. The numbers don't lie 📈", "You, obviously, {name} 😉 (`/leaderboard` might disagree)"]),
]

FALLBACK = [
    "I'm a stats bot, not much of a talker 😅 Tag me with `help` to see what I can do.",
    "Hmm, I didn't catch that, {name}. Try `@LumenBot help` 🤖",
    "Beep boop? 🤖 I'm better with scoreboards than small talk. Try `/stats`!",
    "Not sure what you mean, but I'll keep watching your games 👀",
]
HATE = ["Let's keep it friendly here 🙂", "Not cool. Let's keep chat friendly 🙂"]


def clean_text(content: str) -> str:
    """Drop user/role/channel mentions and extra spaces."""
    return " ".join(re.sub(r"<[@#][!&]?\d+>", " ", content).split())


def classify(text: str) -> str | None:
    for name, pattern, _ in RULES:
        if pattern.search(text):
            return name
    return None


def reply(content: str, ctx: dict):
    """ctx: name, rank_lines (list of 'LoL Player#EUW · Emerald I 28 LP'), players (int), last_game_ago (str or None)."""
    text = clean_text(content)
    name = ctx.get("name", "there")
    if not text:
        return CARD
    if not chatfilter.is_clean(text):
        return random.choice(HATE)
    kind = classify(text)
    if kind == "help":
        return CARD
    if kind == "myrank":
        lines = ctx.get("rank_lines") or []
        if not lines:
            return f"You haven't linked an account here yet, {name}. Use `/link lol` or `/link valorant` and I'll start tracking 📈"
        return f"Here's where you're at, {name}:\n" + "\n".join(f"• {l}" for l in lines)
    if kind == "doing":
        players = ctx.get("players", 0)
        last = ctx.get("last_game_ago")
        base = random.choice(["Just watching the ladder 👀", "Keeping an eye on everyone's games 📊", "Refreshing match history, as usual 🔄"])
        extra = f" I'm tracking {players} player{'s' if players != 1 else ''} in this server" if players else ""
        extra += f", and the last game ended {last}." if (players and last) else ("." if players else "")
        return f"{base}{extra} What about you, {name}?"
    if kind == "coin":
        return f"🪙 {random.choice(['Heads', 'Tails'])}!"
    if kind == "roll":
        return f"🎲 You rolled a **{random.randint(1, 6)}**!"
    if kind:
        replies = next(r for n, _, r in RULES if n == kind)
        return random.choice(replies).format(name=name)
    return random.choice(FALLBACK).format(name=name)

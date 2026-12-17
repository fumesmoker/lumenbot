"""What the coin shop sells. Prices are in coins (you earn 1 per daily skin solved)."""

ITEMS = {
    "hint": {"emoji": "💡", "name": "Hint token", "price": 3, "max": 10, "column": "hints",
             "desc": "Use one in a skin round. On step 1 it reveals the champion's letters and class, "
                     "and on step 2 it removes two wrong skins. One per round."},
    "freeze": {"emoji": "🧊", "name": "Streak freeze", "price": 5, "max": 3, "column": "freezes",
               "desc": "Protects your 🔥 daily streak if you miss a day. It's used automatically, one per missed day."},
}

TITLES = {
    "rookie": {"emoji": "🌱", "name": "Rookie", "price": 2},
    "sharp": {"emoji": "🎯", "name": "Sharpshooter", "price": 5},
    "onfire": {"emoji": "🔥", "name": "On Fire", "price": 8},
    "connoisseur": {"emoji": "👑", "name": "Skin Connoisseur", "price": 15},
    "goat": {"emoji": "🐐", "name": "The GOAT", "price": 30},
}


def title_text(key: str | None) -> str:
    t = TITLES.get(key or "")
    return f"{t['emoji']} {t['name']}" if t else ""


def with_title(name: str, key: str | None) -> str:
    """'Nova' -> 'Nova · 👑 Skin Connoisseur' (plain text, safe for embeds)."""
    t = title_text(key)
    return f"{name} · {t}" if t else name

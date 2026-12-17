"""Hateful-language filter for everything LumenBot says in Twitch chat.

Custom commands and timed messages that contain slurs or hateful phrases can't be saved, and every
message the bot sends is checked again (a viewer's name or a Riot ID can end up in a reply too).

Matching works on a normalised copy of the text: lower case, accents removed, look-alike characters
mapped back to letters (n1gg3r, f@g), repeated letters allowed (niiiggg), and punctuation between
letters ignored (f.a.g). Short words that are also parts of normal words ("spic" in "spice") only
match as whole words. The normalised copy is the same length as the original, so matches can be
masked in place.
"""
import re
import unicodedata

# Look-alike characters -> letters. One character in, one character out (keeps positions).
LEET = str.maketrans({"0": "o", "1": "i", "!": "i", "|": "i", "3": "e", "4": "a", "@": "a", "5": "s",
                      "$": "s", "7": "t", "9": "g", "6": "g", "8": "b", "+": "t", "€": "e", "¡": "i"})

# Matched anywhere, even inside other words: long and unambiguous.
ANYWHERE = [
    "nigger", "nigga", "niglet", "faggot", "faggit", "fagot", "tranny", "trannies", "shemale",
    "sandnigger", "wetback", "raghead", "towelhead", "porchmonkey", "junglebunny", "golliwog",
    "kikes", "chinks", "retards", "spics",
]
# Matched only as whole words (they're also pieces of normal words), plurals and -ed/-ing included.
WHOLE_WORD = [
    "fag", "fags", "dyke", "kike", "spic", "chink", "coon", "gook", "beaner", "paki", "retard",
    "retarded", "mongoloid", "kys", "rape", "rapist", "nazi", "zipperhead", "gypo", "gyppo",
]
# Phrases, matched on the original text with flexible spacing.
PHRASES = [
    r"kill\s*(?:your|ur|yo)\s*self", r"go\s+die", r"heil\s+hitler", r"sieg\s+heil", r"gas\s+the\s+jews",
    r"white\s+power", r"(?<![a-z])k[\W_]*y[\W_]*s(?![a-z])", r"\b14\s*/?\s*88\b", r"\b1488\b", r"hang\s+yourself", r"neck\s+yourself",
]

SEP_ANY = r"[\W_]*"            # anything but letters/digits between letters (allows spaces)
SEP_WORD = r"[^\w\s]*"         # punctuation only between letters, for whole-word terms


def _pattern(term: str, sep: str) -> str:
    return sep.join(f"{re.escape(ch)}+" for ch in term)


_ANY_RE = re.compile("|".join(_pattern(t, SEP_ANY) for t in sorted(ANYWHERE, key=len, reverse=True)))
_WORD_RE = re.compile(r"(?<![a-z])(?:" + "|".join(_pattern(t, SEP_WORD) for t in sorted(WHOLE_WORD, key=len, reverse=True))
                      + r")(?:s|z|es|ed|ing|y)?(?![a-z])")
_PHRASE_RE = re.compile("|".join(PHRASES), re.IGNORECASE)


def _normalise(text: str) -> str:
    out = []
    for ch in text.lower():
        base = unicodedata.normalize("NFKD", ch)[:1] or ch      # é -> e, keeps one char per char
        out.append(base)
    return "".join(out).translate(LEET)


def find(text: str) -> list[tuple[int, int]]:
    """Spans of hateful language in text (positions in the original string)."""
    if not text:
        return []
    norm = _normalise(text)
    spans = [m.span() for m in _ANY_RE.finditer(norm)]
    spans += [m.span() for m in _WORD_RE.finditer(norm)]
    spans += [m.span() for m in _PHRASE_RE.finditer(text)]
    return sorted(s for s in spans if s[1] > s[0])


def is_clean(text: str) -> bool:
    return not find(text)


def mask(text: str) -> str:
    """Replace every match with asterisks, keeping spaces so the rest of the message reads normally."""
    spans = find(text)
    if not spans:
        return text
    chars = list(text)
    for a, b in spans:
        for i in range(a, b):
            if not chars[i].isspace():
                chars[i] = "*"
    return "".join(chars)


BLOCKED_MESSAGE = ("That has language LumenBot won't send (slurs or hateful words), so it wasn't saved. "
                   "Please reword it.")

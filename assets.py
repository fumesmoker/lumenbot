"""Game art lookups: champion/agent icons, rank emblems, map banners, tier colours.

Loaded once at startup from Riot's Data Dragon, CommunityDragon and valorant-api.com.
If a source is down, lookups return None and embeds simply skip the picture.
"""
import logging
import re

import aiohttp

log = logging.getLogger("lumenbot.assets")

LOL_TIER_COLORS = {
    "IRON": 0x6B5B57, "BRONZE": 0x9C6B4E, "SILVER": 0x9AA9B5, "GOLD": 0xD9A441,
    "PLATINUM": 0x3FB3A6, "EMERALD": 0x1FA67A, "DIAMOND": 0x5B8DEF, "MASTER": 0xA055C9,
    "GRANDMASTER": 0xD8413F, "CHALLENGER": 0xF2C75C,
}
LOL_ROLES = {"TOP": "Top", "JUNGLE": "Jungle", "MIDDLE": "Mid", "BOTTOM": "ADC", "UTILITY": "Support"}

LOL_RANK_RE = re.compile(r"^([A-Za-z]+)(?: (IV|III|II|I))? (-?\d+) LP")
VAL_RANK_RE = re.compile(r"^(.+?) \((-?\d+) RR\)")


def parse_lol_rank(text: str | None):
    """'Gold II 45 LP' -> ('GOLD', 'II', 45)"""
    m = LOL_RANK_RE.match(text or "")
    return (m.group(1).upper(), m.group(2), int(m.group(3))) if m else None


def parse_val_rank(text: str | None):
    """'Gold 2 (45 RR)' -> ('Gold 2', 45)"""
    m = VAL_RANK_RE.match(text or "")
    return (m.group(1), int(m.group(2))) if m else None


class Assets:
    def __init__(self):
        self.lol_version = None
        self.champs: dict[str, tuple[str, str]] = {}   # lower id/name -> (id, display name)
        self.agents: dict[str, str] = {}               # lower name -> icon
        self.maps: dict[str, str] = {}                 # lower name -> wide banner
        self.map_splashes: dict[str, str] = {}         # lower name -> full splash art
        self.val_tiers: dict[str, tuple[str, int]] = {}  # 'GOLD 2' -> (icon, colour)
        self.val_tier_num: dict[int, str] = {}         # 14 -> small icon
        self.spells: dict[int, str] = {}               # 4 -> 'SummonerFlash'
        self.runes: dict[int, str] = {}                # perk id -> icon url
        self.champ_by_key: dict[int, str] = {}         # 222 -> 'Jinx'
        self.rune_names: dict[int, str] = {}           # 8005 -> 'Press the Attack', 8000 -> 'Precision'
        self.rune_names.update({5001: "Health Scaling", 5002: "Armor", 5003: "Magic Resist", 5005: "Attack Speed",
                                5007: "Ability Haste", 5008: "Adaptive Force", 5010: "Move Speed",
                                5011: "Health", 5013: "Tenacity and Slow Resist"})

    async def load(self, session: aiohttp.ClientSession):
        async def get(url):
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as r:
                r.raise_for_status()
                return await r.json(content_type=None)

        try:
            self.lol_version = (await get("https://ddragon.leagueoflegends.com/api/versions.json"))[0]
            data = await get(f"https://ddragon.leagueoflegends.com/cdn/{self.lol_version}/data/en_US/champion.json")
            for cid, c in data["data"].items():
                self.champs[cid.lower()] = (cid, c["name"])
                self.champs[c["name"].lower()] = (cid, c["name"])
                self.champ_by_key[int(c["key"])] = c["name"]
            v = self.lol_version
            spells = await get(f"https://ddragon.leagueoflegends.com/cdn/{v}/data/en_US/summoner.json")
            self.spells = {int(sp["key"]): sp["id"] for sp in spells["data"].values()}
            for style in await get(f"https://ddragon.leagueoflegends.com/cdn/{v}/data/en_US/runesReforged.json"):
                self.rune_names[style["id"]] = style["name"]
                for slot in style["slots"]:
                    for rune in slot["runes"]:
                        self.runes[rune["id"]] = f"https://ddragon.leagueoflegends.com/cdn/img/{rune['icon']}"
                        self.rune_names[rune["id"]] = rune["name"]
        except Exception as ex:
            log.warning("Couldn't load LoL champion data: %s", ex)
        try:
            for a in (await get("https://valorant-api.com/v1/agents?isPlayableCharacter=true"))["data"]:
                self.agents[a["displayName"].lower()] = a["displayIcon"]
            for m in (await get("https://valorant-api.com/v1/maps"))["data"]:
                if m.get("listViewIcon"):
                    self.maps[m["displayName"].lower()] = m["listViewIcon"]
                if m.get("splash"):
                    self.map_splashes.setdefault(m["displayName"].lower(), m["splash"])
            tiers = (await get("https://valorant-api.com/v1/competitivetiers"))["data"][-1]["tiers"]
            for t in tiers:
                if t.get("smallIcon"):
                    color = int((t.get("color") or "ffffffff")[:6], 16)
                    self.val_tiers[t["tierName"].upper()] = (t["largeIcon"] or t["smallIcon"], color)
                    self.val_tier_num[int(t["tier"])] = t["smallIcon"]
        except Exception as ex:
            log.warning("Couldn't load Valorant asset data: %s", ex)
        log.info("Assets loaded: %d champions, %d spells, %d runes, %d agents, %d maps, %d VAL tiers",
                 len({c[0] for c in self.champs.values()}), len(self.spells), len(self.runes),
                 len(self.agents), len(self.maps), len(self.val_tiers))

    # ---------- League ----------
    def champ_name(self, name: str | None) -> str:
        c = self.champs.get((name or "").lower())
        return c[1] if c else (name or "?")

    def champ_icon(self, name: str | None) -> str | None:
        c = self.champs.get((name or "").lower())
        if not c or not self.lol_version:
            return None
        return f"https://ddragon.leagueoflegends.com/cdn/{self.lol_version}/img/champion/{c[0]}.png"

    def item_icon(self, item_id: int) -> str | None:
        if not item_id or not self.lol_version:
            return None
        return f"https://ddragon.leagueoflegends.com/cdn/{self.lol_version}/img/item/{item_id}.png"

    def spell_icon(self, spell_id: int) -> str | None:
        sid = self.spells.get(spell_id)
        if not sid or not self.lol_version:
            return None
        return f"https://ddragon.leagueoflegends.com/cdn/{self.lol_version}/img/spell/{sid}.png"

    def rune_icon(self, perk_id: int) -> str | None:
        return self.runes.get(perk_id)

    def val_tier_icon(self, tier: int) -> str | None:
        return self.val_tier_num.get(tier) if tier and tier > 2 else None

    @staticmethod
    def lol_rank_icon(rank_text: str | None) -> str | None:
        p = parse_lol_rank(rank_text)
        if not p:
            return None
        # Tightly-cropped crest (the big ranked-emblem art is mostly empty space).
        return ("https://raw.communitydragon.org/latest/plugins/rcp-fe-lol-shared-components/global/"
                f"default/{p[0].lower()}.png")

    @staticmethod
    def lol_rank_color(rank_text: str | None) -> int | None:
        p = parse_lol_rank(rank_text)
        return LOL_TIER_COLORS.get(p[0]) if p else None

    # ---------- Valorant ----------
    def agent_icon(self, name: str | None) -> str | None:
        return self.agents.get((name or "").lower())

    def map_banner(self, name: str | None) -> str | None:
        return self.maps.get((name or "").lower())

    def map_splash(self, name: str | None) -> str | None:
        return self.map_splashes.get((name or "").lower())

    def val_rank_icon(self, rank_text: str | None) -> str | None:
        p = parse_val_rank(rank_text)
        t = self.val_tiers.get(p[0].upper()) if p else None
        return t[0] if t else None

    def val_rank_color(self, rank_text: str | None) -> int | None:
        p = parse_val_rank(rank_text)
        t = self.val_tiers.get(p[0].upper()) if p else None
        return t[1] if t else None

    # ---------- shared ----------
    def pick_icon(self, game: str, champion: str | None) -> str | None:
        return self.champ_icon(champion) if game == "lol" else self.agent_icon(champion)

    def pick_name(self, game: str, champion: str | None) -> str:
        return self.champ_name(champion) if game == "lol" else (champion or "?")

    def rank_icon(self, game: str, rank_text: str | None) -> str | None:
        return self.lol_rank_icon(rank_text) if game == "lol" else self.val_rank_icon(rank_text)

    def rank_color(self, game: str, rank_text: str | None) -> int | None:
        return self.lol_rank_color(rank_text) if game == "lol" else self.val_rank_color(rank_text)

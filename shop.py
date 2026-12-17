"""/shop: a button-driven coin shop embed (boosts + titles)."""
import discord
from discord import app_commands

from catalog import ITEMS, TITLES, title_text

GOLD_C, WIN_C, LOSS_C = 0xF7C948, 0x3BA55D, 0xED4245
COIN = "🪙"


def shop_embed(user: discord.abc.User, w: dict, tab: str, flash: tuple[bool, str] | None = None) -> discord.Embed:
    color = GOLD_C if flash is None else (WIN_C if flash[0] else LOSS_C)
    e = discord.Embed(title="🛒 LumenBot Shop", color=color,
                      description=f"Balance: **{COIN} {w['coins']:,}**"
                                  + (f"  ·  Title: **{title_text(w['title'])}**" if w.get("title") else ""))
    e.set_author(name=user.display_name, icon_url=user.display_avatar.url)
    if flash:
        e.description = f"{flash[1]}\n\n" + e.description
    if tab == "boosts":
        for key, it in ITEMS.items():
            have = w.get(it["column"], 0)
            e.add_field(name=f"{it['emoji']} {it['name']} · {COIN} {it['price']}",
                        value=f"{it['desc']}\n*You have **{have}** / {it['max']}*", inline=False)
    else:
        lines = []
        for key, t in TITLES.items():
            if key == w.get("title"):
                state = "⭐ **Equipped**"
            elif key in w["titles"]:
                state = "✅ Owned"
            else:
                state = f"{COIN} {t['price']}"
            lines.append(f"{t['emoji']} **{t['name']}** — {state}")
        e.add_field(name="🏷️ Titles", value="\n".join(lines), inline=False)
        e.add_field(name="Where titles show", value="Next to your name in `/wallet`, `/game top`, daily skin "
                                                    "results and the dashboard leaderboards.", inline=False)
    e.set_footer(text="Earn 1 coin for each daily skin you solve · /game dailyskin")
    return e


class ShopView(discord.ui.View):
    def __init__(self, db, user: discord.abc.User, tab: str = "boosts"):
        super().__init__(timeout=300)
        self.db, self.user, self.tab = db, user, tab
        self.build()

    def build(self):
        self.clear_items()
        w = self.db.wallet(self.user.id)
        for key, label, emoji in (("boosts", "Boosts", "⚡"), ("titles", "Titles", "🏷️")):
            b = discord.ui.Button(label=label, emoji=emoji, row=0,
                                  style=discord.ButtonStyle.primary if self.tab == key else discord.ButtonStyle.secondary)
            b.callback = self._switch(key)
            self.add_item(b)
        if self.tab == "boosts":
            for key, it in ITEMS.items():
                full = w.get(it["column"], 0) >= it["max"]
                b = discord.ui.Button(label=f"Buy {it['name']} · {it['price']}", emoji=it["emoji"], row=1,
                                      style=discord.ButtonStyle.success,
                                      disabled=full or w["coins"] < it["price"])
                b.callback = self._buy_item(key)
                self.add_item(b)
        else:
            for i, (key, t) in enumerate(TITLES.items()):
                if key == w.get("title"):
                    b = discord.ui.Button(label=t["name"], emoji="⭐", style=discord.ButtonStyle.primary,
                                          disabled=True, row=1 + i // 3)
                elif key in w["titles"]:
                    b = discord.ui.Button(label=f"Equip {t['name']}", emoji=t["emoji"],
                                          style=discord.ButtonStyle.secondary, row=1 + i // 3)
                    b.callback = self._equip(key)
                else:
                    b = discord.ui.Button(label=f"{t['name']} · {t['price']}", emoji=t["emoji"],
                                          style=discord.ButtonStyle.success, row=1 + i // 3,
                                          disabled=w["coins"] < t["price"])
                    b.callback = self._buy_title(key)
                self.add_item(b)
            if w.get("title"):
                b = discord.ui.Button(label="Remove title", emoji="✖️", style=discord.ButtonStyle.danger, row=3)
                b.callback = self._equip(None)
                self.add_item(b)

    async def interaction_check(self, inter: discord.Interaction) -> bool:
        if inter.user.id != self.user.id:
            await inter.response.send_message("This isn't your shop. Open your own with `/shop`.", ephemeral=True)
            return False
        return True

    async def refresh(self, inter: discord.Interaction, flash=None):
        self.build()
        await inter.response.edit_message(embed=shop_embed(self.user, self.db.wallet(self.user.id), self.tab, flash),
                                          view=self)

    def _switch(self, tab):
        async def cb(inter: discord.Interaction):
            self.tab = tab
            await self.refresh(inter)
        return cb

    def _buy_item(self, key):
        async def cb(inter: discord.Interaction):
            it = ITEMS[key]
            res = self.db.buy_item(self.user.id, it["column"], it["price"], it["max"])
            flash = {"ok": (True, f"✅ Bought a **{it['emoji']} {it['name']}** for {COIN} {it['price']}."),
                     "poor": (False, f"❌ You need {COIN} {it['price']} for that."),
                     "full": (False, f"❌ You can hold at most {it['max']} of those.")}[res]
            await self.refresh(inter, flash)
        return cb

    def _buy_title(self, key):
        async def cb(inter: discord.Interaction):
            t = TITLES[key]
            res = self.db.buy_title(self.user.id, key, t["price"])
            flash = {"ok": (True, f"✅ Unlocked and equipped **{t['emoji']} {t['name']}**!"),
                     "poor": (False, f"❌ You need {COIN} {t['price']} for that title."),
                     "owned": (False, "You already own that title.")}[res]
            await self.refresh(inter, flash)
        return cb

    def _equip(self, key):
        async def cb(inter: discord.Interaction):
            self.db.equip_title(self.user.id, key)
            flash = (True, f"⭐ Now wearing **{title_text(key)}**.") if key else (True, "Title removed.")
            await self.refresh(inter, flash)
        return cb


def register(tree: app_commands.CommandTree, db):
    @tree.command(name="shop", description="Spend your coins on hints, streak freezes and titles")
    async def shop(inter: discord.Interaction):
        await inter.response.send_message(embed=shop_embed(inter.user, db.wallet(inter.user.id), "boosts"),
                                          view=ShopView(db, inter.user), ephemeral=True)

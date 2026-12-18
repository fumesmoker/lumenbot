"""Channel-points redeem for jumpscare sounds.

The streamer allows LumenBot to manage their channel-point rewards (Twitch scope channel:manage:redemptions).
LumenBot then creates a "PlaySound (number)" reward on their channel, and Twitch tells the website about every
redemption through an EventSub webhook (/twitch/eventsub). The bot plays the sound through the streamer's OBS
overlay and marks the redemption as done, or refunds the points if the sound couldn't play (OBS closed, sounds off).

Twitch only lets an app refund redemptions of rewards that the same app created, which is why the bot makes the reward.
"""
import asyncio
import calendar
import hashlib
import hmac
import json
import logging
import random
import re
import secrets
import time
from collections import deque

import aiohttp

from sounds import channel_sounds

log = logging.getLogger("lumenbot.rewards")

HELIX = "https://api.twitch.tv/helix"
TOKEN_URL = "https://id.twitch.tv/oauth2/token"
VALIDATE_URL = "https://id.twitch.tv/oauth2/validate"
REVOKE_URL = "https://id.twitch.tv/oauth2/revoke"
SCOPE = "channel:manage:redemptions"
SUB_TYPE = "channel.channel_points_custom_reward_redemption.add"

DEFAULTS = {"title": "PlaySound (number)", "cost": 500, "cooldown": 30, "ask_number": True, "per_stream": 0, "per_user": 0}
COOLDOWNS = [0, 10, 30, 60, 120, 300, 600, 1800, 3600]
COLOR = "#E8B04B"


class RewardError(Exception):
    """A problem to show the streamer as it is."""


def prompt_for(count: int) -> str:
    if count:
        return f"Type a sound number from 1 to {count}. Anything else plays a random sound."
    return "Type a sound number. Anything else plays a random sound."


def pick_number(text: str | None, count: int) -> int | None:
    """The first whole number in what the viewer typed, if it's a sound; None means a random one."""
    m = re.search(r"\d+", text or "")
    if m and 1 <= int(m.group()) <= count:
        return int(m.group())
    return None


def check_signature(secret: str, headers, body: bytes) -> bool:
    """Twitch signs every webhook: HMAC-SHA256 over message id + timestamp + body."""
    mid = headers.get("Twitch-Eventsub-Message-Id", "")
    ts = headers.get("Twitch-Eventsub-Message-Timestamp", "")
    sig = headers.get("Twitch-Eventsub-Message-Signature", "")
    if not (mid and ts and sig and secret):
        return False
    want = "sha256=" + hmac.new(secret.encode(), mid.encode() + ts.encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, sig)


class Rewards:
    def __init__(self, bot):
        self.bot = bot
        self.db = bot.db
        self.seen: deque[str] = deque(maxlen=500)      # webhook message ids already handled (Twitch may resend)
        self.task: asyncio.Task | None = None

    # ---------------- plumbing ----------------
    @property
    def auth(self):
        return self.bot.twitch_auth

    @property
    def s(self) -> aiohttp.ClientSession:
        return self.bot.session

    @property
    def callback_url(self) -> str:
        import os
        return os.getenv("PUBLIC_URL", "").rstrip("/") + "/twitch/eventsub"

    @property
    def secret(self) -> str:
        sec = self.db.kv_get("eventsub_secret")
        if not sec:
            sec = secrets.token_hex(32)
            self.db.kv_set("eventsub_secret", sec)
        return sec

    def start(self):
        if not self.task:
            self.task = asyncio.create_task(self.upkeep_loop())

    async def _refresh(self, row) -> str | None:
        if not row["refresh_token"]:
            return None
        async with self.s.post(TOKEN_URL, data={
                "client_id": self.auth.client_id, "client_secret": self.auth.client_secret,
                "grant_type": "refresh_token", "refresh_token": row["refresh_token"]}) as r:
            tok = await r.json(content_type=None)
            if r.status != 200:
                log.info("Reward token for %s can't be refreshed (%s); the streamer needs to allow it again.",
                         row["discord_id"], r.status)
                self.db.reward_tokens_lost(row["discord_id"])
                return None
        self.db.reward_tokens(row["discord_id"], tok["access_token"], tok.get("refresh_token") or row["refresh_token"])
        return tok["access_token"]

    async def helix(self, row, method: str, path: str, params=None, body=None, retry=True):
        """A Helix call with the streamer's token, refreshing it once if it expired. Returns (status, json)."""
        token = row["access_token"]
        if not token:
            raise RewardError("LumenBot isn't allowed to manage your channel points any more. Allow it again.")
        async with self.s.request(method, HELIX + path, params=params, json=body, headers={
                "Authorization": f"Bearer {token}", "Client-Id": self.auth.client_id}) as r:
            data = await r.json(content_type=None) if r.status != 204 else {}
            status = r.status
        if status == 401 and retry:
            if await self._refresh(row):
                return await self.helix(self.db.reward_get(row["discord_id"]), method, path, params, body, retry=False)
            raise RewardError("LumenBot isn't allowed to manage your channel points any more. Allow it again.")
        return status, data or {}

    async def app_helix(self, method: str, path: str, params=None, body=None):
        token = await self.auth.app_token()
        if not token:
            return 0, {}
        async with self.s.request(method, HELIX + path, params=params, json=body, headers={
                "Authorization": f"Bearer {token}", "Client-Id": self.auth.client_id}) as r:
            data = await r.json(content_type=None) if r.status != 204 else {}
            if r.status == 401:
                self.auth._app = None
            return r.status, data or {}

    @staticmethod
    def _twitch_error(status: int, data: dict) -> RewardError:
        msg = str(data.get("message", ""))
        if status == 403 and ("affiliate" in msg.lower() or "partner" in msg.lower()):
            return RewardError("Channel points need Twitch Affiliate or Partner, so this channel can't have a redeem yet.")
        if "DUPLICATE" in msg.upper():
            return RewardError("You already have a channel-points reward with that name. Pick another name.")
        if status == 400 and "maximum" in msg.lower():
            return RewardError("Your channel already has the most rewards Twitch allows. Delete one first.")
        return RewardError(f"Twitch said no ({status}{': ' + msg if msg else ''}).")

    # ---------------- the reward ----------------
    def count(self, uid: int) -> int:
        return len(channel_sounds(self.db, uid))

    def _reward_body(self, o: dict, uid: int) -> dict:
        """o: title, cost, cooldown (s, 0 = none), ask_number, per_stream / per_user (0 = no limit), enabled."""
        return {"title": o["title"], "cost": o["cost"], "is_enabled": o.get("enabled", True), "background_color": COLOR,
                "prompt": prompt_for(self.count(uid)), "is_user_input_required": o["ask_number"],
                "is_global_cooldown_enabled": o["cooldown"] > 0, "global_cooldown_seconds": max(o["cooldown"], 1),
                "is_max_per_stream_enabled": o["per_stream"] > 0, "max_per_stream": max(o["per_stream"], 1),
                "is_max_per_user_per_stream_enabled": o["per_user"] > 0, "max_per_user_per_stream": max(o["per_user"], 1),
                "should_redemptions_skip_request_queue": False}

    @staticmethod
    def _save_fields(o: dict) -> dict:
        return {"title": o["title"], "cost": o["cost"], "cooldown": o["cooldown"], "ask_number": int(o["ask_number"]),
                "per_stream": o["per_stream"], "per_user": o["per_user"], "enabled": int(o.get("enabled", True))}

    async def create(self, uid: int, opts: dict | None = None):
        row = self.db.reward_get(uid)
        if not row:
            raise RewardError("Allow LumenBot to manage your channel points first.")
        o = dict(DEFAULTS, **(opts or {}))
        st, data = await self.helix(row, "POST", "/channel_points/custom_rewards", {"broadcaster_id": row["twitch_id"]},
                                    self._reward_body(o, uid))
        if st != 200 or not data.get("data"):
            raise self._twitch_error(st, data)
        reward_id = data["data"][0]["id"]
        self.db.reward_set(uid, reward_id=reward_id, prompt_count=self.count(uid), last_error=None, **self._save_fields(o))
        log.info("Created channel-points reward for %s (#%s)", uid, row["twitch_login"])
        await self.subscribe(self.db.reward_get(uid))

    async def update(self, uid: int, o: dict):
        row = self.db.reward_get(uid)
        if not row or not row["reward_id"]:
            raise RewardError("There's no redeem to change. Create it first.")
        st, data = await self.helix(row, "PATCH", "/channel_points/custom_rewards",
                                    {"broadcaster_id": row["twitch_id"], "id": row["reward_id"]},
                                    self._reward_body(o, uid))
        if st == 404:
            await self._gone(row)
            raise RewardError("That redeem was deleted on Twitch. Create it again.")
        if st != 200:
            raise self._twitch_error(st, data)
        self.db.reward_set(uid, prompt_count=self.count(uid), last_error=None, **self._save_fields(o))

    async def delete(self, uid: int):
        row = self.db.reward_get(uid)
        if not row or not row["reward_id"]:
            return
        try:
            await self.helix(row, "DELETE", "/channel_points/custom_rewards",
                             {"broadcaster_id": row["twitch_id"], "id": row["reward_id"]})
        except (RewardError, aiohttp.ClientError):
            pass
        await self._gone(row)

    async def _gone(self, row):
        """Forget a reward (deleted here or on Twitch) and stop listening for it."""
        if row["sub_id"]:
            await self.app_helix("DELETE", "/eventsub/subscriptions", {"id": row["sub_id"]})
        self.db.reward_set(row["discord_id"], reward_id=None, sub_id=None)

    async def disconnect(self, uid: int):
        """Delete the reward, stop listening, and give the permission back to the streamer."""
        row = self.db.reward_get(uid)
        if not row:
            return
        try:
            await self.delete(uid)
            if row["access_token"]:
                async with self.s.post(REVOKE_URL, data={"client_id": self.auth.client_id, "token": row["access_token"]}):
                    pass
        except Exception as ex:
            log.info("Cleaning up the redeem for %s on Twitch failed: %s", uid, ex)
        finally:
            self.db.reward_remove(uid)
        log.info("Channel points disconnected for %s", uid)

    async def check(self, uid: int):
        """Is the reward still there on Twitch? Picks up edits made on Twitch (title, cost, paused)."""
        row = self.db.reward_get(uid)
        if not row or not row["reward_id"] or not row["access_token"]:
            return
        st, data = await self.helix(row, "GET", "/channel_points/custom_rewards",
                                    {"broadcaster_id": row["twitch_id"], "id": row["reward_id"],
                                     "only_manageable_rewards": "true"})
        if st == 404 or (st == 200 and not data.get("data")):
            log.info("Reward for %s was deleted on Twitch", uid)
            await self._gone(row)
        elif st == 200:
            r = data["data"][0]
            cd = r.get("global_cooldown_setting") or {}
            ps = r.get("max_per_stream_setting") or {}
            pu = r.get("max_per_user_per_stream_setting") or {}
            self.db.reward_set(uid, title=r["title"], cost=r["cost"], enabled=int(r["is_enabled"]),
                               ask_number=int(r["is_user_input_required"]),
                               cooldown=cd.get("global_cooldown_seconds", 0) if cd.get("is_enabled") else 0,
                               per_stream=ps.get("max_per_stream", 0) if ps.get("is_enabled") else 0,
                               per_user=pu.get("max_per_user_per_stream", 0) if pu.get("is_enabled") else 0)

    # ---------------- EventSub ----------------
    async def subscribe(self, row):
        if not row or not row["reward_id"]:
            return
        st, data = await self.app_helix("POST", "/eventsub/subscriptions", body={
            "type": SUB_TYPE, "version": "1",
            "condition": {"broadcaster_user_id": row["twitch_id"], "reward_id": row["reward_id"]},
            "transport": {"method": "webhook", "callback": self.callback_url, "secret": self.secret}})
        if st == 202 and data.get("data"):
            self.db.reward_set(row["discord_id"], sub_id=data["data"][0]["id"])
        elif st != 409:                                        # 409: already subscribed
            log.warning("EventSub subscribe failed for %s: %s %s", row["discord_id"], st, data.get("message"))
            self.db.reward_set(row["discord_id"], last_error="Twitch didn't accept the redeem listener. It retries every hour.")

    async def upkeep_loop(self):
        """Hourly: check each streamer's token (Twitch asks for this), that rewards still exist, and that
        LumenBot is still listening for each one. Also keeps the 'from 1 to N' prompt up to date."""
        await asyncio.sleep(30)
        while True:
            try:
                await self.upkeep()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Channel-points upkeep failed")
            await asyncio.sleep(3600)

    async def upkeep(self):
        rows = self.db.reward_rows()
        if not rows or not self.auth.configured:
            return
        listening, cursor = {}, None
        for _ in range(20):
            params = {"type": SUB_TYPE}
            if cursor:
                params["after"] = cursor
            st, data = await self.app_helix("GET", "/eventsub/subscriptions", params)
            if st != 200:
                return
            for sub in data.get("data", []):
                listening[sub["condition"].get("reward_id")] = sub
            cursor = (data.get("pagination") or {}).get("cursor")
            if not cursor:
                break
        for row in rows:
            uid = row["discord_id"]
            count = self.count(uid)
            try:
                async with self.s.get(VALIDATE_URL, headers={"Authorization": f"OAuth {row['access_token']}"}) as r:
                    ok = r.status == 200
                if not ok and not await self._refresh(row):
                    continue
                await self.check(uid)
                row = self.db.reward_get(uid)
                if not row["reward_id"]:
                    continue
                sub = listening.get(row["reward_id"])
                if not sub or sub["status"] not in ("enabled", "webhook_callback_verification_pending"):
                    if sub:
                        await self.app_helix("DELETE", "/eventsub/subscriptions", {"id": sub["id"]})
                    await self.subscribe(row)
                elif sub["id"] != row["sub_id"]:
                    self.db.reward_set(uid, sub_id=sub["id"])
                if row["prompt_count"] != count:
                    st, _ = await self.helix(row, "PATCH", "/channel_points/custom_rewards",
                                             {"broadcaster_id": row["twitch_id"], "id": row["reward_id"]},
                                             {"prompt": prompt_for(count)})
                    if st == 200:
                        self.db.reward_set(uid, prompt_count=count)
            except (RewardError, aiohttp.ClientError) as ex:
                log.info("Channel-points upkeep for %s: %s", uid, ex)
            await asyncio.sleep(0.5)

    async def webhook(self, headers, body: bytes) -> tuple[int, str]:
        """Handle one EventSub webhook call. Returns (status, text) for the response."""
        if not check_signature(self.db.kv_get("eventsub_secret") or "", headers, body):
            return 403, "bad signature"
        try:
            sent = calendar.timegm(time.strptime(headers["Twitch-Eventsub-Message-Timestamp"][:19], "%Y-%m-%dT%H:%M:%S"))
            if abs(time.time() - sent) > 600:
                return 403, "too old"
        except (KeyError, ValueError):
            return 403, "bad timestamp"
        mid = headers["Twitch-Eventsub-Message-Id"]
        if mid in self.seen:
            return 204, ""
        self.seen.append(mid)
        msg = json.loads(body)
        kind = headers.get("Twitch-Eventsub-Message-Type")
        if kind == "webhook_callback_verification":
            return 200, msg["challenge"]
        if kind == "revocation":
            sub = msg.get("subscription", {})
            log.info("Twitch stopped a redeem listener (%s)", sub.get("status"))
            row = self.db.reward_by_reward_id(sub.get("condition", {}).get("reward_id"))
            if row:
                self.db.reward_set(row["discord_id"], sub_id=None)
                if sub.get("status") == "authorization_revoked":
                    self.db.reward_tokens_lost(row["discord_id"])
            return 204, ""
        if kind == "notification":
            asyncio.create_task(self.redeemed(msg.get("event", {})))
        return 204, ""

    # ---------------- a viewer redeemed ----------------
    async def redeemed(self, ev: dict):
        row = self.db.reward_by_reward_id((ev.get("reward") or {}).get("id"))
        if not row or row["twitch_id"] != ev.get("broadcaster_user_id"):
            return
        uid, user = row["discord_id"], ev.get("user_name") or ev.get("user_login") or "someone"
        link = self.db.twitch_get(uid)
        cfg = self.db.sound_get(uid)
        overlay = self.bot.overlay
        problem = None
        if not link or self.db.twitch_blocked(link):
            problem = "LumenBot is off for this channel"
        elif cfg and not cfg["enabled"]:
            problem = "sounds are switched off right now"
        elif not overlay.connected(uid):
            problem = "the OBS overlay isn't open"
        ok, what = False, ""
        if not problem:
            number = pick_number(ev.get("user_input"), self.count(uid))
            ok, what = overlay.play(uid, number, user)
            if not ok:
                problem = what.rstrip(".").lower()
        try:
            await self.helix(row, "PATCH", "/channel_points/custom_rewards/redemptions",
                             {"broadcaster_id": row["twitch_id"], "reward_id": row["reward_id"], "id": ev.get("id")},
                             {"status": "FULFILLED" if ok else "CANCELED"})
        except (RewardError, aiohttp.ClientError) as ex:
            log.info("Couldn't update a redemption for %s: %s", uid, ex)
        chat = self.bot.twitch
        if link and link["enabled"] and chat and link["twitch_login"] in chat.joined:
            if ok:
                await chat.say(link["twitch_login"], f"🔊 {user} redeemed a jumpscare ({what})!")
            else:
                await chat.say(link["twitch_login"], f"@{user} Your jumpscare couldn't play ({problem}), so your points were refunded.")
        log.info("#%s: %s redeemed %s", row["twitch_login"], user, what if ok else f"(refunded: {problem})")

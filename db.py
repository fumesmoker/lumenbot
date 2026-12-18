"""SQLite storage for linked accounts, matches and rank snapshots."""
import json
import secrets
import sqlite3
import time
from datetime import date, datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    guild_id   INTEGER NOT NULL,
    discord_id INTEGER NOT NULL,
    game       TEXT    NOT NULL,          -- 'lol' | 'val'
    riot_name  TEXT    NOT NULL,
    riot_tag   TEXT    NOT NULL,
    region     TEXT    NOT NULL,          -- lol: platform (euw1, na1...), val: affinity (eu, na...)
    puuid      TEXT    NOT NULL,
    linked_at  INTEGER NOT NULL,
    main       INTEGER NOT NULL DEFAULT 0,  -- 1 = the account commands use by default (one per person, server and game)
    PRIMARY KEY (guild_id, discord_id, game, puuid)
);

CREATE TABLE IF NOT EXISTS link_checks (     -- a LoL link waiting for the profile-icon check
    guild_id   INTEGER NOT NULL,
    discord_id INTEGER NOT NULL,
    riot_name  TEXT    NOT NULL,
    riot_tag   TEXT    NOT NULL,
    region     TEXT    NOT NULL,
    puuid      TEXT    NOT NULL,
    icons      TEXT    NOT NULL,              -- JSON list of the 3 icon ids offered
    created_at INTEGER NOT NULL,
    PRIMARY KEY (guild_id, discord_id)
);

CREATE TABLE IF NOT EXISTS matches (
    game       TEXT    NOT NULL,
    puuid      TEXT    NOT NULL,
    match_id   TEXT    NOT NULL,
    played_at  INTEGER NOT NULL,          -- unix seconds (game end if known)
    queue      TEXT    NOT NULL,
    ranked     INTEGER NOT NULL DEFAULT 0,
    champion   TEXT,                      -- champion / agent
    win        INTEGER,                   -- 1 win, 0 loss, NULL draw/remake
    kills      INTEGER NOT NULL DEFAULT 0,
    deaths     INTEGER NOT NULL DEFAULT 0,
    assists    INTEGER NOT NULL DEFAULT 0,
    delta      INTEGER,                   -- LP / RR change, NULL if unknown
    rank_after TEXT,
    extra      TEXT,                      -- JSON blob (map, score, duration...)
    PRIMARY KEY (game, puuid, match_id)
);

CREATE TABLE IF NOT EXISTS rank_snapshots (
    game       TEXT    NOT NULL,
    puuid      TEXT    NOT NULL,
    queue      TEXT    NOT NULL,
    abs_value  INTEGER NOT NULL,
    display    TEXT    NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (game, puuid, queue)
);

CREATE TABLE IF NOT EXISTS web_sessions (
    token      TEXT PRIMARY KEY,          -- random, stored in an HttpOnly cookie
    discord_id INTEGER NOT NULL,
    username   TEXT NOT NULL,
    avatar     TEXT,
    guilds     TEXT NOT NULL,             -- JSON: [{id, name, icon, manage}]
    expires_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS guild_config (
    guild_id   INTEGER PRIMARY KEY,
    channel_id INTEGER
);

-- mini games: one wallet per Discord user, shared across servers
CREATE TABLE IF NOT EXISTS wallets (
    discord_id      INTEGER PRIMARY KEY,
    coins           INTEGER NOT NULL DEFAULT 0,
    streak          INTEGER NOT NULL DEFAULT 0,
    best_streak     INTEGER NOT NULL DEFAULT 0,
    last_daily_day  TEXT,                 -- 'YYYY-MM-DD' (UTC) of the last solved daily
    daily_solves    INTEGER NOT NULL DEFAULT 0,
    practice_solves INTEGER NOT NULL DEFAULT 0
);

-- Twitch: one channel per Discord user, answering chat commands about one of their LoL accounts
CREATE TABLE IF NOT EXISTS twitch_links (
    discord_id   INTEGER PRIMARY KEY,
    twitch_id    TEXT    NOT NULL UNIQUE,
    twitch_login TEXT    NOT NULL,
    puuid        TEXT,
    riot_name    TEXT,
    riot_tag     TEXT,
    platform     TEXT,
    enabled      INTEGER NOT NULL DEFAULT 1,
    linked_at    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS bans (
    kind       TEXT    NOT NULL,           -- 'guild' | 'user' | 'twitch'
    target     TEXT    NOT NULL,           -- guild id, Discord user id, or Twitch user id
    label      TEXT,                       -- name at the time, for the admin list
    reason     TEXT,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (kind, target)
);

CREATE TABLE IF NOT EXISTS admin_log (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    at     INTEGER NOT NULL,
    action TEXT    NOT NULL,
    target TEXT,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS twitch_custom (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    discord_id INTEGER NOT NULL,
    name       TEXT    NOT NULL,           -- without the "!"
    response   TEXT    NOT NULL,
    cooldown   INTEGER NOT NULL DEFAULT 10, -- seconds
    enabled    INTEGER NOT NULL DEFAULT 1,
    uses       INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    UNIQUE (discord_id, name)
);

CREATE TABLE IF NOT EXISTS twitch_mod_access (  -- channels a dashboard user moderates, as Twitch said at sign-in
    discord_id   INTEGER PRIMARY KEY,
    twitch_id    TEXT    NOT NULL,
    twitch_login TEXT    NOT NULL,
    channels     TEXT    NOT NULL,                 -- JSON list of broadcaster Twitch ids
    verified_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS twitch_sound (     -- !playsound: jumpscare sounds played through the streamer's OBS overlay
    discord_id  INTEGER PRIMARY KEY,
    guild_id    INTEGER,                               -- unused (sounds used to play in Discord voice)
    channel_id  INTEGER,                               -- unused
    who         TEXT    NOT NULL DEFAULT 'everyone',   -- 'everyone' | 'subs' (subs, VIPs, mods) | 'mods'
    cooldown    INTEGER NOT NULL DEFAULT 120,          -- seconds between sounds
    enabled     INTEGER NOT NULL DEFAULT 1,
    last_played INTEGER NOT NULL DEFAULT 0,
    stay        INTEGER NOT NULL DEFAULT 0,            -- unused
    overlay_token TEXT                                 -- secret part of the OBS overlay link
);

CREATE TABLE IF NOT EXISTS twitch_user_sounds ( -- sounds a streamer (or their mod) uploaded for their channel
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    discord_id  INTEGER NOT NULL,
    name        TEXT    NOT NULL,
    file        TEXT    NOT NULL,                      -- stored once in sounds-user/, shared if two channels upload the same sound
    src_hash    TEXT    NOT NULL,                      -- fingerprint of the file as it was uploaded
    seconds     REAL    NOT NULL DEFAULT 0,
    added_by    TEXT,
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS twitch_user_sounds_owner ON twitch_user_sounds(discord_id);

CREATE TABLE IF NOT EXISTS song_settings (    -- song requests, per channel
    discord_id  INTEGER PRIMARY KEY,
    enabled     INTEGER NOT NULL DEFAULT 1,
    who         TEXT    NOT NULL DEFAULT 'everyone',
    max_seconds INTEGER NOT NULL DEFAULT 360,          -- 0 = no limit
    per_user    INTEGER NOT NULL DEFAULT 2,            -- songs one viewer may have in the queue
    queue_max   INTEGER NOT NULL DEFAULT 25,
    cooldown    INTEGER NOT NULL DEFAULT 30,           -- seconds between one viewer's requests
    voteskip    INTEGER NOT NULL DEFAULT 3,            -- votes needed for !voteskip, 0 = off
    approval    INTEGER NOT NULL DEFAULT 0,            -- requests wait for a mod to approve them
    announce    INTEGER NOT NULL DEFAULT 1,            -- "Now playing" in chat
    youtube     INTEGER NOT NULL DEFAULT 1,
    soundcloud  INTEGER NOT NULL DEFAULT 1,
    volume      INTEGER NOT NULL DEFAULT 40,
    paused      INTEGER NOT NULL DEFAULT 0,
    video       INTEGER NOT NULL DEFAULT 1,            -- 1 = full-size video, 0 = small player (200x200, YouTube's minimum)
    card_clear  INTEGER NOT NULL DEFAULT 0,            -- now-playing card transparency, 0-100 (100 = invisible)
    spotify     INTEGER NOT NULL DEFAULT 1,            -- Spotify links (and search), when the streamer connected Spotify
    explicit    INTEGER NOT NULL DEFAULT 1,            -- allow Spotify songs marked explicit
    blocked     TEXT    NOT NULL DEFAULT '[]'          -- words; a request whose title or artist has one is refused
);

CREATE TABLE IF NOT EXISTS spotify_links (    -- the streamer's Spotify, for song requests
    discord_id    INTEGER PRIMARY KEY,
    spotify_id    TEXT    NOT NULL,
    name          TEXT,
    product       TEXT,                                -- 'premium' is needed to control playback
    access_token  TEXT,
    refresh_token TEXT,
    expires_at    INTEGER NOT NULL DEFAULT 0,
    connected_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS song_queue (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    discord_id  INTEGER NOT NULL,
    source      TEXT    NOT NULL,                      -- youtube | soundcloud
    ref         TEXT    NOT NULL,                      -- video id, or the SoundCloud API track URL
    url         TEXT    NOT NULL,
    title       TEXT    NOT NULL,
    author      TEXT,
    seconds     REAL,
    user_name   TEXT    NOT NULL,
    user_id     TEXT    NOT NULL,
    status      TEXT    NOT NULL,                      -- approval | queued | playing | played | skipped | rejected | removed
    sort        REAL    NOT NULL,
    created_at  INTEGER NOT NULL,
    done_at     INTEGER
);
CREATE INDEX IF NOT EXISTS song_queue_channel ON song_queue(discord_id, status);

CREATE TABLE IF NOT EXISTS twitch_rewards (   -- channel-points redeem that plays a jumpscare sound
    discord_id    INTEGER PRIMARY KEY,
    twitch_id     TEXT    NOT NULL,
    access_token  TEXT,                                -- the streamer's token (scope channel:manage:redemptions)
    refresh_token TEXT,
    reward_id     TEXT UNIQUE,                         -- the reward LumenBot made on their channel
    sub_id        TEXT,                                -- EventSub subscription listening for redemptions
    title         TEXT    NOT NULL DEFAULT 'PlaySound (number)',
    cost          INTEGER NOT NULL DEFAULT 500,
    cooldown      INTEGER NOT NULL DEFAULT 30,         -- seconds, 0 = none
    per_stream    INTEGER NOT NULL DEFAULT 0,          -- 0 = no limit
    per_user      INTEGER NOT NULL DEFAULT 0,
    ask_number    INTEGER NOT NULL DEFAULT 1,
    enabled       INTEGER NOT NULL DEFAULT 1,
    prompt_count  INTEGER NOT NULL DEFAULT 0,          -- sound count the prompt was written for
    last_error    TEXT,
    connected_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS song_rewards (     -- channel-points redeem that requests a song (uses the twitch_rewards token)
    discord_id INTEGER PRIMARY KEY,
    reward_id  TEXT UNIQUE,
    sub_id     TEXT,
    title      TEXT    NOT NULL DEFAULT 'Song request',
    cost       INTEGER NOT NULL DEFAULT 1000,
    cooldown   INTEGER NOT NULL DEFAULT 0,
    per_stream INTEGER NOT NULL DEFAULT 0,
    per_user   INTEGER NOT NULL DEFAULT 0,
    enabled    INTEGER NOT NULL DEFAULT 1,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS twitch_timers (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    discord_id INTEGER NOT NULL,
    message    TEXT    NOT NULL,
    every_min  INTEGER NOT NULL DEFAULT 15,
    min_lines  INTEGER NOT NULL DEFAULT 5,  -- chat messages needed since the last post (0 = always)
    enabled    INTEGER NOT NULL DEFAULT 1,
    last_sent  INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS owned_titles (
    discord_id INTEGER NOT NULL,
    title      TEXT    NOT NULL,
    PRIMARY KEY (discord_id, title)
);

CREATE TABLE IF NOT EXISTS daily_plays (
    discord_id INTEGER NOT NULL,
    game       TEXT    NOT NULL,
    day        TEXT    NOT NULL,
    guesses    TEXT    NOT NULL,          -- JSON [[who, guess], ...] of wrong guesses
    status     TEXT    NOT NULL,          -- playing | won | lost
    PRIMARY KEY (discord_id, game, day)
);

CREATE TABLE IF NOT EXISTS game_players (   -- who played in which server, for /game top
    guild_id   INTEGER NOT NULL,
    discord_id INTEGER NOT NULL,
    name       TEXT    NOT NULL,
    PRIMARY KEY (guild_id, discord_id)
);
"""


class DB:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        acols = {r[1] for r in self.conn.execute("PRAGMA table_info(accounts)")}
        if "main" not in acols:  # added later: several accounts per person; existing links become their main
            ddl = SCHEMA[SCHEMA.index("CREATE TABLE IF NOT EXISTS accounts"):]
            ddl = ddl[:ddl.index(");") + 2]
            self.conn.commit()
            self.conn.execute("BEGIN")                     # all or nothing: no links are lost if this stops halfway
            try:
                self.conn.execute("ALTER TABLE accounts RENAME TO accounts_old")
                self.conn.execute(ddl)
                self.conn.execute("INSERT INTO accounts (guild_id, discord_id, game, riot_name, riot_tag, region, puuid, "
                                  "linked_at, main) SELECT guild_id, discord_id, game, riot_name, riot_tag, region, puuid, "
                                  "linked_at, 1 FROM accounts_old")
                self.conn.execute("DROP TABLE accounts_old")
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(guild_config)")}
        if "featured_user" not in cols:  # added later: whose games get auto-posted (NULL = everyone)
            self.conn.execute("ALTER TABLE guild_config ADD COLUMN featured_user INTEGER")
        wcols = {r[1] for r in self.conn.execute("PRAGMA table_info(wallets)")}
        for col, ddl in (("hints", "INTEGER NOT NULL DEFAULT 0"), ("freezes", "INTEGER NOT NULL DEFAULT 0"),
                         ("title", "TEXT")):
            if col not in wcols:  # added later: coin shop
                self.conn.execute(f"ALTER TABLE wallets ADD COLUMN {col} {ddl}")
        tcols = {r[1] for r in self.conn.execute("PRAGMA table_info(twitch_links)")}
        if "results" not in tcols:  # added later: post game results in the streamer's chat
            self.conn.execute("ALTER TABLE twitch_links ADD COLUMN results INTEGER NOT NULL DEFAULT 1")
        if "lobby" not in tcols:  # added later: post lobby info when the streamer starts a game
            self.conn.execute("ALTER TABLE twitch_links ADD COLUMN lobby INTEGER NOT NULL DEFAULT 1")
        scols = {r[1] for r in self.conn.execute("PRAGMA table_info(twitch_sound)")}
        if "stay" not in scols:
            self.conn.execute("ALTER TABLE twitch_sound ADD COLUMN stay INTEGER NOT NULL DEFAULT 0")
        if "overlay_token" not in scols:  # added later: sounds play through an OBS browser source
            self.conn.execute("ALTER TABLE twitch_sound ADD COLUMN overlay_token TEXT")
        self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS twitch_sound_token ON twitch_sound(overlay_token)")
        gcols = {r[1] for r in self.conn.execute("PRAGMA table_info(song_settings)")}
        for col, ddl in (("spotify", "INTEGER NOT NULL DEFAULT 1"), ("explicit", "INTEGER NOT NULL DEFAULT 1")):
            if gcols and col not in gcols:  # added later: Spotify requests, and whether explicit Spotify songs are allowed
                self.conn.execute(f"ALTER TABLE song_settings ADD COLUMN {col} {ddl}")
        if "defaults_off" not in scols:  # added later: JSON list of default sounds the streamer switched off
            self.conn.execute("ALTER TABLE twitch_sound ADD COLUMN defaults_off TEXT")
        if "mods_manage" not in tcols:  # added later: the streamer's Twitch mods may manage LumenBot on the dashboard
            self.conn.execute("ALTER TABLE twitch_links ADD COLUMN mods_manage INTEGER NOT NULL DEFAULT 1")
        if "sections_off" not in tcols:  # added later: whole dashboard sections switched off (commands, timers, built-ins)
            self.conn.execute("ALTER TABLE twitch_links ADD COLUMN sections_off TEXT")
        if "disabled_cmds" not in tcols:  # added later: JSON list of built-in commands switched off
            self.conn.execute("ALTER TABLE twitch_links ADD COLUMN disabled_cmds TEXT")
        if "modes" not in cols:  # added later: JSON {"lol": [...], "val": [...]}, NULL = defaults
            self.conn.execute("ALTER TABLE guild_config ADD COLUMN modes TEXT")
        self.conn.commit()

    # ---------- accounts ----------
    MAX_ACCOUNTS = 5   # per person, server and game

    def link(self, guild_id, discord_id, game, name, tag, region, puuid) -> bool:
        """Add (or refresh) a linked account. The first account for a game becomes the main. Returns True if new."""
        old = self.conn.execute("SELECT main, linked_at FROM accounts WHERE guild_id=? AND discord_id=? AND game=? AND puuid=?",
                                (guild_id, discord_id, game, puuid)).fetchone()
        has_main = self.conn.execute("SELECT 1 FROM accounts WHERE guild_id=? AND discord_id=? AND game=? AND main=1",
                                     (guild_id, discord_id, game)).fetchone()
        main = old["main"] if old else (0 if has_main else 1)
        self.conn.execute(
            "INSERT OR REPLACE INTO accounts (guild_id, discord_id, game, riot_name, riot_tag, region, puuid, linked_at, main) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (guild_id, discord_id, game, name, tag, region, puuid, old["linked_at"] if old else int(time.time()), main))
        self.conn.commit()
        return old is None

    def known_accounts(self, discord_id, game) -> list:
        """Every distinct account this person has linked in any server (newest name first): already proven to be theirs."""
        return self.conn.execute(
            "SELECT riot_name, riot_tag, region, puuid FROM accounts a WHERE discord_id=? AND game=? AND linked_at="
            "(SELECT MAX(linked_at) FROM accounts b WHERE b.discord_id=a.discord_id AND b.game=a.game AND b.puuid=a.puuid) "
            "GROUP BY puuid ORDER BY MAX(linked_at) DESC", (discord_id, game)).fetchall()

    def owns_account(self, discord_id, game, puuid) -> bool:
        return self.conn.execute("SELECT 1 FROM accounts WHERE discord_id=? AND game=? AND puuid=? LIMIT 1",
                                 (discord_id, game, puuid)).fetchone() is not None

    # ----- profile-icon check before a LoL link -----
    LINK_CHECK_TTL = 15 * 60

    def link_check_save(self, guild_id, discord_id, name, tag, region, puuid, icons):
        self.conn.execute("INSERT OR REPLACE INTO link_checks VALUES (?,?,?,?,?,?,?,?)",
                          (guild_id, discord_id, name, tag, region, puuid, json.dumps(icons), int(time.time())))
        self.conn.execute("DELETE FROM link_checks WHERE created_at<?", (int(time.time()) - self.LINK_CHECK_TTL,))
        self.conn.commit()

    def link_check_get(self, guild_id, discord_id):
        r = self.conn.execute("SELECT * FROM link_checks WHERE guild_id=? AND discord_id=? AND created_at>=?",
                              (guild_id, discord_id, int(time.time()) - self.LINK_CHECK_TTL)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["icons"] = json.loads(d["icons"])
        return d

    def link_check_clear(self, guild_id, discord_id):
        self.conn.execute("DELETE FROM link_checks WHERE guild_id=? AND discord_id=?", (guild_id, discord_id))
        self.conn.commit()

    def count_accounts(self, guild_id, discord_id, game) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM accounts WHERE guild_id=? AND discord_id=? AND game=?",
                                 (guild_id, discord_id, game)).fetchone()[0]

    def set_main(self, guild_id, discord_id, game, puuid) -> bool:
        if not self.conn.execute("SELECT 1 FROM accounts WHERE guild_id=? AND discord_id=? AND game=? AND puuid=?",
                                 (guild_id, discord_id, game, puuid)).fetchone():
            return False
        with self.conn:
            self.conn.execute("UPDATE accounts SET main=(puuid=?) WHERE guild_id=? AND discord_id=? AND game=?",
                              (puuid, guild_id, discord_id, game))
        return True

    def _fix_mains(self, guild_id, discord_id):
        """After an unlink: if someone lost their main for a game, the oldest remaining account takes over."""
        for (game,) in self.conn.execute("SELECT DISTINCT game FROM accounts WHERE guild_id=? AND discord_id=?",
                                         (guild_id, discord_id)).fetchall():
            if not self.conn.execute("SELECT 1 FROM accounts WHERE guild_id=? AND discord_id=? AND game=? AND main=1",
                                     (guild_id, discord_id, game)).fetchone():
                self.conn.execute("UPDATE accounts SET main=1 WHERE rowid=(SELECT rowid FROM accounts WHERE guild_id=? "
                                  "AND discord_id=? AND game=? ORDER BY linked_at LIMIT 1)", (guild_id, discord_id, game))

    def unlink(self, guild_id, discord_id, game=None, puuid=None) -> int:
        """Unlink one account (game + puuid), every account for a game, or everything."""
        sql, args = "DELETE FROM accounts WHERE guild_id=? AND discord_id=?", [guild_id, discord_id]
        if game:
            sql, args = sql + " AND game=?", args + [game]
        if puuid:
            sql, args = sql + " AND puuid=?", args + [puuid]
        cur = self.conn.execute(sql, args)
        self._fix_mains(guild_id, discord_id)
        self.conn.commit()
        self.purge_orphans()
        return cur.rowcount

    def remove_guild(self, guild_id):
        """Bot was removed from a server: forget its links and settings."""
        self.conn.execute("DELETE FROM accounts WHERE guild_id=?", (guild_id,))
        self.conn.execute("DELETE FROM guild_config WHERE guild_id=?", (guild_id,))
        self.conn.execute("DELETE FROM game_players WHERE guild_id=?", (guild_id,))
        self.conn.commit()
        self.purge_orphans()

    def purge_orphans(self):
        """Delete match history and ranks for Riot accounts no longer linked anywhere."""
        for table in ("matches", "rank_snapshots"):
            self.conn.execute(
                f"DELETE FROM {table} WHERE NOT EXISTS (SELECT 1 FROM accounts a "
                f"WHERE a.game={table}.game AND a.puuid={table}.puuid)")
        self.conn.commit()

    def get_account(self, guild_id, discord_id, game, pick: str | None = None):
        """The person's main account for a game, or the one `pick` names (a puuid or 'Name#TAG')."""
        rows = self.game_accounts(guild_id, discord_id, game)
        if pick:
            p = pick.strip().lower()
            return next((r for r in rows if r["puuid"] == pick or f"{r['riot_name']}#{r['riot_tag']}".lower() == p
                         or r["riot_name"].lower() == p), None)
        return rows[0] if rows else None

    def game_accounts(self, guild_id, discord_id, game):
        """Main first, then in the order they were linked."""
        return self.conn.execute(
            "SELECT * FROM accounts WHERE guild_id=? AND discord_id=? AND game=? ORDER BY main DESC, linked_at",
            (guild_id, discord_id, game)).fetchall()

    def user_accounts(self, guild_id, discord_id):
        return self.conn.execute(
            "SELECT * FROM accounts WHERE guild_id=? AND discord_id=? ORDER BY game, main DESC, linked_at",
            (guild_id, discord_id)
        ).fetchall()

    def guild_accounts(self, guild_id, game):
        return self.conn.execute(
            "SELECT * FROM accounts WHERE guild_id=? AND game=?", (guild_id, game)
        ).fetchall()

    def tracked(self):
        """Group links by (game, puuid) so each Riot account is polled once. Banned users and servers are skipped."""
        out = {}
        for r in self.conn.execute(
                "SELECT * FROM accounts WHERE CAST(discord_id AS TEXT) NOT IN (SELECT target FROM bans WHERE kind='user') "
                "AND CAST(guild_id AS TEXT) NOT IN (SELECT target FROM bans WHERE kind='guild')").fetchall():
            key = (r["game"], r["puuid"])
            entry = out.setdefault(
                key,
                {"game": r["game"], "puuid": r["puuid"], "region": r["region"],
                 "name": r["riot_name"], "tag": r["riot_tag"], "links": []},
            )
            entry["links"].append((r["guild_id"], r["discord_id"]))
        return list(out.values())

    def migrate_puuid(self, game, old, new):
        """Riot encrypts PUUIDs per API key: after a key change, move everything to the new ID."""
        if old == new:
            return
        with self.conn:
            self.conn.execute("UPDATE OR REPLACE accounts SET puuid=? WHERE game=? AND puuid=?", (new, game, old))
            self.conn.execute("UPDATE OR REPLACE matches SET puuid=? WHERE game=? AND puuid=?", (new, game, old))
            self.conn.execute("UPDATE OR REPLACE rank_snapshots SET puuid=? WHERE game=? AND puuid=?", (new, game, old))

    # ---------- matches ----------
    def known_match_ids(self, game, puuid) -> set:
        rows = self.conn.execute(
            "SELECT match_id FROM matches WHERE game=? AND puuid=?", (game, puuid)
        ).fetchall()
        return {r["match_id"] for r in rows}

    def add_match(self, game, puuid, m: dict):
        self.conn.execute(
            """INSERT OR IGNORE INTO matches
               (game, puuid, match_id, played_at, queue, ranked, champion, win,
                kills, deaths, assists, delta, rank_after, extra)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (game, puuid, m["match_id"], m["played_at"], m["queue"], int(m.get("ranked", False)),
             m.get("champion"), None if m.get("win") is None else int(m["win"]),
             m["kills"], m["deaths"], m["assists"], m.get("delta"), m.get("rank_after"),
             json.dumps(m.get("extra") or {})),
        )
        self.conn.commit()

    def set_delta(self, game, puuid, match_id, delta, rank_after):
        self.conn.execute(
            "UPDATE matches SET delta=?, rank_after=? WHERE game=? AND puuid=? AND match_id=?",
            (delta, rank_after, game, puuid, match_id),
        )
        self.conn.commit()

    def matches(self, game, puuid, since=0, limit=None):
        sql = ("SELECT * FROM matches WHERE game=? AND puuid=? AND played_at>=? "
               "AND queue != 'Remake' ORDER BY played_at DESC")
        params = [game, puuid, since]
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        return self.conn.execute(sql, params).fetchall()

    # ---------- rank snapshots ----------
    def get_snapshot(self, game, puuid, queue):
        return self.conn.execute(
            "SELECT * FROM rank_snapshots WHERE game=? AND puuid=? AND queue=?",
            (game, puuid, queue),
        ).fetchone()

    def set_snapshot(self, game, puuid, queue, abs_value, display):
        self.conn.execute(
            "INSERT OR REPLACE INTO rank_snapshots VALUES (?,?,?,?,?,?)",
            (game, puuid, queue, abs_value, display, int(time.time())),
        )
        self.conn.commit()

    # ---------- website sessions ----------
    def create_session(self, token, discord_id, username, avatar, guilds, ttl=7 * 86400):
        self.conn.execute("DELETE FROM web_sessions WHERE expires_at < ?", (int(time.time()),))
        self.conn.execute("INSERT INTO web_sessions VALUES (?,?,?,?,?,?)",
                          (token, discord_id, username, avatar, json.dumps(guilds), int(time.time()) + ttl))
        self.conn.commit()

    def get_session(self, token):
        if not token:
            return None
        r = self.conn.execute("SELECT * FROM web_sessions WHERE token=? AND expires_at>=?",
                              (token, int(time.time()))).fetchone()
        if not r:
            return None
        d = dict(r)
        d["guilds"] = json.loads(d["guilds"])
        return d

    def delete_session(self, token):
        self.conn.execute("DELETE FROM web_sessions WHERE token=?", (token,))
        self.conn.commit()

    # ---------- guild config ----------
    def set_channel(self, guild_id, channel_id):
        self.conn.execute(
            "INSERT INTO guild_config (guild_id, channel_id) VALUES (?,?) "
            "ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id",
            (guild_id, channel_id),
        )
        self.conn.commit()

    def set_featured(self, guild_id, discord_id):
        """Only this person's games get posted automatically. None = everyone's."""
        self.conn.execute(
            "INSERT INTO guild_config (guild_id, featured_user) VALUES (?,?) "
            "ON CONFLICT(guild_id) DO UPDATE SET featured_user=excluded.featured_user",
            (guild_id, discord_id),
        )
        self.conn.commit()

    def get_modes(self, guild_id) -> dict:
        """Which game modes get auto-posted here, e.g. {"lol": ["solo"], "val": ["competitive"]}."""
        from modes import DEFAULT_MODES, clean
        r = self.conn.execute("SELECT modes FROM guild_config WHERE guild_id=?", (guild_id,)).fetchone()
        saved = json.loads(r["modes"]) if r and r["modes"] else {}
        return {g: clean(g, saved[g]) if g in saved else list(DEFAULT_MODES[g]) for g in DEFAULT_MODES}

    def set_modes(self, guild_id, game, keys):
        from modes import clean
        modes = self.get_modes(guild_id)
        modes[game] = clean(game, keys)
        self.conn.execute(
            "INSERT INTO guild_config (guild_id, modes) VALUES (?,?) "
            "ON CONFLICT(guild_id) DO UPDATE SET modes=excluded.modes", (guild_id, json.dumps(modes)))
        self.conn.commit()
        return modes

    def get_featured(self, guild_id):
        r = self.conn.execute("SELECT featured_user FROM guild_config WHERE guild_id=?", (guild_id,)).fetchone()
        return r["featured_user"] if r else None

    def guild_members(self, guild_id):
        """Linked people in a server: discord_id -> list of 'Name#TAG (game)'."""
        out = {}
        for r in self.conn.execute("SELECT * FROM accounts WHERE guild_id=? ORDER BY linked_at", (guild_id,)):
            out.setdefault(r["discord_id"], []).append((r["game"], f"{r['riot_name']}#{r['riot_tag']}"))
        return out

    def get_channel(self, guild_id):
        r = self.conn.execute(
            "SELECT channel_id FROM guild_config WHERE guild_id=?", (guild_id,)
        ).fetchone()
        return r["channel_id"] if r else None

    # ---------- mini games / wallet ----------
    def _ensure_wallet(self, discord_id):
        self.conn.execute("INSERT OR IGNORE INTO wallets (discord_id) VALUES (?)", (discord_id,))

    def wallet(self, discord_id) -> dict:
        r = self.conn.execute("SELECT * FROM wallets WHERE discord_id=?", (discord_id,)).fetchone()
        w = dict(r) if r else {"coins": 0, "streak": 0, "best_streak": 0, "last_daily_day": None,
                               "daily_solves": 0, "practice_solves": 0, "hints": 0, "freezes": 0, "title": None}
        today = datetime.now(timezone.utc).date()
        self._live_streak(w)
        w["titles"] = [x[0] for x in self.conn.execute(
            "SELECT title FROM owned_titles WHERE discord_id=?", (discord_id,))]
        w["daily_played"] = self.conn.execute(
            "SELECT COUNT(*) FROM daily_plays WHERE discord_id=? AND status!='playing'", (discord_id,)).fetchone()[0]
        w["today_done"] = [x[0] for x in self.conn.execute(
            "SELECT game FROM daily_plays WHERE discord_id=? AND day=? AND status!='playing' ORDER BY game",
            (discord_id, today.isoformat()))]
        return w

    def award_daily(self, discord_id, day: str) -> dict:
        self._ensure_wallet(discord_id)
        r = self.conn.execute("SELECT * FROM wallets WHERE discord_id=?", (discord_id,)).fetchone()
        streak, freezes = r["streak"], r["freezes"]
        if r["last_daily_day"] != day:
            last = r["last_daily_day"] and date.fromisoformat(r["last_daily_day"])
            missed = (date.fromisoformat(day) - last).days - 1 if last else None
            if missed is not None and 0 <= missed <= freezes:
                streak, freezes = streak + 1, freezes - missed   # streak freezes cover the missed days
            else:
                streak = 1
        self.conn.execute(
            "UPDATE wallets SET coins=coins+1, streak=?, best_streak=MAX(best_streak, ?), last_daily_day=?, "
            "daily_solves=daily_solves+1, freezes=? WHERE discord_id=?", (streak, streak, day, freezes, discord_id))
        self.conn.commit()
        return self.wallet(discord_id)

    def practice_win(self, discord_id):
        self._ensure_wallet(discord_id)
        self.conn.execute("UPDATE wallets SET practice_solves=practice_solves+1 WHERE discord_id=?", (discord_id,))
        self.conn.commit()

    def daily_get(self, discord_id, game, day):
        return self.conn.execute("SELECT * FROM daily_plays WHERE discord_id=? AND game=? AND day=?",
                                 (discord_id, game, day)).fetchone()

    def daily_save(self, discord_id, game, day, state: dict, status):
        """state = {"wrong": [[who, guess], ...], "found_by": name or None}"""
        self.conn.execute(
            "INSERT INTO daily_plays (discord_id, game, day, guesses, status) VALUES (?,?,?,?,?) "
            "ON CONFLICT(discord_id, game, day) DO UPDATE SET guesses=excluded.guesses, status=excluded.status",
            (discord_id, game, day, json.dumps(state), status))
        self.conn.commit()

    def note_player(self, guild_id, discord_id, name):
        if guild_id is None:
            return
        self.conn.execute("INSERT INTO game_players (guild_id, discord_id, name) VALUES (?,?,?) "
                          "ON CONFLICT(guild_id, discord_id) DO UPDATE SET name=excluded.name",
                          (guild_id, discord_id, name))
        self.conn.commit()

    def top_coins(self, guild_id, limit=10):
        today = datetime.now(timezone.utc).date()
        out = []
        for r in self.conn.execute(
                "SELECT p.discord_id, p.name, w.coins, w.streak, w.last_daily_day, w.freezes, w.title "
                "FROM game_players p JOIN wallets w ON w.discord_id=p.discord_id WHERE p.guild_id=? AND w.coins>0 "
                "ORDER BY w.coins DESC, w.daily_solves DESC LIMIT ?", (guild_id, limit)):
            out.append(self._live_streak(dict(r)))
        return out

    def _live_streak(self, d: dict) -> dict:
        today = datetime.now(timezone.utc).date()
        last = d.get("last_daily_day") and date.fromisoformat(d["last_daily_day"])
        # alive if every missed day since the last solve can still be covered by a streak freeze
        if not last or (today - last).days - 1 > (d.get("freezes") or 0):
            d["streak"] = 0
        return d

    def top_coins_global(self, limit=10):
        """Richest wallets across every server. Name = the most recent display name we saw."""
        rows = self.conn.execute(
            "SELECT w.discord_id, w.coins, w.streak, w.last_daily_day, w.freezes, w.title, "
            "(SELECT name FROM game_players p WHERE p.discord_id=w.discord_id ORDER BY rowid DESC LIMIT 1) AS name "
            "FROM wallets w WHERE w.coins>0 ORDER BY w.coins DESC, w.daily_solves DESC LIMIT ?", (limit,))
        return [self._live_streak(dict(r)) for r in rows if r["name"]]

    def top_guessers(self, guild_id, limit=10):
        """Best skin guessers in a server: most skins solved (daily + practice)."""
        rows = self.conn.execute(
            "SELECT p.discord_id, p.name, w.daily_solves, w.practice_solves, w.streak, w.last_daily_day, "
            "w.freezes, w.title, "
            "(SELECT COUNT(*) FROM daily_plays d WHERE d.discord_id=p.discord_id AND d.status!='playing') AS daily_played "
            "FROM game_players p JOIN wallets w ON w.discord_id=p.discord_id WHERE p.guild_id=? "
            "AND (w.daily_solves + w.practice_solves) > 0 "
            "ORDER BY (w.daily_solves + w.practice_solves) DESC, w.daily_solves DESC LIMIT ?", (guild_id, limit))
        return [self._live_streak(dict(r)) for r in rows]

    # ---------- coin shop ----------
    def _spend(self, discord_id, price) -> bool:
        """Take coins only if the balance covers it (atomic, so double clicks can't overdraw)."""
        self._ensure_wallet(discord_id)
        cur = self.conn.execute("UPDATE wallets SET coins=coins-? WHERE discord_id=? AND coins>=?",
                                (price, discord_id, price))
        return cur.rowcount == 1

    def buy_item(self, discord_id, column, price, max_hold) -> str:
        """Returns 'ok', 'poor' or 'full'."""
        assert column in ("hints", "freezes")
        self._ensure_wallet(discord_id)
        have = self.conn.execute(f"SELECT {column} FROM wallets WHERE discord_id=?", (discord_id,)).fetchone()[0]
        if have >= max_hold:
            return "full"
        if not self._spend(discord_id, price):
            return "poor"
        self.conn.execute(f"UPDATE wallets SET {column}={column}+1 WHERE discord_id=?", (discord_id,))
        self.conn.commit()
        return "ok"

    def buy_title(self, discord_id, title, price) -> str:
        """Returns 'ok', 'poor' or 'owned'. A new title is equipped straight away."""
        if self.conn.execute("SELECT 1 FROM owned_titles WHERE discord_id=? AND title=?",
                             (discord_id, title)).fetchone():
            return "owned"
        if not self._spend(discord_id, price):
            return "poor"
        self.conn.execute("INSERT INTO owned_titles (discord_id, title) VALUES (?,?)", (discord_id, title))
        self.conn.execute("UPDATE wallets SET title=? WHERE discord_id=?", (title, discord_id))
        self.conn.commit()
        return "ok"

    def equip_title(self, discord_id, title) -> bool:
        if title is not None and not self.conn.execute(
                "SELECT 1 FROM owned_titles WHERE discord_id=? AND title=?", (discord_id, title)).fetchone():
            return False
        self._ensure_wallet(discord_id)
        self.conn.execute("UPDATE wallets SET title=? WHERE discord_id=?", (title, discord_id))
        self.conn.commit()
        return True

    def use_hint(self, discord_id) -> bool:
        cur = self.conn.execute("UPDATE wallets SET hints=hints-1 WHERE discord_id=? AND hints>0", (discord_id,))
        self.conn.commit()
        return cur.rowcount == 1

    def title_of(self, discord_id):
        r = self.conn.execute("SELECT title FROM wallets WHERE discord_id=?", (discord_id,)).fetchone()
        return r["title"] if r else None

    # ---------- Twitch ----------
    def kv_get(self, key):
        r = self.conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return r["value"] if r else None

    def kv_set(self, key, value):
        self.conn.execute("INSERT INTO kv (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (key, value))
        self.conn.commit()

    def twitch_connect(self, discord_id, twitch_id, login):
        """Connect (or re-connect) a Twitch channel. A channel can only belong to one Discord user."""
        self.conn.execute("DELETE FROM twitch_links WHERE twitch_id=? AND discord_id!=?", (twitch_id, discord_id))
        self.conn.execute(
            "INSERT INTO twitch_links (discord_id, twitch_id, twitch_login, linked_at) VALUES (?,?,?,?) "
            "ON CONFLICT(discord_id) DO UPDATE SET twitch_id=excluded.twitch_id, twitch_login=excluded.twitch_login",
            (discord_id, twitch_id, login.lower(), int(time.time())))
        self.conn.commit()

    def twitch_get(self, discord_id):
        return self.conn.execute("SELECT * FROM twitch_links WHERE discord_id=?", (discord_id,)).fetchone()

    def twitch_by_login(self, login):
        return self.conn.execute("SELECT * FROM twitch_links WHERE twitch_login=?", (login.lower(),)).fetchone()

    def twitch_set_account(self, discord_id, acc):
        self.conn.execute("UPDATE twitch_links SET puuid=?, riot_name=?, riot_tag=?, platform=? WHERE discord_id=?",
                          (acc["puuid"], acc["riot_name"], acc["riot_tag"], acc["region"], discord_id))
        self.conn.commit()

    def twitch_set_enabled(self, discord_id, enabled: bool):
        self.conn.execute("UPDATE twitch_links SET enabled=? WHERE discord_id=?", (1 if enabled else 0, discord_id))
        self.conn.commit()

    def twitch_set_lobby(self, discord_id, on: bool):
        self.conn.execute("UPDATE twitch_links SET lobby=? WHERE discord_id=?", (1 if on else 0, discord_id))
        self.conn.commit()

    def twitch_lobby_links(self):
        return self.conn.execute("SELECT * FROM twitch_links WHERE enabled=1 AND lobby=1 AND puuid IS NOT NULL").fetchall()

    def twitch_set_results(self, discord_id, on: bool):
        self.conn.execute("UPDATE twitch_links SET results=? WHERE discord_id=?", (1 if on else 0, discord_id))
        self.conn.commit()

    def twitch_result_channels(self, puuid):
        """Twitch channels that want a result post for this LoL account (any account the streamer linked)."""
        return [r[0] for r in self.conn.execute(
            "SELECT DISTINCT t.twitch_login FROM twitch_links t WHERE t.enabled=1 AND t.results=1 AND (t.puuid=? OR "
            "EXISTS (SELECT 1 FROM accounts a WHERE a.discord_id=t.discord_id AND a.game='lol' AND a.puuid=?))",
            (puuid, puuid))]

    # ----- bans (admin site) -----
    def is_banned(self, kind: str, target) -> bool:
        return self.conn.execute("SELECT 1 FROM bans WHERE kind=? AND target=?", (kind, str(target))).fetchone() is not None

    def ban(self, kind: str, target, label: str | None, reason: str | None):
        self.conn.execute("INSERT OR REPLACE INTO bans (kind, target, label, reason, created_at) VALUES (?,?,?,?,?)",
                          (kind, str(target), label, reason, int(time.time())))
        if kind == "user":
            self.conn.execute("UPDATE twitch_links SET enabled=0 WHERE discord_id=?", (int(target),))
            self.conn.execute("DELETE FROM web_sessions WHERE discord_id=?", (int(target),))
        elif kind == "twitch":
            self.conn.execute("UPDATE twitch_links SET enabled=0 WHERE twitch_id=?", (str(target),))
        self.conn.commit()

    def unban(self, kind: str, target):
        self.conn.execute("DELETE FROM bans WHERE kind=? AND target=?", (kind, str(target)))
        self.conn.commit()

    def bans(self):
        return self.conn.execute("SELECT * FROM bans ORDER BY created_at DESC").fetchall()

    def admin_log(self, action: str, target=None, detail: str | None = None):
        self.conn.execute("INSERT INTO admin_log (at, action, target, detail) VALUES (?,?,?,?)",
                          (int(time.time()), action, None if target is None else str(target), detail))
        self.conn.commit()

    def admin_log_list(self, limit=200):
        return self.conn.execute("SELECT * FROM admin_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    def twitch_blocked(self, link) -> bool:
        return self.is_banned("user", link["discord_id"]) or self.is_banned("twitch", link["twitch_id"])

    # ----- Twitch customisation -----
    def twitch_disabled(self, link) -> set[str]:
        return set(json.loads(link["disabled_cmds"] or "[]"))

    SECTIONS = ("commands", "timers", "builtins")

    def twitch_sections_off(self, link) -> set[str]:
        return set(json.loads(link["sections_off"] or "[]")) if link and "sections_off" in link.keys() else set()

    def twitch_set_section(self, discord_id, key, on: bool):
        link = self.twitch_get(discord_id)
        off = self.twitch_sections_off(link)
        off.discard(key) if on else off.add(key)
        self.conn.execute("UPDATE twitch_links SET sections_off=? WHERE discord_id=?",
                          (json.dumps(sorted(off & set(self.SECTIONS))), discord_id))
        self.conn.commit()

    def sound_set_enabled(self, discord_id, on: bool):
        self.conn.execute("INSERT INTO twitch_sound (discord_id, enabled) VALUES (?,?) "
                          "ON CONFLICT(discord_id) DO UPDATE SET enabled=excluded.enabled", (discord_id, int(on)))
        self.conn.commit()

    def twitch_set_disabled(self, discord_id, keys):
        self.conn.execute("UPDATE twitch_links SET disabled_cmds=? WHERE discord_id=?",
                          (json.dumps(sorted(set(keys))), discord_id))
        self.conn.commit()

    def twitch_customs(self, discord_id):
        return self.conn.execute("SELECT * FROM twitch_custom WHERE discord_id=? ORDER BY name", (discord_id,)).fetchall()

    def twitch_custom_get(self, discord_id, name):
        return self.conn.execute("SELECT * FROM twitch_custom WHERE discord_id=? AND name=?",
                                 (discord_id, name)).fetchone()

    def twitch_custom_save(self, discord_id, cid, name, response, cooldown, enabled):
        if cid:
            self.conn.execute("UPDATE twitch_custom SET name=?, response=?, cooldown=?, enabled=? WHERE id=? AND discord_id=?",
                              (name, response, cooldown, int(enabled), cid, discord_id))
        else:
            self.conn.execute("INSERT INTO twitch_custom (discord_id, name, response, cooldown, enabled, created_at) "
                              "VALUES (?,?,?,?,?,?)", (discord_id, name, response, cooldown, int(enabled), int(time.time())))
        self.conn.commit()

    def twitch_custom_delete(self, discord_id, cid):
        self.conn.execute("DELETE FROM twitch_custom WHERE id=? AND discord_id=?", (cid, discord_id))
        self.conn.commit()

    def twitch_custom_used(self, cid) -> int:
        self.conn.execute("UPDATE twitch_custom SET uses=uses+1 WHERE id=?", (cid,))
        self.conn.commit()
        return self.conn.execute("SELECT uses FROM twitch_custom WHERE id=?", (cid,)).fetchone()[0]

    def twitch_timers(self, discord_id):
        return self.conn.execute("SELECT * FROM twitch_timers WHERE discord_id=? ORDER BY id", (discord_id,)).fetchall()

    def twitch_timer_get(self, discord_id, tid):
        return self.conn.execute("SELECT * FROM twitch_timers WHERE id=? AND discord_id=?", (tid, discord_id)).fetchone()

    def twitch_timer_save(self, discord_id, tid, message, every_min, min_lines, enabled):
        if tid:
            self.conn.execute("UPDATE twitch_timers SET message=?, every_min=?, min_lines=?, enabled=? WHERE id=? AND discord_id=?",
                              (message, every_min, min_lines, int(enabled), tid, discord_id))
        else:
            now = int(time.time())
            self.conn.execute("INSERT INTO twitch_timers (discord_id, message, every_min, min_lines, enabled, last_sent, created_at) "
                              "VALUES (?,?,?,?,?,?,?)", (discord_id, message, every_min, min_lines, int(enabled), now, now))
        self.conn.commit()

    def twitch_timer_delete(self, discord_id, tid):
        self.conn.execute("DELETE FROM twitch_timers WHERE id=? AND discord_id=?", (tid, discord_id))
        self.conn.commit()

    def twitch_timer_sent(self, tid):
        self.conn.execute("UPDATE twitch_timers SET last_sent=? WHERE id=?", (int(time.time()), tid))
        self.conn.commit()

    def twitch_active_timers(self):
        """Enabled timers of channels where the bot is switched on, with the channel's link info."""
        return self.conn.execute(
            "SELECT t.*, l.twitch_login, l.puuid, l.riot_name, l.riot_tag, l.platform FROM twitch_timers t "
            "JOIN twitch_links l ON l.discord_id=t.discord_id WHERE t.enabled=1 AND l.enabled=1 "
            "ORDER BY t.last_sent").fetchall()

    # ----- Twitch mods on the dashboard -----
    MOD_VERIFY_TTL = 24 * 3600

    def twitch_set_mods_manage(self, discord_id, on: bool):
        self.conn.execute("UPDATE twitch_links SET mods_manage=? WHERE discord_id=?", (1 if on else 0, discord_id))
        self.conn.commit()

    def mod_access_save(self, discord_id, twitch_id, login, channel_ids):
        self.conn.execute("INSERT OR REPLACE INTO twitch_mod_access VALUES (?,?,?,?,?)",
                          (discord_id, str(twitch_id), login.lower(), json.dumps([str(c) for c in channel_ids]), int(time.time())))
        self.conn.commit()

    def mod_access_get(self, discord_id):
        return self.conn.execute("SELECT * FROM twitch_mod_access WHERE discord_id=?", (discord_id,)).fetchone()

    def modded_links(self, discord_id) -> list:
        """Connected channels this user may manage as a Twitch mod (fresh check, streamer allows it, not blocked)."""
        acc = self.mod_access_get(discord_id)
        if not acc or time.time() - acc["verified_at"] > self.MOD_VERIFY_TTL or self.is_banned("twitch", acc["twitch_id"]):
            return []
        ids = json.loads(acc["channels"])
        if not ids:
            return []
        rows = self.conn.execute(
            f"SELECT * FROM twitch_links WHERE mods_manage=1 AND discord_id!=? AND twitch_id IN ({','.join('?' * len(ids))}) "
            "ORDER BY twitch_login", (discord_id, *ids)).fetchall()
        return [r for r in rows if not self.twitch_blocked(r)]

    # ----- !playsound -----
    def sound_get(self, discord_id):
        return self.conn.execute("SELECT * FROM twitch_sound WHERE discord_id=?", (discord_id,)).fetchone()

    def sound_save(self, discord_id, who, cooldown, enabled):
        self.conn.execute(
            "INSERT INTO twitch_sound (discord_id, who, cooldown, enabled) VALUES (?,?,?,?) "
            "ON CONFLICT(discord_id) DO UPDATE SET who=excluded.who, cooldown=excluded.cooldown, enabled=excluded.enabled",
            (discord_id, who, cooldown, int(enabled)))
        self.conn.commit()

    def sound_token(self, discord_id, new=False) -> str:
        """The secret in the streamer's OBS overlay link; made on first use, or replaced with new=True."""
        row = self.sound_get(discord_id)
        if row and row["overlay_token"] and not new:
            return row["overlay_token"]
        tok = secrets.token_urlsafe(24)
        self.conn.execute(
            "INSERT INTO twitch_sound (discord_id, overlay_token) VALUES (?,?) "
            "ON CONFLICT(discord_id) DO UPDATE SET overlay_token=excluded.overlay_token", (discord_id, tok))
        self.conn.commit()
        return tok

    def sound_by_token(self, token):
        """The sound setup behind an overlay link, or None if the link is wrong, replaced or blocked."""
        if not token or len(token) < 20:
            return None
        row = self.conn.execute(
            "SELECT s.*, l.twitch_login, l.twitch_id FROM twitch_sound s JOIN twitch_links l ON l.discord_id=s.discord_id "
            "WHERE s.overlay_token=?", (token,)).fetchone()
        return None if not row or self.twitch_blocked(row) else row

    def sound_played(self, discord_id, when):
        self.conn.execute("UPDATE twitch_sound SET last_played=? WHERE discord_id=?", (int(when), discord_id))
        self.conn.commit()

    # ----- the channel's own sound list -----
    def sound_defaults_off(self, discord_id, names):
        self.conn.execute(
            "INSERT INTO twitch_sound (discord_id, defaults_off) VALUES (?,?) "
            "ON CONFLICT(discord_id) DO UPDATE SET defaults_off=excluded.defaults_off",
            (discord_id, json.dumps(sorted(set(names)))))
        self.conn.commit()

    def user_sounds(self, discord_id):
        return self.conn.execute("SELECT * FROM twitch_user_sounds WHERE discord_id=? ORDER BY id", (discord_id,)).fetchall()

    def user_sound_get(self, discord_id, sound_id):
        return self.conn.execute("SELECT * FROM twitch_user_sounds WHERE discord_id=? AND id=?",
                                 (discord_id, sound_id)).fetchone()

    def user_sound_by_hash(self, src_hash=None, file=None):
        """Any channel's upload with this fingerprint (or stored file), to reuse the stored copy."""
        col, val = ("src_hash", src_hash) if src_hash else ("file", file)
        return self.conn.execute(f"SELECT * FROM twitch_user_sounds WHERE {col}=? LIMIT 1", (val,)).fetchone()

    def user_sound_add(self, discord_id, name, file, src_hash, seconds, added_by):
        cur = self.conn.execute(
            "INSERT INTO twitch_user_sounds (discord_id, name, file, src_hash, seconds, added_by, created_at) VALUES (?,?,?,?,?,?,?)",
            (discord_id, name, file, src_hash, seconds, added_by, int(time.time())))
        self.conn.commit()
        return cur.lastrowid

    def user_sound_rename(self, discord_id, sound_id, name):
        self.conn.execute("UPDATE twitch_user_sounds SET name=? WHERE discord_id=? AND id=?", (name, discord_id, sound_id))
        self.conn.commit()

    def user_sound_delete(self, discord_id, sound_id=None) -> list[str]:
        """Delete one upload (or all of a channel's). Returns stored files that no channel uses any more."""
        rows = self.user_sounds(discord_id) if sound_id is None else [r for r in [self.user_sound_get(discord_id, sound_id)] if r]
        for r in rows:
            self.conn.execute("DELETE FROM twitch_user_sounds WHERE id=?", (r["id"],))
        self.conn.commit()
        return sorted({r["file"] for r in rows if not self.user_sound_by_hash(file=r["file"])})

    # ----- song requests -----
    SONG_FIELDS = {"enabled", "who", "max_seconds", "per_user", "queue_max", "cooldown", "voteskip", "approval",
                   "announce", "youtube", "soundcloud", "volume", "paused", "video", "card_clear", "spotify", "explicit", "blocked"}

    def song_settings(self, discord_id):
        return self.conn.execute("SELECT * FROM song_settings WHERE discord_id=?", (discord_id,)).fetchone()

    def song_settings_save(self, discord_id, **fields):
        bad = set(fields) - self.SONG_FIELDS
        assert not bad, bad
        self.conn.execute("INSERT OR IGNORE INTO song_settings (discord_id) VALUES (?)", (discord_id,))
        if fields:
            self.conn.execute(f"UPDATE song_settings SET {', '.join(k + '=?' for k in fields)} WHERE discord_id=?",
                              (*fields.values(), discord_id))
        self.conn.commit()

    def spotify_get(self, discord_id):
        return self.conn.execute("SELECT * FROM spotify_links WHERE discord_id=?", (discord_id,)).fetchone()

    def spotify_save(self, discord_id, spotify_id, name, product, access, refresh, expires_at):
        self.conn.execute(
            "INSERT INTO spotify_links (discord_id, spotify_id, name, product, access_token, refresh_token, expires_at, connected_at) "
            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(discord_id) DO UPDATE SET spotify_id=excluded.spotify_id, name=excluded.name, "
            "product=excluded.product, access_token=excluded.access_token, refresh_token=excluded.refresh_token, "
            "expires_at=excluded.expires_at", (discord_id, spotify_id, name, product, access, refresh, expires_at, int(time.time())))
        self.conn.commit()

    def spotify_tokens(self, discord_id, access, refresh, expires_at):
        self.conn.execute("UPDATE spotify_links SET access_token=?, refresh_token=?, expires_at=? WHERE discord_id=?",
                          (access, refresh, expires_at, discord_id))
        self.conn.commit()

    def spotify_lost(self, discord_id):
        self.conn.execute("UPDATE spotify_links SET access_token=NULL, refresh_token=NULL WHERE discord_id=?", (discord_id,))
        self.conn.commit()

    def spotify_remove(self, discord_id):
        self.conn.execute("DELETE FROM spotify_links WHERE discord_id=?", (discord_id,))
        self.conn.commit()

    def song_add(self, discord_id, info, user_name, user_id, status):
        top = self.conn.execute("SELECT MAX(sort) FROM song_queue WHERE discord_id=?", (discord_id,)).fetchone()[0] or 0
        self.conn.execute(
            "INSERT INTO song_queue (discord_id, source, ref, url, title, author, user_name, user_id, status, sort, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (discord_id, info["source"], info["ref"], info["url"], info["title"], info["author"], user_name, str(user_id),
             status, top + 1, int(time.time())))
        if info.get("seconds"):                            # Spotify tells us the length up front
            self.conn.execute("UPDATE song_queue SET seconds=? WHERE id=last_insert_rowid()", (info["seconds"],))
        # keep the last 100 finished songs per channel for the history list
        self.conn.execute(
            "DELETE FROM song_queue WHERE discord_id=? AND status IN ('played','skipped','rejected','removed') AND id NOT IN "
            "(SELECT id FROM song_queue WHERE discord_id=? AND status IN ('played','skipped','rejected','removed') "
            "ORDER BY id DESC LIMIT 100)", (discord_id, discord_id))
        self.conn.commit()

    def song_queue(self, discord_id, only_ready=False):
        """Waiting songs in play order (approved ones; with only_ready=False also those waiting for approval)."""
        states = "('queued')" if only_ready else "('queued','approval')"
        return self.conn.execute(f"SELECT * FROM song_queue WHERE discord_id=? AND status IN {states} ORDER BY sort, id",
                                 (discord_id,)).fetchall()

    def song_current(self, discord_id):
        return self.conn.execute("SELECT * FROM song_queue WHERE discord_id=? AND status='playing' ORDER BY id DESC LIMIT 1",
                                 (discord_id,)).fetchone()

    def song_get(self, discord_id, song_id):
        return self.conn.execute("SELECT * FROM song_queue WHERE discord_id=? AND id=?", (discord_id, song_id)).fetchone()

    def song_history(self, discord_id, limit=10):
        return self.conn.execute("SELECT * FROM song_queue WHERE discord_id=? AND status IN ('played','skipped','rejected') "
                                 "ORDER BY done_at DESC, id DESC LIMIT ?", (discord_id, limit)).fetchall()

    def song_set_status(self, song_id, status):
        done = int(time.time()) if status in ("played", "skipped", "rejected", "removed") else None
        self.conn.execute("UPDATE song_queue SET status=?, done_at=COALESCE(?, done_at) WHERE id=?", (status, done, song_id))
        self.conn.commit()

    def song_set_seconds(self, song_id, seconds):
        self.conn.execute("UPDATE song_queue SET seconds=? WHERE id=?", (seconds, song_id))
        self.conn.commit()

    def song_move(self, discord_id, song_id, where: str) -> bool:
        """Move a waiting song 'up', 'down' or to the 'top' of the queue."""
        q = self.song_queue(discord_id)
        i = next((i for i, r in enumerate(q) if r["id"] == song_id), None)
        if i is None:
            return False
        if where == "top":
            new = q[0]["sort"] - 1
        elif where == "up" and i > 0:
            new = (q[i - 1]["sort"] + (q[i - 2]["sort"] if i > 1 else q[i - 1]["sort"] - 1)) / 2
        elif where == "down" and i < len(q) - 1:
            new = (q[i + 1]["sort"] + (q[i + 2]["sort"] if i + 2 < len(q) else q[i + 1]["sort"] + 1)) / 2
        else:
            return True
        self.conn.execute("UPDATE song_queue SET sort=? WHERE id=?", (new, song_id))
        self.conn.commit()
        return True

    def song_clear(self, discord_id):
        self.conn.execute("UPDATE song_queue SET status='removed', done_at=? WHERE discord_id=? AND status IN ('queued','approval')",
                          (int(time.time()), discord_id))
        self.conn.commit()

    # ----- channel-points redeem -----
    REWARD_FIELDS = {"reward_id", "sub_id", "title", "cost", "cooldown", "per_stream", "per_user", "ask_number",
                     "enabled", "prompt_count", "last_error"}

    def reward_get(self, discord_id):
        return self.conn.execute("SELECT r.*, l.twitch_login FROM twitch_rewards r LEFT JOIN twitch_links l "
                                 "ON l.discord_id=r.discord_id WHERE r.discord_id=?", (discord_id,)).fetchone()

    def reward_by_reward_id(self, reward_id):
        if not reward_id:
            return None
        return self.conn.execute("SELECT r.*, l.twitch_login FROM twitch_rewards r LEFT JOIN twitch_links l "
                                 "ON l.discord_id=r.discord_id WHERE r.reward_id=?", (reward_id,)).fetchone()

    def reward_rows(self):
        return self.conn.execute("SELECT r.*, l.twitch_login FROM twitch_rewards r LEFT JOIN twitch_links l "
                                 "ON l.discord_id=r.discord_id WHERE r.access_token IS NOT NULL").fetchall()

    def reward_connect(self, discord_id, twitch_id, access_token, refresh_token):
        self.conn.execute(
            "INSERT INTO twitch_rewards (discord_id, twitch_id, access_token, refresh_token, connected_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(discord_id) DO UPDATE SET twitch_id=excluded.twitch_id, access_token=excluded.access_token, "
            "refresh_token=excluded.refresh_token, last_error=NULL",
            (discord_id, str(twitch_id), access_token, refresh_token, int(time.time())))
        self.conn.commit()

    def reward_tokens(self, discord_id, access_token, refresh_token):
        self.conn.execute("UPDATE twitch_rewards SET access_token=?, refresh_token=? WHERE discord_id=?",
                          (access_token, refresh_token, discord_id))
        self.conn.commit()

    def reward_tokens_lost(self, discord_id):
        self.conn.execute("UPDATE twitch_rewards SET access_token=NULL, refresh_token=NULL WHERE discord_id=?", (discord_id,))
        self.conn.commit()

    def reward_set(self, discord_id, **fields):
        bad = set(fields) - self.REWARD_FIELDS
        assert not bad, bad
        if fields:
            self.conn.execute(f"UPDATE twitch_rewards SET {', '.join(k + '=?' for k in fields)} WHERE discord_id=?",
                              (*fields.values(), discord_id))
            self.conn.commit()

    def reward_remove(self, discord_id):
        self.conn.execute("DELETE FROM twitch_rewards WHERE discord_id=?", (discord_id,))
        self.conn.execute("DELETE FROM song_rewards WHERE discord_id=?", (discord_id,))
        self.conn.commit()

    # ----- the song-request redeem -----
    SONG_REWARD_FIELDS = {"reward_id", "sub_id", "title", "cost", "cooldown", "per_stream", "per_user", "enabled", "last_error"}

    def songreward_get(self, discord_id):
        return self.conn.execute("SELECT * FROM song_rewards WHERE discord_id=?", (discord_id,)).fetchone()

    def songreward_by_reward_id(self, reward_id):
        if not reward_id:
            return None
        return self.conn.execute("SELECT * FROM song_rewards WHERE reward_id=?", (reward_id,)).fetchone()

    def songreward_rows(self):
        return self.conn.execute("SELECT * FROM song_rewards WHERE reward_id IS NOT NULL").fetchall()

    def songreward_set(self, discord_id, **fields):
        bad = set(fields) - self.SONG_REWARD_FIELDS
        assert not bad, bad
        self.conn.execute("INSERT OR IGNORE INTO song_rewards (discord_id) VALUES (?)", (discord_id,))
        if fields:
            self.conn.execute(f"UPDATE song_rewards SET {', '.join(k + '=?' for k in fields)} WHERE discord_id=?",
                              (*fields.values(), discord_id))
        self.conn.commit()

    def twitch_unlink(self, discord_id):
        self.conn.execute("DELETE FROM twitch_rewards WHERE discord_id=?", (discord_id,))
        self.conn.execute("DELETE FROM song_rewards WHERE discord_id=?", (discord_id,))
        self.conn.execute("DELETE FROM song_queue WHERE discord_id=?", (discord_id,))
        self.conn.execute("DELETE FROM song_settings WHERE discord_id=?", (discord_id,))
        self.conn.execute("DELETE FROM spotify_links WHERE discord_id=?", (discord_id,))
        self.conn.execute("DELETE FROM twitch_sound WHERE discord_id=?", (discord_id,))
        self.conn.execute("DELETE FROM twitch_mod_access WHERE discord_id=?", (discord_id,))
        self.conn.execute("DELETE FROM twitch_timers WHERE discord_id=?", (discord_id,))
        self.conn.execute("DELETE FROM twitch_custom WHERE discord_id=?", (discord_id,))
        self.conn.execute("DELETE FROM twitch_links WHERE discord_id=?", (discord_id,))
        self.conn.commit()

    def twitch_channels(self) -> set[str]:
        return {r[0] for r in self.conn.execute("SELECT twitch_login FROM twitch_links WHERE enabled=1")}

    def lol_accounts_of(self, discord_id):
        """Every LoL account this person linked in any server (deduplicated)."""
        out = {}
        for r in self.conn.execute("SELECT * FROM accounts WHERE discord_id=? AND game='lol' ORDER BY linked_at",
                                   (discord_id,)):
            out.setdefault(r["puuid"], r)
        return list(out.values())


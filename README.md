<img align="left" src="assets/icon.png" width="72" alt="LumenBot">

# LumenBot

A Discord and Twitch bot for League of Legends and Valorant.

<br clear="left">

**[Add it to Discord →](https://lumenbot.2-28-43-112.sslip.io/)** &nbsp;·&nbsp; **[Twitch commands →](https://lumenbot.2-28-43-112.sslip.io/twitch)**

It posts every ranked game in your server with the LP or RR it won or lost. Riot's match data doesn't say how much LP a game was worth, so the bot works it out itself, promotions and dodges included.

On Twitch it answers `!rank`, `!today` and `!lastgame`, runs custom commands and timers, and lets chat set off jumpscare sounds that play straight into OBS. Streamers and their mods set it all up on the web dashboard.

<sub>Python · discord.py · aiohttp · SQLite · open-source under MIT</sub>

<br>

---

<br>

## Discord

The bot tracks games for every linked account:
- posts every new game (win/loss, champion/agent, K/D/A, CS or ACS/HS%, **LP/RR gained or lost**, current rank, promotions)
- `/stats`: games, winrate, average K/D/A, net LP/RR, rank progress and most-played picks over 24h, 7d, 30d or all time
- `/recent`: your last 10 games
- `/leaderboard`: the server ranked by LP/RR gained

## Commands
| Command | What it does |
|---|---|
| `/link lol riot_id server` | Link a LoL account (`Name#TAG`, e.g. `euw1`). Run it again to add more accounts (up to 5 per game) |
| `/link valorant riot_id [region]` | Link a Valorant account (region is detected automatically) |
| `/unlink [game] [account]` | Remove one account, a game's accounts, or everything |
| `/main account` | Choose which account commands use by default (⭐ main) |
| `/accounts [user]` | Show linked accounts |
| `/setchannel [channel]` | (Manage Server) Choose where match posts go |
| `/modes game` | (Manage Server) Choose which game modes get posted (default: Ranked Solo/Duo, Competitive) |
| `/stats game [period] [user] [account]` | Progress summary (any linked account, default the main) |
| `/recent game [user] [account]` | Last 10 games |
| `/leaderboard game [period]` | LP/RR gains, highest first |
| `/lastgame game [user] [account]` | Full scoreboard of the most recent game |
| `/game skinguess [game]` | Practice: name the champion/weapon, then pick the skin from 4 options (anyone can guess, 3 lives) |
| `/game dailyskin [game]` | Daily skin per game, private round, +1 coin if solved |
| `/wallet [user]` | Coins, daily streak and solves |
| `/game top` | Richest players in the server |
| `/shop` | Button-driven coin shop: hint tokens, streak freezes, titles |

## Setup
1. **Discord bot:** go to https://discord.com/developers/applications, create an app, open **Bot**, then **Reset Token** and copy the token.
   Invite it with **OAuth2 → URL Generator** using the scopes `bot` and `applications.commands` and the permissions *View Channel*, *Send Messages* and *Embed Links* (`19456`).
   The "Add to Discord" buttons in `web/*.html` point at the official LumenBot app: change `client_id=` to your own app's ID.
2. **Riot key (LoL):** https://developer.riotgames.com. The dev key expires every 24h, so for a bot that keeps running apply for a *Personal API Key* (free).
3. **HenrikDev key (Valorant):** Riot only gives Valorant match data to approved production apps, so this uses the community HenrikDev API. Get a free key from the Discord linked at https://docs.henrikdev.xyz.
4. Install and run:
   ```powershell
   cd rankbot
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   copy .env.example .env   # then fill in the keys (see the comments in it)
   python bot.py
   ```
5. In your server, run `/setchannel` in the channel you want, then have everyone run `/link`.

## Twitch chat bot

Streamers connect their channel at `/twitch` on the website (Discord sign-in, then Twitch sign-in with no permissions). LumenBot then answers `!rank !elo !lastgame !score !today !bans !runes !average !mmr !cutoff !vs !with !as !pros !lumen` in their chat, using the League account they linked. The streamer and their mods can also make commands from chat with `!addcom !name reply`, `!editcom` and `!delcom`, and timed messages with `!addtimer <minutes> message`, `!timers` and `!deltimer <number>`. `!playsound` plays a random sound from the `sounds/` folder on stream: the streamer adds a private overlay link (`/overlay/<secret>`) to OBS as a Browser source, and the website pushes each sound to it as a server-sent event (ffprobe is used for sound lengths). Each channel picks which default sounds it uses and can upload up to 20 of its own on the dashboard; uploads are checked with ffprobe, cut to 15 s and volume-levelled by ffmpeg, and stored once in `sounds-user/` (duplicates are found by fingerprint, including copies of the default sounds). Affiliates and partners can also let LumenBot create a channel-points redeem ("PlaySound (number)") from the dashboard (`channel:manage:redemptions`): redemptions arrive through an EventSub webhook at `/twitch/eventsub` (so `PUBLIC_URL` must be HTTPS on port 443), and points are refunded when a sound can't play. Song requests (`!sr <YouTube or SoundCloud link>`) need no API keys: links are checked with the public oEmbed endpoints and play in the official embedded players on a second OBS source (`/overlay/<secret>/songs`), which reports each song's length when it starts so the length limit can be enforced. Streamers can also sign in with Spotify on the dashboard (Web API authorization code flow, scopes `user-read-playback-state user-modify-playback-state user-read-currently-playing`): Spotify links and `!sr song name` searches then play in the streamer's own Spotify app (Premium needed), in queue order with the other requests. A "Song request" channel-points redeem can be created the same way as the sound one (it shares the Twitch permission and the webhook); viewers type a link or song name, and the redemption is refunded when the song can't be queued. This needs `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET` from a Spotify app with the redirect URI `<PUBLIC_URL>/spotify/callback`; while the Spotify app is in development mode, each streamer's Spotify account has to be added under User Management. Twitch mods can manage a channel's settings on the dashboard after verifying with Twitch (`user:read:moderated_channels`, checked every 24 h); the streamer can switch this off (variables: `{user}` `{touser}` `{pick:a|b}` `{rand:1-100}` and more).

One-time owner setup:
1. Create a Twitch account for the bot.
2. Register an app at https://dev.twitch.tv/console/apps (category Chat Bot, confidential client). Set the redirect URL to `PUBLIC_URL/twitch/callback`.
3. Put `TWITCH_CLIENT_ID` and `TWITCH_CLIENT_SECRET` in `.env` and restart.
4. Sign in on `/twitch` with the bot owner's Discord account and click **Log in the bot account**. Pick the bot's Twitch account.

`!pros` reads `pros.json`, a list of `{"name": "...", "puuid": "..."}` entries. It is empty by default.

## How LP/RR is worked out
- **Valorant:** the change for each game comes straight from the RR history, so it's exact. A ranked game is held back for up to 90 minutes until its RR entry appears.
- **League:** Riot's match data doesn't include LP, so the bot saves your LP after every check and gives the difference to the game(s) that came after it. With one game between checks the number is exact. With several, the total goes on the latest game and is shown as "over last N games". Promotions and demotions are handled. LP lost from dodges gets added to your next game.
- Only games played after linking count toward LP/RR. Linking imports your last ~10 games for K/D/A stats.

## Running the website
`python bot.py` also starts the website (dashboard, Twitch setup, OBS overlay) on `127.0.0.1:WEB_PORT`. Put a reverse proxy with HTTPS in front of it (e.g. Caddy: `your.domain { reverse_proxy 127.0.0.1:8787 }`) and set `PUBLIC_URL` to that address. The private admin site (`python admin.py`, `127.0.0.1:ADMIN_PORT`) needs `ADMIN_USER` and a hash made with `python set_admin_password.py`.

## Not included in this repo
- **Sound files** for `!playsound`: put your own short mp3/wav/ogg files in a `sounds/` folder next to `bot.py` (numbered by file name, e.g. `01-boo.mp3`; up to 40, cut at 15 s). Needs `ffprobe` (part of ffmpeg) for the lengths shown on the dashboard. Use a different folder by setting the `SOUNDS_DIR` environment variable before starting.
- **`web/static/img/lumen-art.jpg`**, the background art on the website: add your own image with that name, or the background is left plain.
- `.env`, the database and anything else with secrets or user data.

Optional files: `pros.json` for `!pros` (or the `PROS_FILE` environment variable) and the Inter font in `/usr/share/fonts/opentype/inter` or `FONT_DIR` for the scoreboard images.

## Licence
MIT, see [LICENSE](LICENSE). LumenBot isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Riot Games and all associated properties are trademarks or registered trademarks of Riot Games, Inc.

## Notes
- Default rate limits are fine for a group of friends with a 5-minute poll. With lots of accounts, raise `POLL_MINUTES`.
- Data is stored in `rankbot.db` (SQLite).

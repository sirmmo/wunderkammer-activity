# wunderkammer-activity

The small service behind [Wunderkammer](https://ingmmo.com/wunderkammer/)'s Discord Activity
(application `1588084298362261668`). Discord's proxy reaches it at
`https://1588084298362261668.discordsays.com/.proxy/wk/...` (URL mapping `/wk` →
`wk-activity.fantasymaps.org`). The game's side is `js/activity.js` in sirmmo/wunderkammer; its
README (*Discord*) tells the whole story.

| Route | What it does |
|---|---|
| `POST /token` `{"code"}` | The code from the SDK's `authorize()` → Discord's `/oauth2/token` with the client secret (a Docker secret) → `{"access_token", "token_type", "expires_in", "scope"}`. The refresh token is never passed on. |
| `POST /room` `{"room", "claim"?, "code"?, "stale"?}` + `Authorization: Bearer <access token>` | The call's room. `room` is the 8-character id the game derives from the Activity instance. Ask (`{}`): `{"code", "host"}` if the call's Lilienstern room is open, `{"wait", "host"}` while someone sets the table, else `{}`. `claim`: the right to set the table for 45 seconds (`{"host": true}`). `code`: the room is open (from the one who set it). `stale`: that code's room is gone from Lilienstern. The bearer is checked with Discord's `/users/@me` (kept ten minutes). |
| `GET /img/<host>/<path>` | An image of the game's collections: hosts and paths from an allowlist (`IMG_HOSTS`: the Met, the Art Institute of Chicago's IIIF, Micrio's IIIF for the Rijksmuseum, Wikimedia Commons), redirects followed only within it, JPEG/PNG/WebP/GIF/AVIF only (no SVG), 8 MB at most, cached in memory (64 MB) and for a week by the browser. Not used by the game today (its images are packed with it): there for the originals. `WK_IMG=off` turns it off. |
| `GET /health` | `ok` |

POSTs from a page must come from the Activity's origin (`WK_ORIGINS`). Simple per-address limits
(30 token exchanges, 240 room calls, 600 images a minute). The log has methods and paths only, never
a code, a token or a body.

Only Python's standard library; one process, threads. Settings (environment):

| Variable | Default |
|---|---|
| `WK_ADDR` | `0.0.0.0:8080` |
| `WK_CLIENT_ID` | `1588084298362261668` |
| `WK_CLIENT_SECRET_FILE` | `/run/secrets/discord_wunderkammer_secret` |
| `WK_DISCORD_API` | `https://discord.com/api/v10` |
| `WK_ORIGINS` | `https://1588084298362261668.discordsays.com` |
| `WK_IMG`, `WK_IMG_MAX_BYTES`, `WK_IMG_CACHE_BYTES` | `on`, 8 MB, 64 MB |
| `WK_ROOM_TTL`, `WK_LEASE_SECONDS`, `WK_MAX_ROOMS` | 12 hours, 45, 20000 |

Tests (a fake Discord API on localhost):

```sh
docker run --rm -v "$PWD:/w:ro" -w /w python:3.12-slim python -m unittest -v test_server
```

The whole Activity, headless, with this service in it: `sh tests/activity/run.sh` in the game's
checkout. Deploying: DEPLOY.md.

Licence: GPL-3.0-or-later, as the game.

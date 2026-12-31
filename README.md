# wunderkammer-activity

The small service behind the Discord Activities of the ingmmo.com games: first
[Wunderkammer](https://ingmmo.com/wunderkammer/) (application `1588084298362261668`), and any other
game's application configured beside it (*Several games*, below). Discord's proxy reaches it at
`https://<app id>.discordsays.com/.proxy/<prefix>/...`: Wunderkammer's URL mapping is `/wk` →
`wk-activity.fantasymaps.org`. The game's side is `js/activity.js` in sirmmo/wunderkammer; its
README (*Discord*) tells the whole story.

## Several games

Each Discord Activity is an application of its own, with its own client secret and its own
origin (`https://<app id>.discordsays.com`). One service serves them all; every request belongs
to one application, decided in this order:

1. **The Origin** that Discord's proxy forwards: `https://<app id>.discordsays.com` (or another
   origin configured for that application). An Origin that belongs to no application: 403.
2. Without an Origin (curl, tests), **the body's `"app": "<app id>"`** on `POST /token` and
   `POST /room`. An unknown id: 400. A page may send it too; if it does, it must agree with its
   Origin (else 400).
3. Without either, **the first application** (Wunderkammer): the service as it was.

So a game's page needs nothing new: it calls `/.proxy/<prefix>/token` and `/.proxy/<prefix>/room`
exactly as Wunderkammer does, and its Origin says which game it is. Sending `"app"` as well is
harmless and makes the request self-describing.

Per application: the token exchange uses its client id and its secret file; **its own rooms** (the
same 8-character room id in two games is two rooms, so two games never share a table; each game
also derives its room ids with its own prefix); its own rate limits per address; and `GET /img`
only if it has the `img` flag (a request whose Origin or Referer is a game without it gets 403;
the allowlist of hosts is Wunderkammer's collections).

Configured with `WK_APPS`, comma-separated entries `<app id>:<secret file>[:img]`:

```
WK_APPS=1588084298362261668:/run/secrets/discord_wunderkammer_secret:img,1588129457246576693:/run/secrets/discord_opendorf_secret,1588129523227033714:/run/secrets/discord_columninches_secret
```

| Game | Application | Docker secret | URL mapping to this host |
|---|---|---|---|
| Wunderkammer | `1588084298362261668` | `discord_wunderkammer_secret` | `/wk` |
| OpenDorf | `1588129457246576693` | `discord_opendorf_secret` | `/act` |
| Column Inches | `1588129523227033714` | `discord_columninches_secret` | its own (`/act` suggested) |

Each entry's origin is `https://<app id>.discordsays.com`. A third (fourth…) game is one more entry,
one more Docker secret (stack.yml) and the game's URL mapping to this host. Without `WK_APPS` the
service is Wunderkammer's alone, from `WK_CLIENT_ID`, `WK_CLIENT_SECRET_FILE` and `WK_ORIGINS`, as
it always was (with `WK_APPS`, `WK_ORIGINS` adds origins to the first entry).

A game's page derives its call's room id as Wunderkammer's `roomCode` does (eight characters of
`ABCDEFGHJKLMNPQRSTUVWXYZ23456789` from SHA-256 of `<game>/<app id>/<instance id>`); the service
only checks the shape (`^[A-HJ-NP-Z2-9]{8}$`).

| Route | What it does |
|---|---|
| `POST /token` `{"code"}` | The code from the SDK's `authorize()` → Discord's `/oauth2/token` with the client secret (a Docker secret) → `{"access_token", "token_type", "expires_in", "scope"}`. The refresh token is never passed on. |
| `POST /room` `{"room", "claim"?, "code"?, "stale"?, "done"?}` + `Authorization: Bearer <access token>` | The call's room. `room` is the 8-character id the game derives from the Activity instance. Ask (`{}`): `{"code", "host"}` if the call's Lilienstern room is open, `{"wait", "host"}` while someone sets the table, else `{}`. `claim`: the right to set the table for 45 seconds (`{"host": true}`). `code`: the room is open (from the one who set it). `stale`: that code's room is gone from Lilienstern. `done`: the call's game in that room is over: the call's table is free again (as with `stale`), and the service remembers the room (the call's last 16) so that it never becomes the call's table again, whoever names it with `code` later. The games send `stale` and `done` together, so that a service without `done` frees the table too. The bearer is checked with Discord's `/users/@me` (kept ten minutes). |
| `GET /img/<host>/<path>` | An image of the game's collections: hosts and paths from an allowlist (`IMG_HOSTS`: the Met, the Art Institute of Chicago's IIIF, Micrio's IIIF for the Rijksmuseum, Wikimedia Commons), redirects followed only within it, JPEG/PNG/WebP/GIF/AVIF only (no SVG), 8 MB at most, cached in memory (64 MB) and for a week by the browser. Not used by the game today (its images are packed with it): there for the originals. `WK_IMG=off` turns it off. |
| `GET /health` | `ok` |

POSTs from a page must come from one of the Activities' origins. Simple per-address limits, for
each application (30 token exchanges, 240 room calls a minute), and 600 images a minute. The log has methods and paths only, never
a code, a token or a body.

Only Python's standard library; one process, threads. Settings (environment):

| Variable | Default |
|---|---|
| `WK_ADDR` | `0.0.0.0:8080` |
| `WK_APPS` | unset: one application, from the next three (*Several games*) |
| `WK_CLIENT_ID` | `1588084298362261668` |
| `WK_CLIENT_SECRET_FILE` | `/run/secrets/discord_wunderkammer_secret` |
| `WK_DISCORD_API` | `https://discord.com/api/v10` |
| `WK_ORIGINS` | `https://1588084298362261668.discordsays.com` |
| `WK_IMG`, `WK_IMG_MAX_BYTES`, `WK_IMG_CACHE_BYTES` | `on` (off anyway when no application has `img`), 8 MB, 64 MB |
| `WK_ROOM_TTL`, `WK_LEASE_SECONDS`, `WK_MAX_ROOMS` | 12 hours, 45, 20000 |

Tests (a fake Discord API on localhost):

```sh
docker run --rm -v "$PWD:/w:ro" -w /w python:3.12-slim python -m unittest -v test_server
```

The whole Activity, headless, with this service in it: `sh tests/activity/run.sh` in the game's
checkout. Deploying: DEPLOY.md.

Licence: GPL-3.0-or-later, as the game.

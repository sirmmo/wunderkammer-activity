# Deploying the Discord Activities (Wunderkammer, OpenDorf, Column Inches)

## Adding OpenDorf and Column Inches to the live service

The service is live for Wunderkammer alone (`WK_CLIENT_ID`, …). The `multi-app` branch serves the
three applications (`WK_APPS` in stack.yml; README.md, *Several games*), and Wunderkammer's
requests go on exactly as before (its page sends its own Origin; a request that names no game is
still Wunderkammer's). In this order; nothing is deployed until the user says so:

1. The two new secrets (the files the user keeps; never in the repo, never printed):
   ```sh
   docker secret create discord_opendorf_secret /root/secrets/discord_opendorf_secret
   docker secret create discord_columninches_secret /root/secrets/discord_columninches_secret
   ```
   (stack.yml names both; a deploy before they exist fails, and the old task keeps running.)
2. Merge `multi-app` into `main`, build and deploy as in *1. The service* below. Then:
   ```sh
   curl -s https://wk-activity.fantasymaps.org/health     # ok
   docker service logs wunderkammer-activity_web 2>&1 | tail -1   # three apps, each "secret present"
   ```
   and Wunderkammer in Discord still signs in and finds its table (its rooms are kept in memory:
   a redeploy forgets the calls' tables, so redeploy between games, as ever).
3. Lilienstern: append `https://1588129457246576693.discordsays.com` (OpenDorf) and
   `https://1588129523227033714.discordsays.com` (Column Inches) to `LIL_ORIGINS` (*2.* below).
4. Each game's site, then its Developer Portal (its own README, *Discord*): the URL mapping to
   `wk-activity.fantasymaps.org` (`/act`), `/lil` → `lilienstern.fantasymaps.org`, `/` → the game.

Rolling back: deploy the previous image with the previous stack.yml (git show main:stack.yml); the
two extra secrets can stay.

---

# Wunderkammer's Discord Activity (as first deployed)

Four pieces, in this order. Nothing here is deployed until the user says so.

1. **This service** (wunderkammer-activity) at `https://wk-activity.fantasymaps.org`.
2. **Lilienstern** lets the Activity's pages connect (one origin more).
3. **The game's site** (sirmmo/wunderkammer, branch `discord-activity` merged to `main`): GitHub
   Pages then carries `js/activity.js` and `vendor/discord-sdk/`.
4. **The Developer Portal** (application `1588084298362261668`): Activities on, the URL mappings,
   OAuth2, installation; then install it in the test guild and launch it from a voice channel.

The order matters only in that the Portal's mappings point at 1 to 3: set them last (or first, and
nothing works until the rest is up; nothing breaks for the web either way).

## 1. The service

DNS: nothing to add. `*.fantasymaps.org` already resolves to this server (51.15.160.236, the
wildcard record in the fantasymaps.org zone on Cloudflare; `wk-activity.fantasymaps.org` answers
it today), and Traefik's `basic` resolver gets the certificate by HTTP challenge as for
`lilienstern.` and `packs.`. If you prefer an explicit record: `wk-activity  A  51.15.160.236`,
DNS only (grey cloud), in **fantasymaps.org** (not ofthemultiverse.org).

```sh
cd /srv/games/wunderkammer-activity
# the client secret, once (the file the user keeps; never in the repo, never printed):
docker secret create discord_wunderkammer_secret /root/secrets/discord_wunderkammer_secret
docker build -t wunderkammer-activity:$(git rev-parse --short HEAD) .
WK_IMAGE=wunderkammer-activity:$(git rev-parse --short HEAD) docker stack deploy -c stack.yml wunderkammer-activity
curl -s https://wk-activity.fantasymaps.org/health                        # ok
curl -s -o /dev/null -w '%{http_code}\n' https://wk-activity.fantasymaps.org/img/evil.example/x   # 403
```

A new secret (rotation): a Docker secret cannot change, so create `discord_wunderkammer_secret_v2`
and set `name: discord_wunderkammer_secret_v2` under `secrets:` in stack.yml (mounted under the same
name), then deploy again.

One replica: which Lilienstern room each call plays in is kept in memory. A restart forgets it.
The rooms themselves live on in Lilienstern, and the people in one stay in it, but someone who
reloads the Activity, or joins the call afterwards, is offered a new table instead. Redeploy between
games.

## 2. Lilienstern

Add the Activity's origin to `LIL_ORIGINS` in `/srv/lilienstern/deploy/server/stack.yml`:

```
LIL_ORIGINS: https://ingmmo.com,...,https://*.itch.zone,https://1588084298362261668.discordsays.com
```

and redeploy Lilienstern as usual (`tools/deploy-server.sh`). Only that: no code change. Without
it the room server refuses the Activity's WebSocket with 403 (the game's smoke checks both: the
list as deployed gives 403, with the origin added 101). The exact origin is better than
`https://*.discordsays.com`, which would let every Discord Activity in.

## 3. The game

Merge `discord-activity` into `main` of sirmmo/wunderkammer and push: the Pages workflow copies
`vendor/discord-sdk/` into the site. Wavedash and itch.io builds are unchanged (they carry the two
small modules, never loaded there, and no SDK).

## 4. The Developer Portal (https://discord.com/developers/applications/1588084298362261668)

- **OAuth2**: the Client Secret is the one in `/root/secrets/discord_wunderkammer_secret`. Under
  *Redirects* add `https://127.0.0.1` (a placeholder: the Activity's authorize flow needs a redirect
  registered, and never goes there).
- **Activities → Settings**: *Enable Activities* on (Discord then creates the app's *Launch* entry
  point command). *Supported Platforms*: Web/Desktop, iOS, Android. Mobile orientation: unlocked
  (the game has a portrait and a landscape layout), or portrait if you prefer.
- **Activities → URL Mappings**:

  | Prefix | Target |
  |---|---|
  | `/` (root) | `ingmmo.com/wunderkammer` |
  | `/lil` | `lilienstern.fantasymaps.org` |
  | `/wk` | `wk-activity.fantasymaps.org` |

- **Installation**: *Installation Contexts*: **Guild Install** on (needed to launch it in a
  server's voice channel); **User Install** too if you want to launch it in DMs and group calls.
  *Install Link*: Discord Provided Link, scope `applications.commands` (no bot, no permissions).
- **App Testers** (while the app is not public): add the Discord accounts that should be able to
  launch it besides you and your team; each accepts the invitation in Discord. Until the app is
  Discoverable, the Activity appears only for those people.

### Trying it in the test guild (816974264108187708)

1. Install it there: open
   `https://discord.com/oauth2/authorize?client_id=1588084298362261668&integration_type=0&scope=applications.commands&guild_id=816974264108187708&disable_guild_select=true`
   and authorize (you need *Manage Server* there).
2. Join a voice channel of that server; in the call's controls press the rocket (*Activities*,
   or *Start an Activity*), and choose Wunderkammer (under the apps of the server). On a phone: in the
   voice channel, the rocket in the call's controls. From a text channel, the app's `/launch` entry
   point command (or the App Launcher) starts it too.
3. The first time, Discord asks to let Wunderkammer know your name and picture (`identify`).
   The title page then says *Set the table for this call*; the others in the channel who start the
   Activity see that the table is being set and are taken to its lobby.
4. If something does not connect: Discord's own console (Ctrl+Shift+I in the desktop app, with
   developer mode on) shows the game's errors; the SDK forwards the page's console there too.

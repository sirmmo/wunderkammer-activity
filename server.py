"""wunderkammer-activity: the small service behind Wunderkammer's Discord Activity.

Discord's proxy maps https://<app id>.discordsays.com/.proxy/wk/... here (URL mapping `/wk`). Routes:

  POST /token   {"code"}                 the OAuth2 code from the SDK's authorize() for an access
                                          token (Discord's /oauth2/token, with the client secret
                                          from a Docker secret); answers {"access_token", ...}
  POST /room    {"room", ...}  Bearer     the call's room: which Lilienstern room code the people of
                                          one Activity instance play in (Lilienstern makes its own
                                          codes, so somebody must remember it): ask, claim the right
                                          to set the table, say the room is open, or that it is gone
  GET  /img/<host>/<path>                 an image of the game's open collections, from an
                                          allowlist of hosts and paths: GET only, image types only,
                                          a size cap, cached
  GET  /health                            "ok"

Only the standard library: one process, threads, state in memory (a restart forgets the calls'
rooms; the game asks again and someone sets the table anew). Run one replica.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_ID = "1588084298362261668"
USER_AGENT = "WunderkammerActivity/1.0 (+https://ingmmo.com/wunderkammer/)"


def env(name: str, default: str) -> str:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


class Config:
    def __init__(self) -> None:
        self.addr = env("WK_ADDR", "0.0.0.0:8080")
        self.client_id = env("WK_CLIENT_ID", APP_ID)
        self.secret_file = env("WK_CLIENT_SECRET_FILE", "/run/secrets/discord_wunderkammer_secret")
        self.discord_api = env("WK_DISCORD_API", "https://discord.com/api/v10").rstrip("/")
        # Pages that may POST here: the Activity's own origin (Discord's proxy keeps the browser's
        # Origin). Requests without an Origin (curl, tests) are let through to the checks below.
        self.origins = {o.strip().rstrip("/") for o in env("WK_ORIGINS", f"https://{APP_ID}.discordsays.com").split(",") if o.strip()}
        self.img_max = int(env("WK_IMG_MAX_BYTES", str(8 * 1024 * 1024)))
        self.img_cache = int(env("WK_IMG_CACHE_BYTES", str(64 * 1024 * 1024)))
        self.img = env("WK_IMG", "on") != "off"
        self.room_ttl = int(env("WK_ROOM_TTL", str(12 * 3600)))
        self.lease = int(env("WK_LEASE_SECONDS", "45"))
        self.max_rooms = int(env("WK_MAX_ROOMS", "20000"))

    def secret(self) -> str:
        with open(self.secret_file, encoding="utf-8") as f:
            return f.read().strip()


# The hosts the game's works' images come from (data/artworks*.json, `image_url`), each with the
# paths its images live under. Nothing else is fetched.
IMG_HOSTS = {
    "images.metmuseum.org": ("/CRDImages/",),
    "images2.metmuseum.org": ("/CRDImages/",),   # where images.metmuseum.org redirects
    "www.artic.edu": ("/iiif/2/",),
    "iiif.micr.io": ("/",),
    "upload.wikimedia.org": ("/wikipedia/commons/",),
    "thumb.wikimedia.org": ("/wikipedia/commons/thumb/",),
}
IMG_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif", "image/avif"}   # no SVG: it can carry script

CODE_RE = re.compile(r"^[A-Za-z0-9]{10,64}$")
ROOM_RE = re.compile(r"^[A-HJ-NP-Z2-9]{8}$")          # js/activity-core.js roomCode()
URL_SAFE = "/%,:()!~*'-_."
LIL_CODE_RE = re.compile(r"^[A-Z0-9]{4,8}$")           # a Lilienstern room code


def allowed_image(host: str, path: str) -> bool:
    prefixes = IMG_HOSTS.get(host)
    if not prefixes or ".." in path or "//" in path:
        return False
    return any(path.startswith(p) for p in prefixes)


class Limiter:
    """A fixed window per key: at most `n` calls a minute."""

    def __init__(self, n: int) -> None:
        self.n = n
        self.lock = threading.Lock()
        self.win: dict[str, tuple[int, int]] = {}

    def ok(self, key: str) -> bool:
        minute = int(time.time() // 60)
        with self.lock:
            if len(self.win) > 50000:
                self.win.clear()
            m, c = self.win.get(key, (minute, 0))
            if m != minute:
                m, c = minute, 0
            if c >= self.n:
                return False
            self.win[key] = (m, c + 1)
            return True


class Rooms:
    """The calls' rooms: room id (from the Activity instance) -> the Lilienstern room it plays in."""

    def __init__(self, ttl: int, lease: int, cap: int) -> None:
        self.ttl, self.lease, self.cap = ttl, lease, cap
        self.lock = threading.Lock()
        self.rooms: OrderedDict[str, dict] = OrderedDict()

    def _get(self, room: str, now: float) -> dict:
        r = self.rooms.get(room)
        if r and now - r["touched"] > self.ttl:
            del self.rooms[room]
            r = None
        if r is None:
            r = {"code": None, "host": None, "host_name": "", "lease": 0.0, "touched": now}
            self.rooms[room] = r
            while len(self.rooms) > self.cap:
                self.rooms.popitem(last=False)
        r["touched"] = now
        self.rooms.move_to_end(room)
        return r

    def handle(self, room: str, user: dict, body: dict, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        with self.lock:
            r = self._get(room, now)
            stale = body.get("stale")
            if isinstance(stale, str) and r["code"] and stale == r["code"]:
                # The room is gone from Lilienstern (it closes rooms idle for hours): forget it.
                r.update(code=None, host=None, host_name="", lease=0.0)
            code = body.get("code")
            if isinstance(code, str) and LIL_CODE_RE.match(code):
                # The room is open. The one who set the table says so; anyone may, if nobody holds
                # the lease (a host whose lease ran out while the dialog was open).
                if r["code"] is None and (r["host"] in (None, user["id"]) or now > r["lease"]):
                    r.update(code=code, host=user["id"], host_name=user["name"], lease=0.0)
                return {"code": r["code"]}
            if r["code"]:
                return {"code": r["code"], "host": r["host_name"]}
            if body.get("claim"):
                if r["host"] in (None, user["id"]) or now > r["lease"]:
                    r.update(host=user["id"], host_name=user["name"], lease=now + self.lease)
                    return {"host": True}
            if r["host"] and now <= r["lease"] and r["host"] != user["id"]:
                return {"wait": True, "host": r["host_name"]}
            return {}


class Who:
    """Bearer tokens -> Discord users (GET /users/@me), remembered for ten minutes."""

    def __init__(self, api: str) -> None:
        self.api = api
        self.lock = threading.Lock()
        self.cache: dict[str, tuple[float, dict]] = {}

    def __call__(self, token: str) -> dict | None:
        key = hashlib.sha256(token.encode()).hexdigest()
        now = time.time()
        with self.lock:
            hit = self.cache.get(key)
            if hit and now - hit[0] < 600:
                return hit[1]
        req = urllib.request.Request(f"{self.api}/users/@me", headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=8) as res:
                u = json.loads(res.read(65536))
        except (urllib.error.URLError, ValueError, TimeoutError):
            return None
        if not isinstance(u, dict) or not re.match(r"^\d{5,25}$", str(u.get("id", ""))):
            return None
        user = {"id": str(u["id"]), "name": str(u.get("global_name") or u.get("username") or "")[:40]}
        with self.lock:
            if len(self.cache) > 20000:
                self.cache.clear()
            self.cache[key] = (now, user)
        return user


class Images:
    """A small cache of fetched images (bytes, type), least recently used out first."""

    def __init__(self, cap: int) -> None:
        self.cap = cap
        self.size = 0
        self.lock = threading.Lock()
        self.items: OrderedDict[str, tuple[bytes, str]] = OrderedDict()

    def get(self, key: str):
        with self.lock:
            v = self.items.get(key)
            if v:
                self.items.move_to_end(key)
            return v

    def put(self, key: str, body: bytes, ctype: str) -> None:
        if len(body) > self.cap // 8:
            return
        with self.lock:
            if key in self.items:
                return
            self.items[key] = (body, ctype)
            self.size += len(body)
            while self.size > self.cap and self.items:
                _, (b, _) = self.items.popitem(last=False)
                self.size -= len(b)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):   # redirects are followed by hand, each checked
        return None


_OPENER = urllib.request.build_opener(NoRedirect)


def open_upstream(req: urllib.request.Request):
    """Opens an upstream request (redirects not followed); the tests replace it."""
    return _OPENER.open(req, timeout=15)


def fetch_image(url: str, cfg: Config):
    """GETs an allowlisted image (following at most three redirects, each to an allowlisted place)."""
    for _ in range(4):
        u = urllib.parse.urlsplit(url)
        if u.scheme != "https" or not allowed_image(u.hostname or "", u.path):
            return 403, "not an image of the game's collections", None
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/webp,image/avif,image/*;q=0.8"})
        try:
            res = open_upstream(req)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                url = urllib.parse.urljoin(url, e.headers["Location"])
                continue
            return (404 if e.code == 404 else 502), f"upstream {e.code}", None
        except (urllib.error.URLError, TimeoutError, OSError):
            return 502, "upstream unreachable", None
        with res:
            ctype = (res.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype not in IMG_TYPES:
                return 415, "not an image", None
            n = res.headers.get("Content-Length")
            if n and n.isdigit() and int(n) > cfg.img_max:
                return 413, "too large", None
            body = res.read(cfg.img_max + 1)
            if len(body) > cfg.img_max:
                return 413, "too large", None
            return 200, ctype, body
    return 508, "too many redirects", None


def make_handler(cfg: Config, rooms: Rooms, who: Who, images: Images):
    token_limit = Limiter(30)
    room_limit = Limiter(240)
    img_limit = Limiter(600)

    class Handler(BaseHTTPRequestHandler):
        server_version = "wunderkammer-activity"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):   # paths only: never a code, a token or a body
            sys.stderr.write("%s %s\n" % (self.command, self.path.split("?")[0][:120]))

        def client(self) -> str:
            fwd = self.headers.get("X-Forwarded-For", "")
            return (fwd.split(",")[0].strip() or self.client_address[0])[:64]

        def send(self, status: int, body: bytes, ctype: str = "application/json", extra: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def json(self, status: int, obj: dict) -> None:
            self.send(status, json.dumps(obj).encode(), extra={"Cache-Control": "no-store"})

        def body(self) -> dict | None:
            n = self.headers.get("Content-Length", "")
            if not n.isdigit() or int(n) > 4096:
                return None
            try:
                v = json.loads(self.rfile.read(int(n)) or b"{}")
            except ValueError:
                return None
            return v if isinstance(v, dict) else None

        def origin_ok(self) -> bool:
            o = self.headers.get("Origin")
            return o is None or o.rstrip("/") in cfg.origins

        # ------------------------------------------------------------------ routes

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/health":
                return self.send(200, b"ok", "text/plain")
            if path.startswith("/img/"):
                return self.image(path[len("/img/"):], urllib.parse.urlsplit(self.path).query)
            self.json(404, {"error": "not found"})

        do_HEAD = do_GET

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            if not self.origin_ok():
                return self.json(403, {"error": "this page may not call here"})
            if path == "/token":
                return self.token()
            if path == "/room":
                return self.room()
            self.json(404, {"error": "not found"})

        def do_PUT(self):
            self.json(405, {"error": "method not allowed"})

        do_DELETE = do_PATCH = do_PUT

        def token(self):
            if not token_limit.ok(self.client()):
                return self.json(429, {"error": "slow down"})
            b = self.body()
            code = (b or {}).get("code")
            if not isinstance(code, str) or not CODE_RE.match(code):
                return self.json(400, {"error": "which code?"})
            try:
                secret = cfg.secret()
            except OSError:
                return self.json(503, {"error": "the exchange is not configured"})
            form = urllib.parse.urlencode({
                "client_id": cfg.client_id, "client_secret": secret,
                "grant_type": "authorization_code", "code": code,
            }).encode()
            req = urllib.request.Request(f"{cfg.discord_api}/oauth2/token", data=form, method="POST", headers={
                "Content-Type": "application/x-www-form-urlencoded", "User-Agent": USER_AGENT, "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=10) as res:
                    t = json.loads(res.read(65536))
            except urllib.error.HTTPError as e:
                return self.json(400 if e.code in (400, 401) else 502, {"error": "Discord refused the code" if e.code in (400, 401) else "Discord did not answer"})
            except (urllib.error.URLError, ValueError, TimeoutError):
                return self.json(502, {"error": "Discord did not answer"})
            if not isinstance(t, dict) or not isinstance(t.get("access_token"), str):
                return self.json(502, {"error": "Discord did not answer"})
            # The access token only: the refresh token stays nowhere (the Activity asks again next time).
            self.json(200, {k: t[k] for k in ("access_token", "token_type", "expires_in", "scope") if k in t})

        def room(self):
            if not room_limit.ok(self.client()):
                return self.json(429, {"error": "slow down"})
            auth = self.headers.get("Authorization", "")
            if not auth.startswith("Bearer ") or len(auth) > 300:
                return self.json(401, {"error": "sign in with Discord first"})
            b = self.body()
            if b is None or not isinstance(b.get("room"), str) or not ROOM_RE.match(b["room"]):
                return self.json(400, {"error": "which room?"})
            user = who(auth[len("Bearer "):].strip())
            if not user:
                return self.json(401, {"error": "sign in with Discord first"})
            self.json(200, rooms.handle(b["room"], user, b))

        def image(self, rest: str, query: str):
            if not cfg.img:
                return self.json(404, {"error": "not found"})
            if not img_limit.ok(self.client()):
                return self.json(429, {"error": "slow down"})
            host, _, path = rest.partition("/")
            path = "/" + path
            url = "https://" + host + urllib.parse.quote(urllib.parse.unquote(path), safe=URL_SAFE) + ("?" + query if query else "")
            if not allowed_image(host, path):
                return self.json(403, {"error": "not an image of the game's collections"})
            hit = images.get(url)
            if hit:
                status, ctype, body = 200, hit[1], hit[0]
            else:
                status, ctype, body = fetch_image(url, cfg)
                if status == 200:
                    images.put(url, body, ctype)
            if status != 200:
                return self.json(status, {"error": ctype})
            self.send(200, body, ctype, {
                "Cache-Control": "public, max-age=604800, immutable",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Cross-Origin-Resource-Policy": "cross-origin",
            })

    return Handler


def serve(cfg: Config | None = None) -> ThreadingHTTPServer:
    cfg = cfg or Config()
    host, _, port = cfg.addr.rpartition(":")
    httpd = ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(cfg, Rooms(cfg.room_ttl, cfg.lease, cfg.max_rooms), Who(cfg.discord_api), Images(cfg.img_cache)))
    httpd.daemon_threads = True
    return httpd


if __name__ == "__main__":
    c = Config()
    print(f"wunderkammer-activity on {c.addr}; client {c.client_id}; Discord API {c.discord_api}; "
          f"secret {'present' if os.path.exists(c.secret_file) else 'MISSING'}; origins {', '.join(sorted(c.origins))}; "
          f"images {'on' if c.img else 'off'}", flush=True)
    serve(c).serve_forever()

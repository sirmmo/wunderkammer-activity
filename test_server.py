"""Tests for server.py, against a fake Discord API on localhost (no real request leaves the machine).

    python -m unittest -v test_server        (or: docker run --rm -v "$PWD:/w" -w /w python:3.12-slim python -m unittest -v)
"""

import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from email.message import Message

import server

SECRET = "test-secret-not-real"
# Two more games' applications (placeholders: any id the service is configured with).
OPENDORF = "200000000000000001"
COLUMNS = "200000000000000002"
SECRETS = {server.APP_ID: SECRET, OPENDORF: "opendorf-secret-not-real", COLUMNS: "columns-secret-not-real"}


class FakeDiscord(BaseHTTPRequestHandler):
    """POST /oauth2/token and GET /users/@me, as Discord answers them."""
    seen = []

    def log_message(self, *a):
        pass

    def reply(self, status, obj):
        b = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        form = dict(x.split("=", 1) for x in self.rfile.read(n).decode().split("&"))
        FakeDiscord.seen.append(form)
        if self.path != "/oauth2/token" or form.get("client_secret") != SECRETS.get(form.get("client_id")) or form.get("grant_type") != "authorization_code":
            return self.reply(401, {"error": "invalid_client"})
        if form.get("code") != "goodcode1234":
            return self.reply(400, {"error": "invalid_grant"})
        self.reply(200, {"access_token": "tok-alice", "token_type": "Bearer", "expires_in": 604800, "refresh_token": "never-forwarded", "scope": "identify"})

    def do_GET(self):
        users = {"Bearer tok-alice": {"id": "100000000000000001", "username": "alice", "global_name": "Alice"},
                 "Bearer tok-bob": {"id": "100000000000000002", "username": "bob", "global_name": None}}
        u = users.get(self.headers.get("Authorization", ""))
        if self.path != "/users/@me" or not u:
            return self.reply(401, {"message": "401: Unauthorized"})
        self.reply(200, u)


def start(handler_or_server):
    t = threading.Thread(target=handler_or_server.serve_forever, daemon=True)
    t.start()
    return handler_or_server


class ServiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.discord = start(ThreadingHTTPServer(("127.0.0.1", 0), FakeDiscord))
        fd, cls.secret = tempfile.mkstemp()
        os.write(fd, (SECRET + "\n").encode())
        os.close(fd)
        os.environ.update({
            "WK_ADDR": "127.0.0.1:0",
            "WK_DISCORD_API": f"http://127.0.0.1:{cls.discord.server_address[1]}",
            "WK_CLIENT_SECRET_FILE": cls.secret,
            "WK_ORIGINS": "https://1588084298362261668.discordsays.com",
        })
        cls.svc = start(server.serve(server.Config()))
        cls.base = f"http://127.0.0.1:{cls.svc.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.svc.shutdown()
        cls.discord.shutdown()
        os.unlink(cls.secret)

    def call(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if r.headers.get("Content-Type") == "application/json" else raw), r.headers
        except urllib.error.HTTPError as e:
            raw = e.read()
            return e.code, (json.loads(raw) if raw[:1] == b"{" else raw), e.headers

    # ---------------------------------------------------------------- /token

    def test_token_exchange(self):
        s, b, h = self.call("POST", "/token", {"code": "goodcode1234"}, {"Origin": "https://1588084298362261668.discordsays.com"})
        self.assertEqual(s, 200)
        self.assertEqual(b["access_token"], "tok-alice")
        self.assertNotIn("refresh_token", b)
        self.assertEqual(h["Cache-Control"], "no-store")
        sent = FakeDiscord.seen[-1]
        self.assertEqual(sent["client_id"], server.APP_ID)
        self.assertNotIn("redirect_uri", sent)

    def test_token_refusals(self):
        self.assertEqual(self.call("POST", "/token", {"code": "badcode12345"})[0], 400)
        self.assertEqual(self.call("POST", "/token", {"code": "x"})[0], 400)
        self.assertEqual(self.call("POST", "/token", {"code": "goodcode1234"}, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.call("GET", "/token")[0], 404)
        s, b, _ = self.call("POST", "/token", {"code": "goodcode1234" * 400})
        self.assertEqual(s, 400)

    def test_token_without_secret(self):
        old = os.environ["WK_CLIENT_SECRET_FILE"]
        cfg = server.Config()
        cfg.secret_file = "/nonexistent/secret"
        svc = start(server.serve(cfg))
        try:
            base, self.base = self.base, f"http://127.0.0.1:{svc.server_address[1]}"
            s, b, _ = self.call("POST", "/token", {"code": "goodcode1234"})
            self.assertEqual(s, 503)
            self.assertNotIn(SECRET, json.dumps(b))
        finally:
            self.base = base
            svc.shutdown()
            os.environ["WK_CLIENT_SECRET_FILE"] = old

    # ---------------------------------------------------------------- /room

    def test_room_flow(self):
        alice = {"Authorization": "Bearer tok-alice"}
        bob = {"Authorization": "Bearer tok-bob"}
        room = "ABCDEFGH"
        self.assertEqual(self.call("POST", "/room", {"room": room}, alice)[1], {})
        self.assertEqual(self.call("POST", "/room", {"room": room, "claim": True}, alice)[1], {"host": True})
        # Bob asks while Alice sets the table: he waits, and cannot take the lease.
        self.assertEqual(self.call("POST", "/room", {"room": room, "claim": True}, bob)[1], {"wait": True, "host": "Alice"})
        # Bob cannot name the room while Alice holds the lease.
        self.assertEqual(self.call("POST", "/room", {"room": room, "code": "ZZZZZ"}, bob)[1], {"code": None})
        self.assertEqual(self.call("POST", "/room", {"room": room, "code": "QWERT"}, alice)[1], {"code": "QWERT"})
        self.assertEqual(self.call("POST", "/room", {"room": room}, bob)[1], {"code": "QWERT", "host": "Alice"})
        # A stale code (Lilienstern closed the room) is forgotten; then Bob may set a new table.
        self.assertEqual(self.call("POST", "/room", {"room": room, "stale": "QWERT", "claim": True}, bob)[1], {"host": True})

    def test_room_done(self):
        """A call's game is over (`done`): its table is free again, and that room never becomes it again."""
        r = server.Rooms(ttl=3600, lease=45, cap=10)
        a, b = {"id": "1", "name": "A"}, {"id": "2", "name": "B"}
        self.assertEqual(r.handle("ROOMROOM", a, {"claim": True}, now=0), {"host": True})
        self.assertEqual(r.handle("ROOMROOM", a, {"code": "OLDRM"}, now=1), {"code": "OLDRM"})
        # Bob's page sees the end: the table is free (no code, no wait), for anyone to set.
        self.assertEqual(r.handle("ROOMROOM", b, {"done": "OLDRM"}, now=2), {})
        self.assertEqual(r.handle("ROOMROOM", a, {}, now=3), {})
        # A page that still names the finished room (a late `code`, an old page) cannot make it the call's again.
        self.assertEqual(r.handle("ROOMROOM", a, {"code": "OLDRM"}, now=4), {"code": None})
        self.assertEqual(r.handle("ROOMROOM", a, {}, now=5), {})
        # Alice sets a new table; a late `done` of the old room (Carla's page, slower) leaves it alone.
        self.assertEqual(r.handle("ROOMROOM", a, {"claim": True}, now=6), {"host": True})
        self.assertEqual(r.handle("ROOMROOM", b, {"done": "OLDRM"}, now=7), {"wait": True, "host": "A"})
        self.assertEqual(r.handle("ROOMROOM", a, {"code": "NEWRM"}, now=8), {"code": "NEWRM"})
        self.assertEqual(r.handle("ROOMROOM", b, {"done": "OLDRM", "stale": "OLDRM"}, now=9), {"code": "NEWRM", "host": "A"})
        # `done` and `claim` at once (the end screen's "set a new table" when the release was lost).
        r.handle("ROOMROOM", a, {"done": "NEWRM"}, now=10)
        self.assertEqual(r.handle("ROOMROOM", b, {"code": "NEWRM"}, now=11), {"code": None})
        self.assertEqual(r.handle("ROOMROOM", b, {"claim": True}, now=12), {"host": True})
        self.assertEqual(r.handle("ROOMROOM", b, {"code": "THIRD"}, now=13), {"code": "THIRD"})
        self.assertEqual(r.handle("ROOMROOM", a, {"claim": True, "done": "THIRD"}, now=14), {"host": True})
        # Only the latest finished rooms are remembered; nonsense is ignored.
        for i in range(40):
            r.handle("ROOMROOM", a, {"done": f"R{i:04d}"}, now=20)
        self.assertEqual(len(r.rooms["ROOMROOM"]["done"]), server.Rooms.DONE_KEPT)
        self.assertEqual(r.handle("ROOMROOM", a, {"done": 12}, now=21), {})
        self.assertEqual(r.handle("ROOMROOM", a, {"done": "not a code!"}, now=22), {})
        self.assertEqual(len(r.rooms["ROOMROOM"]["done"]), server.Rooms.DONE_KEPT)

    def test_room_done_over_http(self):
        alice = {"Authorization": "Bearer tok-alice"}
        bob = {"Authorization": "Bearer tok-bob"}
        room = "HGFEDCBA"
        self.assertEqual(self.call("POST", "/room", {"room": room, "claim": True}, alice)[1], {"host": True})
        self.assertEqual(self.call("POST", "/room", {"room": room, "code": "ENDED"}, alice)[1], {"code": "ENDED"})
        # The game's page sends `stale` with `done`, so that a service without `done` frees the table too.
        self.assertEqual(self.call("POST", "/room", {"room": room, "stale": "ENDED", "done": "ENDED"}, bob)[1], {})
        self.assertEqual(self.call("POST", "/room", {"room": room, "code": "ENDED"}, alice)[1], {"code": None})

    def test_room_refusals(self):
        self.assertEqual(self.call("POST", "/room", {"room": "ABCDEFGH"})[0], 401)
        self.assertEqual(self.call("POST", "/room", {"room": "ABCDEFGH"}, {"Authorization": "Bearer nope"})[0], 401)
        self.assertEqual(self.call("POST", "/room", {"room": "abc"}, {"Authorization": "Bearer tok-alice"})[0], 400)
        self.assertEqual(self.call("POST", "/room", {"room": "ABCDEFG0"}, {"Authorization": "Bearer tok-alice"})[0], 400)

    def test_lease_runs_out(self):
        r = server.Rooms(ttl=3600, lease=45, cap=10)
        a, b = {"id": "1", "name": "A"}, {"id": "2", "name": "B"}
        self.assertEqual(r.handle("ROOMROOM", a, {"claim": True}, now=0), {"host": True})
        self.assertEqual(r.handle("ROOMROOM", b, {"claim": True}, now=10), {"wait": True, "host": "A"})
        self.assertEqual(r.handle("ROOMROOM", b, {"claim": True}, now=50), {"host": True})
        # An idle call's entry is forgotten after its time to live; the cap drops the oldest.
        r.handle("ROOMROOM", b, {"code": "ABCDE"}, now=51)
        self.assertEqual(r.handle("ROOMROOM", a, {}, now=51 + 3601), {})
        for i in range(12):
            r.handle(f"ROOM{i:04d}".replace("0", "A").replace("1", "B"), a, {}, now=5000)
        self.assertLessEqual(len(r.rooms), 10)

    # ---------------------------------------------------------------- /img

    def test_image_allowlist(self):
        ok = server.allowed_image
        self.assertTrue(ok("images.metmuseum.org", "/CRDImages/ad/web-large/DP157241.jpg"))
        self.assertTrue(ok("www.artic.edu", "/iiif/2/8f5eb3da/full/400,/0/default.jpg"))
        self.assertTrue(ok("upload.wikimedia.org", "/wikipedia/commons/d/d7/x.jpg"))
        self.assertFalse(ok("www.artic.edu", "/artworks/10022"))
        self.assertFalse(ok("evil.example", "/CRDImages/x.jpg"))
        self.assertFalse(ok("images.metmuseum.org", "/CRDImages/../secret"))
        self.assertFalse(ok("127.0.0.1", "/"))
        for path in ("/img/evil.example/x.jpg", "/img/127.0.0.1:8080/health", "/img/www.artic.edu/artworks/1"):
            self.assertEqual(self.call("GET", path)[0], 403, path)

    def test_image_fetch(self):
        class Res(io.BytesIO):
            def __init__(self, body, ctype):
                super().__init__(body)
                self.headers = Message()
                self.headers["Content-Type"] = ctype
                self.headers["Content-Length"] = str(len(body))
        calls = []

        def fake(req):
            calls.append(req.full_url)
            if "redirect" in req.full_url:
                h = Message()
                h["Location"] = "https://evil.example/x.jpg" if "away" in req.full_url else "https://upload.wikimedia.org/wikipedia/commons/a/ab/y.jpg"
                raise urllib.error.HTTPError(req.full_url, 302, "Found", h, None)
            if "svg" in req.full_url:
                return Res(b"<svg onload=alert(1)>", "image/svg+xml")
            if "huge" in req.full_url:
                return Res(b"x" * (9 * 1024 * 1024), "image/jpeg")
            return Res(b"\xff\xd8\xffJPEG", "image/jpeg")

        old = server.open_upstream
        server.open_upstream = fake
        try:
            s, body, h = self.call("GET", "/img/images.metmuseum.org/CRDImages/ad/web-large/DP1.jpg")
            self.assertEqual((s, body), (200, b"\xff\xd8\xffJPEG"))
            self.assertEqual(h["Content-Type"], "image/jpeg")
            self.assertIn("max-age", h["Cache-Control"])
            n = len(calls)
            self.assertEqual(self.call("GET", "/img/images.metmuseum.org/CRDImages/ad/web-large/DP1.jpg")[0], 200)
            self.assertEqual(len(calls), n, "the second time comes from the cache")
            self.assertEqual(self.call("GET", "/img/upload.wikimedia.org/wikipedia/commons/a/ab/x.svg")[0], 415)
            self.assertEqual(self.call("GET", "/img/upload.wikimedia.org/wikipedia/commons/a/ab/huge.jpg")[0], 413)
            self.assertEqual(self.call("GET", "/img/thumb.wikimedia.org/wikipedia/commons/thumb/redirect.jpg")[0], 200)
            self.assertEqual(self.call("GET", "/img/thumb.wikimedia.org/wikipedia/commons/thumb/redirect-away.jpg")[0], 403)
            self.assertEqual(self.call("POST", "/img/images.metmuseum.org/CRDImages/x.jpg", {})[0], 404)
            self.assertEqual(self.call("PUT", "/img/images.metmuseum.org/CRDImages/x.jpg", {})[0], 405)
        finally:
            server.open_upstream = old

    def test_health(self):
        self.assertEqual(self.call("GET", "/health")[:2], (200, b"ok"))


class MultiAppTest(unittest.TestCase):
    """Several games' applications in one service (WK_APPS): each its secret, origin and rooms."""

    @classmethod
    def setUpClass(cls):
        cls.discord = start(ThreadingHTTPServer(("127.0.0.1", 0), FakeDiscord))
        cls.files = {}
        for app, secret in SECRETS.items():
            fd, path = tempfile.mkstemp()
            os.write(fd, (secret + "\n").encode())
            os.close(fd)
            cls.files[app] = path
        cls.saved = {k: os.environ.get(k) for k in ("WK_APPS", "WK_ORIGINS", "WK_ADDR", "WK_DISCORD_API", "WK_CLIENT_SECRET_FILE")}
        os.environ.pop("WK_ORIGINS", None)
        os.environ.update({
            "WK_ADDR": "127.0.0.1:0",
            "WK_DISCORD_API": f"http://127.0.0.1:{cls.discord.server_address[1]}",
            "WK_APPS": f"{server.APP_ID}:{cls.files[server.APP_ID]}:img, {OPENDORF}:{cls.files[OPENDORF]},{COLUMNS}:{cls.files[COLUMNS]}",
        })
        cls.cfg = server.Config()
        cls.svc = start(server.serve(cls.cfg))
        cls.base = f"http://127.0.0.1:{cls.svc.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.svc.shutdown()
        cls.discord.shutdown()
        for path in cls.files.values():
            os.unlink(path)
        for k, v in cls.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    call = ServiceTest.call

    @staticmethod
    def origin(app):
        return {"Origin": f"https://{app}.discordsays.com"}

    def test_config(self):
        self.assertEqual([a.id for a in self.cfg.apps], [server.APP_ID, OPENDORF, COLUMNS])
        self.assertEqual(self.cfg.apps[1].origins, {f"https://{OPENDORF}.discordsays.com"})
        self.assertEqual([a.img for a in self.cfg.apps], [True, False, False])
        self.assertTrue(self.cfg.img)
        for bad in ("", "123", "123:", "12 3:/x", "1:/a,1:/b", "1:/a:png"):
            with self.assertRaises(ValueError, msg=bad):
                server.parse_apps(bad)

    def test_token_by_origin(self):
        for app in (server.APP_ID, OPENDORF, COLUMNS):
            s, b, _ = self.call("POST", "/token", {"code": "goodcode1234"}, self.origin(app))
            self.assertEqual(s, 200, app)
            self.assertEqual(b["access_token"], "tok-alice")
            self.assertEqual(FakeDiscord.seen[-1]["client_id"], app)
            self.assertEqual(FakeDiscord.seen[-1]["client_secret"], SECRETS[app])

    def test_token_by_field(self):
        s, _, _ = self.call("POST", "/token", {"code": "goodcode1234", "app": OPENDORF})
        self.assertEqual(s, 200)
        self.assertEqual(FakeDiscord.seen[-1]["client_id"], OPENDORF)
        # No Origin and no field: the first application (Wunderkammer), as before.
        self.assertEqual(self.call("POST", "/token", {"code": "goodcode1234"})[0], 200)
        self.assertEqual(FakeDiscord.seen[-1]["client_id"], server.APP_ID)
        # The field and the Origin must agree; an unknown application is refused.
        self.assertEqual(self.call("POST", "/token", {"code": "goodcode1234", "app": COLUMNS}, self.origin(OPENDORF))[0], 400)
        self.assertEqual(self.call("POST", "/token", {"code": "goodcode1234", "app": OPENDORF}, self.origin(OPENDORF))[0], 200)
        self.assertEqual(self.call("POST", "/token", {"code": "goodcode1234", "app": "999"})[0], 400)
        self.assertEqual(self.call("POST", "/token", {"code": "goodcode1234", "app": 5})[0], 400)
        self.assertEqual(self.call("POST", "/token", {"code": "goodcode1234"}, self.origin("999"))[0], 403)

    def test_rooms_apart(self):
        alice = {"Authorization": "Bearer tok-alice"}
        bob = {"Authorization": "Bearer tok-bob"}
        room = "MULTAPP2"
        wk = {**alice, **self.origin(server.APP_ID)}
        od = {**bob, **self.origin(OPENDORF)}
        self.assertEqual(self.call("POST", "/room", {"room": room, "claim": True}, wk)[1], {"host": True})
        # The same room id in another game is another room: Bob may set his table there.
        self.assertEqual(self.call("POST", "/room", {"room": room, "claim": True}, od)[1], {"host": True})
        self.assertEqual(self.call("POST", "/room", {"room": room, "code": "WKWKW"}, wk)[1], {"code": "WKWKW"})
        self.assertEqual(self.call("POST", "/room", {"room": room, "code": "ODODO"}, od)[1], {"code": "ODODO"})
        self.assertEqual(self.call("POST", "/room", {"room": room}, {**bob, **self.origin(server.APP_ID)})[1], {"code": "WKWKW", "host": "Alice"})
        self.assertEqual(self.call("POST", "/room", {"room": room, "app": OPENDORF}, alice)[1], {"code": "ODODO", "host": "bob"})
        self.assertEqual(self.call("POST", "/room", {"room": room}, {**alice, **self.origin(COLUMNS)})[1], {})

    def test_images_only_for_their_game(self):
        path = "/img/evil.example/x.jpg"
        self.assertEqual(self.call("GET", path)[0], 403)
        s, b, _ = self.call("GET", "/img/images.metmuseum.org/CRDImages/x.jpg", headers=self.origin(OPENDORF))
        self.assertEqual((s, b["error"]), (403, "this game has no images here"))
        s, b, _ = self.call("GET", "/img/images.metmuseum.org/CRDImages/x.jpg", headers={"Referer": f"https://{COLUMNS}.discordsays.com/?frame_id=1"})
        self.assertEqual(s, 403)

    def test_one_game_without_images(self):
        os.environ["WK_APPS"] = f"{OPENDORF}:{self.files[OPENDORF]}"
        try:
            cfg = server.Config()
        finally:
            os.environ["WK_APPS"] = f"{server.APP_ID}:{self.files[server.APP_ID]}:img,{OPENDORF}:{self.files[OPENDORF]},{COLUMNS}:{self.files[COLUMNS]}"
        self.assertFalse(cfg.img, "no game with images: /img is off")
        self.assertEqual(cfg.client_id, OPENDORF)


if __name__ == "__main__":
    unittest.main()

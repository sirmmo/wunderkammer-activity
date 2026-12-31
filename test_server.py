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
        if self.path != "/oauth2/token" or form.get("client_secret") != SECRET or form.get("grant_type") != "authorization_code":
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


if __name__ == "__main__":
    unittest.main()

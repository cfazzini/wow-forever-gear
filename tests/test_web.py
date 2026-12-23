"""The web server: long requests are answered "still running" (202) and collected later,
so the shared site's proxy (Cloudflare, 100 s) never gives up on them."""
from __future__ import annotations

import json
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock

from gearfinder import web


class PendingTest(unittest.TestCase):
    def setUp(self):
        def fake_route(app, method, url, body=None):
            if "slow" in url:
                time.sleep(0.6)
                return 200, {"done": url}
            if "boom" in url:
                raise ValueError("nope")
            return 200, {"fast": True}
        self.patches = [mock.patch.object(web, "route", fake_route),
                        mock.patch.object(web, "LONG_WAIT", 0.2)]
        for p in self.patches:
            p.start()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(SimpleNamespace(users=None)))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        for p in self.patches:
            p.stop()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_fast_answers_at_once(self):
        self.assertEqual(self.get("/api/fast"), (200, {"fast": True}))

    def test_slow_is_pending_then_collected(self):
        code, body = self.get("/api/slow")
        self.assertEqual(code, 202)
        jid = body["pending"]
        for _ in range(20):
            code, body = self.get(f"/api/pending?id={jid}")
            if code != 202:
                break
        self.assertEqual((code, body), (200, {"done": "/api/slow"}))
        # collected once: the answer is gone afterwards
        self.assertEqual(self.get(f"/api/pending?id={jid}")[0], 404)
        self.assertEqual(self.get("/api/pending?id=made-up")[0], 404)


if __name__ == "__main__":
    unittest.main()

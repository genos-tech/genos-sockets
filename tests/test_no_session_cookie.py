"""The sockets host issues no Flask session cookie (MIP-856).

`GET /` used to answer `Set-Cookie: chat_app_cookie=...; HttpOnly; Path=/`
with no Secure and no SameSite. The name came from `Config.SESSION_COOKIE_NAME`
and the cookie from a `before_request` hook that set `session.permanent`,
which made Flask write the session on every response. Nothing here reads
`flask.session`; identity is the bearer token forwarded to Django.

app.py patches gevent at import and is not importable under pytest, so the
real app is exercised in a fresh interpreter, as test_boot_refusals.py does.
The child prints one JSON document of what it saw.
"""

import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config.config import Config  # noqa: E402

_ROOT = os.path.join(os.path.dirname(__file__), "..")

_CHILD = r"""
import json
from unittest.mock import patch

import app as sockets
from tests._v3_harness import connect_dispatch, v3_connect

flask_app = sockets.app
out = {"set_cookie": {}, "status": {}}

client = flask_app.test_client()
for path in ("/", "/health", "/nope", "/socket.io/?EIO=4&transport=polling"):
    r = client.get(path)
    out["status"][path] = r.status_code
    out["set_cookie"][path] = r.headers.getlist("Set-Cookie")

# A client still holding the old cookie must not be handed a new one either.
client.set_cookie("chat_app_cookie", "stale", domain="localhost")
out["set_cookie"]["/ (stale cookie sent)"] = client.get("/").headers.getlist("Set-Cookie")

# The real app's /v3 connect path still works without a session.
with patch(
    "socketio_events_v3.connect_handlers.django_call",
    side_effect=connect_dispatch(channels=[{"kind": 1, "id": 7}]),
):
    sio_client = v3_connect(sockets.socketio, flask_app)
    out["v3_connected"] = sio_client.is_connected("/v3")
    sio_client.disconnect(namespace="/v3")

print("RESULT:" + json.dumps(out))
"""


def _run_app():
    env = {k: v for k, v in os.environ.items() if k not in ("CORS_ORIGINS", "FLASK_DEBUG")}
    env.update(CORS_ORIGINS="http://localhost:3000", LOG_LEVEL="WARNING")
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    line = next(ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT:"))
    return json.loads(line[len("RESULT:") :])


class TestNoSessionCookie(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seen = _run_app()

    def test_config_names_no_session_cookie(self):
        self.assertFalse(hasattr(Config, "SESSION_COOKIE_NAME"))
        self.assertFalse(hasattr(Config, "PERMANENT_SESSION_LIFETIME"))

    def test_no_response_sets_a_cookie(self):
        self.assertEqual(self.seen["status"]["/"], 200)
        self.assertEqual(self.seen["status"]["/health"], 200)
        self.assertEqual(self.seen["status"]["/nope"], 404)
        self.assertEqual(self.seen["status"]["/socket.io/?EIO=4&transport=polling"], 200)
        for path, cookies in self.seen["set_cookie"].items():
            with self.subTest(path=path):
                self.assertEqual(cookies, [])

    def test_v3_connect_still_works(self):
        self.assertTrue(self.seen["v3_connected"])


if __name__ == "__main__":
    unittest.main()

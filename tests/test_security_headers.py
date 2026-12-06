"""Every HTTP answer carries `X-Content-Type-Options: nosniff` (MIP-2691)."""

import os
import subprocess
import sys

from flask import Flask
from flask_socketio import SocketIO

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from utils.security_headers import add_nosniff


def _app():
    app = Flask(__name__)
    sio = SocketIO(app, async_mode="threading")

    @app.route("/ok")
    def ok():
        return "ok"

    @app.route("/own")
    def own():
        return "x", 200, {"X-Content-Type-Options": "nosniff"}

    add_nosniff(app)
    return app


def test_flask_answers_and_404s_carry_it():
    client = _app().test_client()
    for path, status in (("/ok", 200), ("/missing", 404)):
        res = client.get(path)
        assert res.status_code == status
        assert res.headers["X-Content-Type-Options"] == "nosniff"


def test_socketio_transport_answers_carry_it():
    # engineio answers this itself (a handshake here), never reaching a Flask route.
    res = _app().test_client().get("/socket.io/?EIO=4&transport=polling")
    assert res.headers["X-Content-Type-Options"] == "nosniff"


def test_header_is_not_duplicated():
    res = _app().test_client().get("/own")
    assert res.headers.get_all("X-Content-Type-Options") == ["nosniff"]


def test_the_real_app_is_wrapped():
    # A fresh interpreter, as CI's `python -c "import app"` smoke does (the module wires env at import).
    code = (
        "import app; r = app.app.test_client().get('/definitely-missing'); "
        "print(r.headers.get('X-Content-Type-Options'))"
    )
    env = {**os.environ, "CORS_ORIGINS": "http://localhost:3000", "LOG_LEVEL": "WARNING"}
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=os.path.join(os.path.dirname(__file__), ".."),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.stdout.strip().splitlines()[-1] == "nosniff", out.stderr[-500:]

"""`POST /internal/broadcast/app-card` (MIP-3655): the notification genos-api hands to a member's
desktop app goes to that member's `/v3` room only, and nothing malformed is sent on."""

import json
import os
import sys
import time

import pytest
from flask import Flask, request
from flask_socketio import SocketIO, join_room

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from internal_routes import (
    APP_CARD_PATH,
    MAX_APP_CARD_BODY_BYTES,
    build_app_card,
    register_internal_routes,
)
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

SECRET = "sockets-internal-test-secret"
CARD = {
    "id": "c-1",
    "apps": ["app-1"],
    "tag": "reactions:a1",
    "title": "Bo reacted",
    "body": "",
    "url": "/workspace/x",
    "icon": None,
    "messageId": None,
}
PUSH = {"userId": "u-1", "card": CARD}


@pytest.fixture
def stack():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test"
    sio = SocketIO(app, cors_allowed_origins="*")

    @sio.on("connect", namespace="/v3")
    def _connect():
        join_room(f"user:{request.args.get('user')}")

    register_internal_routes(app, sio, secret=SECRET)

    def client(user):
        c = sio.test_client(app, namespace="/v3", query_string=f"user={user}")
        c.get_received("/v3")
        return c

    return app.test_client(), client("u-1"), client("u-2")


def _post(http, payload, *, secret=SECRET, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    ts = str(int(time.time()))
    headers = {TIMESTAMP_HEADER: ts, SIGNATURE_HEADER: sign(secret, ts, body)}
    return http.post(
        APP_CARD_PATH, data=body, headers={**headers, "Content-Type": "application/json"}
    )


def test_the_card_reaches_that_member_only(stack):
    http, mine, other = stack
    assert _post(http, PUSH).status_code == 200
    (event,) = mine.get_received("/v3")
    assert (event["name"], event["args"][0]) == ("app.card", CARD)
    assert other.get_received("/v3") == []


def test_a_bad_signature_or_a_large_body_sends_nothing(stack):
    http, mine, _ = stack
    assert _post(http, PUSH, secret="another").status_code == 401
    assert _post(http, None, raw=b"x" * (MAX_APP_CARD_BODY_BYTES + 1)).status_code == 413
    assert _post(http, {"userId": "u-1"}).status_code == 400
    assert mine.get_received("/v3") == []


@pytest.mark.parametrize(
    "change",
    [
        {"tag": ""},
        {"title": ""},
        {"body": None},
        {"url": "https://example.com/"},
        {"url": "//example.com/"},
        {"icon": 1},
        {"apps": []},
        {"id": ""},
        {"messageId": 1},
        {"apps": "app-1"},
        {"apps": [1]},
    ],
)
def test_a_malformed_card_is_refused(change):
    assert build_app_card({"userId": "u-1", "card": {**CARD, **change}}) is None


def test_only_the_known_fields_are_sent():
    assert build_app_card({"userId": "u-1", "card": {**CARD, "extra": 1}}) == ("u-1", CARD)

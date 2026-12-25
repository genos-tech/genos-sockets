"""`/internal/broadcast/activity-read` (MIP-3926): a person marked an activity done, or not done."""

import json
import os
import sys
import time

import pytest
from flask import Flask, request
from flask_socketio import SocketIO, join_room

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from internal_routes import (
    ACTIVITY_READ_PATH,
    MAX_ACTIVITY_READ_BODY_BYTES,
    MAX_ACTIVITY_READ_IDS,
    register_internal_routes,
)
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

SECRET = "sockets-internal-test-secret"
PUSH = {"userId": "u-1", "activityIds": ["a-1"], "isRead": False}


def _stack(secret):
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test"
    sio = SocketIO(app, cors_allowed_origins="*")

    @sio.on("connect", namespace="/v3")
    def _connect():
        join_room(f"user:{request.args.get('user')}")

    register_internal_routes(app, sio, secret=secret)

    def client(user):
        c = sio.test_client(app, namespace="/v3", query_string=f"user={user}")
        c.get_received("/v3")
        return c

    return app.test_client(), client("u-1"), client("u-1"), client("u-2")


@pytest.fixture
def stack():
    return _stack(SECRET)


def _post(http, payload, *, secret=SECRET):
    body = json.dumps(payload).encode()
    ts = str(int(time.time()))
    return http.post(
        ACTIVITY_READ_PATH,
        data=body,
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(secret, ts, body),
            "Content-Type": "application/json",
        },
    )


def _heard(client):
    return [m for m in client.get_received("/v3") if m["name"] == "activity.read_changed"]


@pytest.mark.parametrize("is_read", [True, False])
def test_every_device_of_that_person_hears_it_and_nobody_else(stack, is_read):
    http, one, two, other = stack
    resp = _post(http, {**PUSH, "isRead": is_read, "title": "not relayed"})
    assert (resp.status_code, resp.get_json()) == (200, {"ok": True})
    for device in (one, two):
        assert [m["args"][0] for m in _heard(device)] == [
            {"activityIds": ["a-1"], "isRead": is_read}
        ]
    assert _heard(other) == []


def test_a_wrongly_signed_or_malformed_body_sends_nothing(stack):
    http, *clients = stack
    assert _post(http, PUSH, secret="another-secret").status_code == 401
    assert http.post(ACTIVITY_READ_PATH, json=PUSH).status_code == 401
    bad = [
        {},
        [PUSH],
        {**PUSH, "userId": 5},
        {**PUSH, "activityIds": []},
        {**PUSH, "activityIds": "a-1"},
        {**PUSH, "activityIds": [1]},
        {**PUSH, "activityIds": ["a-1"] * (MAX_ACTIVITY_READ_IDS + 1)},
        {**PUSH, "isRead": "false"},
        {"userId": "u-1", "activityIds": ["a-1"]},
    ]
    for body in bad:
        assert _post(http, body).status_code == 400, body
    big = {**PUSH, "pad": "x" * MAX_ACTIVITY_READ_BODY_BYTES}
    assert _post(http, big).status_code == 413
    assert all(_heard(c) == [] for c in clients)


def test_with_no_secret_configured_everything_is_refused():
    http, *_ = _stack("")
    assert _post(http, PUSH, secret="").status_code == 503

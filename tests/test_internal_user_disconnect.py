"""genos-api -> sockets: `/internal/user/disconnect` (MIP-2241).

The token is checked only when a socket connects, so a session stolen before a password
reset, an account deletion or an operator cutoff kept receiving pushes. genos-api posts the
person's id after the change commits and this route closes every socket of that person.

These pin: only a request signed by the right secret, in time, is accepted; every socket of
the person on both namespaces is closed; nobody else's sockets are touched.
"""

import json
import os
import sys
import time

import pytest
from flask import Flask, request
from flask_socketio import SocketIO, join_room

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from internal_routes import (
    USER_DISCONNECT_PATH,
    build_user_disconnect,
    register_internal_routes,
)
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

SECRET = "sockets-internal-test-secret"
ALICE = "11111111-1111-1111-1111-111111111111"
BOB = "22222222-2222-2222-2222-222222222222"


def test_a_good_body_gives_the_user_id():
    assert build_user_disconnect({"userId": ALICE}) == ALICE


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "x",
        {},
        {"userId": ""},
        {"userId": "a b"},
        {"userId": "x" * 65},
        {"userId": 5},
        {"userId": ALICE, "extra": 1},
    ],
)
def test_a_malformed_body_builds_nothing(payload):
    assert build_user_disconnect(payload) is None


@pytest.fixture
def stack():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test"
    sio = SocketIO(app, cors_allowed_origins="*")

    @sio.on("connect")
    def _connect():
        join_room(request.args.get("user"))

    @sio.on("connect", namespace="/v3")
    def _connect_v3():
        join_room(f"user:{request.args.get('user')}")

    register_internal_routes(app, sio, secret=SECRET)
    clients = {}
    for who in (ALICE, BOB):
        v2 = sio.test_client(app, query_string=f"user={who}")
        v3 = sio.test_client(app, namespace="/v3", query_string=f"user={who}")
        clients[who] = (v2, v3)
    # A second tab of Alice's.
    extra = sio.test_client(app, query_string=f"user={ALICE}")
    clients["alice-tab2"] = (extra,)
    return app.test_client(), sio, clients


def _post(client, payload, *, secret=SECRET, ts=None, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    ts = str(int(time.time())) if ts is None else ts
    return client.post(
        USER_DISCONNECT_PATH,
        data=body,
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(secret, ts, body),
            "Content-Type": "application/json",
        },
    )


def test_every_socket_of_the_person_is_closed_and_nobody_elses(stack):
    http, _sio, clients = stack
    v2, v3 = clients[ALICE]
    assert v2.is_connected() and v3.is_connected("/v3")
    resp = _post(http, {"userId": ALICE})
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True, "sockets": 3}
    assert not v2.is_connected()
    assert not v3.is_connected("/v3")
    assert not clients["alice-tab2"][0].is_connected()
    bob2, bob3 = clients[BOB]
    assert bob2.is_connected() and bob3.is_connected("/v3")


def test_a_person_who_is_not_connected_is_a_200_with_zero(stack):
    http, _sio, _clients = stack
    resp = _post(http, {"userId": "33333333-3333-3333-3333-333333333333"})
    assert resp.status_code == 200
    assert resp.get_json()["sockets"] == 0


def test_a_wrong_secret_is_refused_and_closes_nothing(stack):
    http, _sio, clients = stack
    assert _post(http, {"userId": ALICE}, secret="other").status_code == 401
    assert clients[ALICE][0].is_connected()


def test_a_stale_timestamp_is_refused(stack):
    http, _sio, clients = stack
    old = str(int(time.time()) - 3600)
    assert _post(http, {"userId": ALICE}, ts=old).status_code == 401
    assert clients[ALICE][0].is_connected()


def test_a_bad_body_is_a_400_and_an_oversized_one_a_413(stack):
    http, _sio, clients = stack
    assert _post(http, {"userId": ""}).status_code == 400
    assert _post(http, None, raw=b"x" * 2048).status_code == 413
    assert clients[ALICE][0].is_connected()

"""genos-api -> sockets: `/internal/broadcast/channel` (MIP-1719).

A chat can APPEAR for a person without their open app being told: a group its owner restored
(MIP-1715), a group made over REST. The app's own `channel.created` is emitted by the
`channel.create` handler on a create made in the app, not by genos-api, and a delete reaches every
member at once (`/internal/membership/removed`) while the undo did not. After such a write commits
genos-api posts one signed request per member and this route sends `channel.appeared` to that
person's `/v3` user room, so the app re-reads its chat list.

These pin: only a request signed by the right secret, in time, is accepted; the body is facts
only and a malformed one is refused; the event reaches every tab of THAT person and nobody else,
and carries no content; a person who is not connected is a quiet success; and a refusal sends
nothing.
"""

import json
import os
import sys
import time

import pytest
from flask import Flask, request
from flask_socketio import SocketIO, join_room

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import internal_routes
from internal_routes import (
    CHANNEL_APPEARED_PATH,
    MAX_CHANNEL_APPEARED_BODY_BYTES,
    build_channel_appeared,
    register_internal_routes,
)
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

SECRET = "sockets-internal-test-secret"
ALICE = "11111111-1111-1111-1111-111111111111"
BOB = "22222222-2222-2222-2222-222222222222"
TEAM = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
CHAN = "cccccccc-cccc-cccc-cccc-cccccccccccc"

PUSH = {"userId": ALICE, "teamId": TEAM, "channelId": CHAN, "kind": 2}


# --- the body ----------------------------------------------------------------


def test_a_good_body_builds():
    assert build_channel_appeared(PUSH) == PUSH


def test_extras_are_dropped_so_nothing_else_can_ride_along():
    got = build_channel_appeared({**PUSH, "title": "secret plans", "members": [BOB]})
    assert got == PUSH


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "x",
        {},
        {**PUSH, "userId": ""},
        {**PUSH, "userId": "a b"},
        {**PUSH, "userId": "x" * 65},
        {**PUSH, "userId": 5},
        {**PUSH, "teamId": None},
        {**PUSH, "teamId": "../x"},
        {**PUSH, "channelId": None},
        {**PUSH, "channelId": "a/b"},
        {**PUSH, "kind": 0},
        {**PUSH, "kind": 5},
        {**PUSH, "kind": True},
        {**PUSH, "kind": "2"},
        {**PUSH, "kind": None},
    ],
)
def test_a_malformed_body_builds_nothing(payload):
    assert build_channel_appeared(payload) is None


# --- the route, with real rooms ----------------------------------------------


@pytest.fixture
def stack():
    """`/v3` clients: two tabs of Alice, one of Bob, each in their own user room only (and a
    chat room Alice and Bob share, to prove the notice does not go there)."""
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test"
    sio = SocketIO(app, cors_allowed_origins="*")

    @sio.on("connect", namespace="/v3")
    def _connect():
        join_room(f"user:{request.args.get('user')}")
        join_room(f"team:{TEAM}")

    register_internal_routes(app, sio, secret=SECRET)

    def client(user):
        c = sio.test_client(app, namespace="/v3", query_string=f"user={user}")
        c.get_received("/v3")
        return c

    return app.test_client(), {"alice1": client(ALICE), "alice2": client(ALICE), "bob": client(BOB)}


@pytest.fixture
def refusals(monkeypatch):
    """The warnings the module logs, so a refusal's log line can be checked."""
    seen = []
    monkeypatch.setattr(
        internal_routes.logger, "warning", lambda msg, *a, **k: seen.append(msg % a if a else msg)
    )
    return seen


def _post(http, payload, *, secret=SECRET, ts=None, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    ts = str(int(time.time())) if ts is None else ts
    return http.post(
        CHANNEL_APPEARED_PATH,
        data=body,
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(secret, ts, body),
            "Content-Type": "application/json",
        },
    )


def _heard(client):
    return [m for m in client.get_received("/v3") if m["name"] == "channel.appeared"]


def _nothing_heard(clients):
    return not any(_heard(c) for c in clients.values())


def test_every_tab_of_that_person_hears_it_and_nobody_else_does(stack):
    http, clients = stack
    resp = _post(http, PUSH)
    assert resp.status_code == 200
    assert len(_heard(clients["alice1"])) == 1
    assert len(_heard(clients["alice2"])) == 1
    assert _heard(clients["bob"]) == []


def test_the_team_room_does_not_hear_it(stack):
    """Everyone is in the team room: the notice goes to the user room, never there."""
    http, clients = stack
    _post(http, {**PUSH, "userId": BOB})
    assert _heard(clients["alice1"]) == []
    assert len(_heard(clients["bob"])) == 1


def test_the_event_carries_only_the_team_the_chat_and_its_kind(stack):
    http, clients = stack
    _post(http, {**PUSH, "title": "secret plans", "members": [BOB]})
    notice = _heard(clients["alice1"])[0]["args"][0]
    assert notice == {"teamId": TEAM, "channelId": CHAN, "kind": 2}


def test_it_reports_how_many_sockets_it_reached(stack):
    http, _ = stack
    assert _post(http, PUSH).get_json() == {"ok": True, "sockets": 2}  # Alice has two tabs
    assert _post(http, {**PUSH, "userId": BOB}).get_json() == {"ok": True, "sockets": 1}


def test_a_person_who_is_not_connected_is_a_quiet_success(stack):
    http, clients = stack
    resp = _post(http, {**PUSH, "userId": "33333333-3333-3333-3333-333333333333"})
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True, "sockets": 0}
    assert _nothing_heard(clients)


# --- who may ask -------------------------------------------------------------


def test_a_wrongly_signed_stale_or_unsigned_request_is_refused_and_sends_nothing(stack, refusals):
    http, clients = stack
    assert _post(http, PUSH, secret="another-secret").status_code == 401
    assert _post(http, PUSH, ts=str(int(time.time()) - 600)).status_code == 401
    assert http.post(CHANNEL_APPEARED_PATH, json=PUSH).status_code == 401
    assert _nothing_heard(clients)
    assert len(refusals) == 3
    assert all("internal channel push refused" in line for line in refusals)


def test_a_body_changed_after_signing_is_refused(stack):
    http, clients = stack
    ts = str(int(time.time()))
    signed = json.dumps(PUSH).encode()
    tampered = json.dumps({**PUSH, "userId": BOB}).encode()
    resp = http.post(
        CHANNEL_APPEARED_PATH,
        data=tampered,
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(SECRET, ts, signed),
            "Content-Type": "application/json",
        },
    )
    assert resp.status_code == 401
    assert _nothing_heard(clients)


def test_a_malformed_body_is_a_400_and_sends_nothing(stack):
    http, clients = stack
    assert _post(http, {**PUSH, "kind": 9}).status_code == 400
    assert _post(http, {**PUSH, "userId": "../x"}).status_code == 400
    assert _post(http, None, raw=b"not json").status_code == 400
    assert _nothing_heard(clients)


def test_a_huge_body_is_refused_and_sends_nothing(stack):
    http, clients = stack
    assert _post(http, None, raw=b"x" * (MAX_CHANNEL_APPEARED_BODY_BYTES + 1)).status_code == 413
    assert _nothing_heard(clients)


def test_a_body_at_the_limit_is_still_read(stack):
    """The limit is on the body's size, not an approximation of it: a valid body padded to
    exactly the limit is a 200, one byte more is a 413."""
    http, _ = stack
    base = json.dumps(PUSH)
    pad = " " * (MAX_CHANNEL_APPEARED_BODY_BYTES - len(base))
    assert _post(http, None, raw=(base + pad).encode()).status_code == 200
    assert _post(http, None, raw=(base + pad + " ").encode()).status_code == 413


def test_with_no_secret_configured_everything_is_refused():
    app = Flask(__name__)
    sio = SocketIO(app)
    register_internal_routes(app, sio, secret="")
    assert _post(app.test_client(), PUSH, secret="").status_code == 503

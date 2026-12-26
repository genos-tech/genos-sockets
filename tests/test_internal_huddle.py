"""genos-api -> sockets: `/internal/broadcast/huddle` (MIP-3529).

A huddle (a call inside a chat) started, someone came or went, or it ended. genos-api knows, the
chat's other members do not: it posts one signed request and this route sends `huddle.started`,
`huddle.updated` or `huddle.ended` to the CHAT's `/v3` room, so the chat list shows "live" without
a reload.

These pin: only a request signed by the right secret, in time, is accepted; the body is ids only
and a malformed one is refused; the event reaches the members of that chat and nobody else; and a
refusal sends nothing.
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
    HUDDLE_DISMISSED_PATH,
    HUDDLE_PATH,
    HUDDLE_RING_PATH,
    MAX_HUDDLE_BODY_BYTES,
    MAX_HUDDLE_PARTICIPANTS,
    build_huddle_push,
    register_internal_routes,
)
from socketio_events_v3._helpers import room_for_channel, room_for_team, room_for_user
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

SECRET = "sockets-internal-test-secret"
ALICE = "11111111-1111-1111-1111-111111111111"
BOB = "22222222-2222-2222-2222-222222222222"
CAROL = "33333333-3333-3333-3333-333333333333"
TEAM = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
CHAT = "cccccccc-cccc-cccc-cccc-cccccccccccc"
OTHER_CHAT = "dddddddd-dddd-dddd-dddd-dddddddddddd"
HUDDLE = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
IN_CALL = {"id": "99999999-9999-9999-9999-999999999999", "userId": ALICE}

PUSH = {
    "event": "huddle.started",
    "huddleId": HUDDLE,
    "channelId": CHAT,
    "channelKind": 2,
    "participants": [IN_CALL],
}
DATA = {"huddleId": HUDDLE, "channelId": CHAT, "channelKind": 2, "participants": [IN_CALL]}
ENDED = {**PUSH, "event": "huddle.ended", "participants": []}
EVENTS = ("huddle.started", "huddle.updated", "huddle.ended")


def _people(count):
    return [{"id": f"p-{i}", "userId": f"u-{i}"} for i in range(count)]


# --- the body ----------------------------------------------------------------


@pytest.mark.parametrize("event", ["huddle.started", "huddle.updated"])
def test_a_good_body_builds_the_event_the_chats_room_and_the_data(event):
    assert build_huddle_push({**PUSH, "event": event}) == (event, room_for_channel(2, CHAT), DATA)


def test_an_ended_huddle_has_nobody_in_it():
    assert build_huddle_push(ENDED) == (
        "huddle.ended",
        room_for_channel(2, CHAT),
        {**DATA, "participants": []},
    )
    assert build_huddle_push({**ENDED, "participants": [IN_CALL]}) is None


def test_a_live_huddle_may_have_nobody_in_it_for_a_moment():
    """The last person reloads the page: the huddle is still open, with no one in it."""
    assert build_huddle_push({**PUSH, "event": "huddle.updated", "participants": []}) is not None


def test_extras_are_dropped_so_no_name_can_ride_along():
    got = build_huddle_push(
        {
            **PUSH,
            "title": "secret plans",
            "participants": [{**IN_CALL, "name": "Alice Chen", "email": "a@example.com"}],
        }
    )
    assert got[2] == DATA


def test_a_full_huddle_fits_and_more_people_than_the_limit_do_not():
    full = {**PUSH, "participants": _people(MAX_HUDDLE_PARTICIPANTS)}
    assert len(build_huddle_push(full)[2]["participants"]) == MAX_HUDDLE_PARTICIPANTS
    assert build_huddle_push({**PUSH, "participants": _people(MAX_HUDDLE_PARTICIPANTS + 1)}) is None


def test_the_largest_real_body_is_under_the_size_limit():
    uid = "f" * 36
    people = [{"id": uid, "userId": uid} for _ in range(MAX_HUDDLE_PARTICIPANTS)]
    assert len(json.dumps({**PUSH, "participants": people})) < MAX_HUDDLE_BODY_BYTES


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "x",
        {},
        {**PUSH, "event": "message.created"},
        {**PUSH, "event": "started"},
        {**PUSH, "event": None},
        {**PUSH, "event": ["huddle.started"]},
        {**PUSH, "huddleId": ""},
        {**PUSH, "huddleId": 5},
        {**PUSH, "huddleId": "x" * 65},
        {**PUSH, "channelId": None},
        {**PUSH, "channelId": "a:b"},
        {**PUSH, "channelKind": 0},
        {**PUSH, "channelKind": 5},
        {**PUSH, "channelKind": True},
        {**PUSH, "channelKind": "2"},
        {k: v for k, v in PUSH.items() if k != "participants"},
        {**PUSH, "participants": None},
        {**PUSH, "participants": {}},
        {**PUSH, "participants": [ALICE]},
        {**PUSH, "participants": [{"userId": ALICE}]},
        {**PUSH, "participants": [{"id": "p-1"}]},
        {**PUSH, "participants": [{"id": "p-1", "userId": "Alice Chen"}]},
        {**PUSH, "participants": [{"id": "a@example.com", "userId": ALICE}]},
    ],
)
def test_a_malformed_body_builds_nothing(payload):
    assert build_huddle_push(payload) is None


# --- the route, with real rooms ----------------------------------------------


@pytest.fixture
def stack():
    """`/v3` clients. Alice (two tabs) and Bob are in the chat, Carol is in the same team and in
    another chat. Everyone has their own user room and the team's room."""
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test"
    sio = SocketIO(app, cors_allowed_origins="*")

    @sio.on("connect", namespace="/v3")
    def _connect():
        join_room(room_for_user(request.args.get("user")))
        join_room(room_for_team(TEAM))
        join_room(room_for_channel(2, request.args.get("chat")))

    register_internal_routes(app, sio, secret=SECRET)

    def client(user, chat):
        c = sio.test_client(app, namespace="/v3", query_string=f"user={user}&chat={chat}")
        c.get_received("/v3")
        return c

    return app.test_client(), {
        "alice1": client(ALICE, CHAT),
        "alice2": client(ALICE, CHAT),
        "bob": client(BOB, CHAT),
        "carol": client(CAROL, OTHER_CHAT),
    }


@pytest.fixture
def refusals(monkeypatch):
    seen = []
    monkeypatch.setattr(
        internal_routes.logger, "warning", lambda msg, *a, **k: seen.append(msg % a if a else msg)
    )
    return seen


def _post(http, payload, *, secret=SECRET, ts=None, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    ts = str(int(time.time())) if ts is None else ts
    return http.post(
        HUDDLE_PATH,
        data=body,
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(secret, ts, body),
            "Content-Type": "application/json",
        },
    )


def _heard(client):
    return [m for m in client.get_received("/v3") if m["name"] in EVENTS]


def _nothing_heard(clients):
    return not any(_heard(c) for c in clients.values())


@pytest.mark.parametrize("event", EVENTS)
def test_the_chats_members_hear_it_once_and_a_person_outside_the_chat_hears_nothing(stack, event):
    http, clients = stack
    push = ENDED if event == "huddle.ended" else {**PUSH, "event": event}
    resp = _post(http, push)
    assert (resp.status_code, resp.get_json()) == (200, {"ok": True})
    for member in ("alice1", "alice2", "bob"):
        got = _heard(clients[member])
        assert [m["name"] for m in got] == [event]
        assert got[0]["args"][0] == {**DATA, "participants": push["participants"]}
    assert _heard(clients["carol"]) == []


def test_the_room_is_the_chats_kind_and_id_together(stack):
    http, clients = stack
    assert _post(http, {**PUSH, "channelKind": 1}).status_code == 200
    assert _nothing_heard(clients)


# --- who may ask -------------------------------------------------------------


def test_a_wrongly_signed_stale_or_unsigned_request_is_refused_and_sends_nothing(stack, refusals):
    http, clients = stack
    now = int(time.time())
    assert _post(http, PUSH, secret="another-secret").status_code == 401
    assert _post(http, PUSH, ts=str(now - 600)).status_code == 401
    assert _post(http, PUSH, ts=str(now + 600)).status_code == 401
    assert _post(http, PUSH, ts="soon").status_code == 401
    assert http.post(HUDDLE_PATH, json=PUSH).status_code == 401
    assert _nothing_heard(clients)
    assert len(refusals) == 5
    assert all("internal huddle push refused" in line for line in refusals)
    assert not any(CHAT in line or ALICE in line for line in refusals)


def test_a_body_changed_after_signing_is_refused(stack):
    http, clients = stack
    ts = str(int(time.time()))
    signed = json.dumps(PUSH).encode()
    resp = http.post(
        HUDDLE_PATH,
        data=signed.replace(CHAT.encode(), OTHER_CHAT.encode()),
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
    assert _post(http, {**PUSH, "channelKind": 9}).status_code == 400
    assert _post(http, {**PUSH, "event": "message.created"}).status_code == 400
    assert _post(http, None, raw=b"not json").status_code == 400
    assert _nothing_heard(clients)


def test_the_size_limit_is_exact(stack):
    http, clients = stack
    base = json.dumps(PUSH)
    pad = " " * (MAX_HUDDLE_BODY_BYTES - len(base))
    assert _post(http, None, raw=(base + pad + " ").encode()).status_code == 413
    assert _nothing_heard(clients)
    assert _post(http, None, raw=(base + pad).encode()).status_code == 200


def test_with_no_secret_configured_everything_is_refused():
    app = Flask(__name__)
    sio = SocketIO(app)
    register_internal_routes(app, sio, secret="")
    assert _post(app.test_client(), PUSH, secret="").status_code == 503


# --- "Not now" reaches the person's own devices only (MIP-3895) -----------------


def _dismiss(http, payload, *, secret=SECRET):
    body = json.dumps(payload).encode()
    ts = str(int(time.time()))
    return http.post(
        HUDDLE_DISMISSED_PATH,
        data=body,
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(secret, ts, body),
            "Content-Type": "application/json",
        },
    )


def _dismissals(client):
    return [m for m in client.get_received("/v3") if m["name"] == "huddle.dismissed"]


def test_a_dismissal_reaches_every_device_of_that_person_and_nobody_else(stack):
    http, clients = stack
    resp = _dismiss(http, {"userId": ALICE, "huddleId": HUDDLE})
    assert (resp.status_code, resp.get_json()) == (200, {"ok": True})
    for device in ("alice1", "alice2"):
        got = _dismissals(clients[device])
        assert [m["args"][0] for m in got] == [{"huddleId": HUDDLE}]
    assert _dismissals(clients["bob"]) == []
    assert _dismissals(clients["carol"]) == []


def test_a_wrongly_signed_or_malformed_dismissal_sends_nothing(stack):
    http, clients = stack
    good = {"userId": ALICE, "huddleId": HUDDLE}
    assert _dismiss(http, good, secret="another-secret").status_code == 401
    assert http.post(HUDDLE_DISMISSED_PATH, json=good).status_code == 401
    for bad in ({}, {"userId": ALICE}, {"huddleId": HUDDLE}, {**good, "userId": 5}, [good]):
        assert _dismiss(http, bad).status_code == 400
    assert _dismiss(http, {**good, "huddleId": "x" * 600}).status_code == 413
    assert all(_dismissals(c) == [] for c in clients.values())


# --- a ring into a running call reaches that person only (MIP-3965) -------------


def _ring(http, payload, *, secret=SECRET):
    body = json.dumps(payload).encode()
    ts = str(int(time.time()))
    return http.post(
        HUDDLE_RING_PATH,
        data=body,
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(secret, ts, body),
            "Content-Type": "application/json",
        },
    )


def _rings(client):
    return [m for m in client.get_received("/v3") if m["name"] == "huddle.ring"]


def test_a_ring_reaches_every_device_of_that_person_and_nobody_else(stack):
    http, clients = stack
    resp = _ring(http, {"userId": ALICE, "huddleId": HUDDLE})
    assert (resp.status_code, resp.get_json()) == (200, {"ok": True})
    for device in ("alice1", "alice2"):
        assert [m["args"][0] for m in _rings(clients[device])] == [{"huddleId": HUDDLE}]
    assert _rings(clients["bob"]) == []
    assert _rings(clients["carol"]) == []


def test_a_wrongly_signed_or_malformed_ring_sends_nothing(stack):
    http, clients = stack
    good = {"userId": ALICE, "huddleId": HUDDLE}
    assert _ring(http, good, secret="another-secret").status_code == 401
    assert http.post(HUDDLE_RING_PATH, json=good).status_code == 401
    for bad in ({}, {"userId": ALICE}, {"huddleId": HUDDLE}, {**good, "userId": 5}, [good]):
        assert _ring(http, bad).status_code == 400
    assert _ring(http, {**good, "huddleId": "x" * 600}).status_code == 413
    assert all(_rings(c) == [] for c in clients.values())

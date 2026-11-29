"""genos-api -> sockets: `/internal/membership/removed` (MIP-1371).

When an owner or editor removes someone from a team, project or chat, genos-api takes the row
away, but the person's browser is still connected and still sits in the rooms it joined: it
kept receiving that project's task events and that chat's messages until it reconnected. After
the removal commits genos-api posts the facts here and this route takes the person's open
sockets out of those rooms.

These pin: only a request signed by the right secret, in time, is accepted; the person
stops receiving what they were removed from, on both namespaces, while everyone else keeps
receiving it; what they were NOT removed from keeps arriving; and a team removal also leaves
the team's own room.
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
    MEMBERSHIP_REMOVED_PATH,
    build_membership_removal,
    register_internal_routes,
    rooms_to_leave,
)
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

SECRET = "sockets-internal-test-secret"
ALICE = "11111111-1111-1111-1111-111111111111"
BOB = "22222222-2222-2222-2222-222222222222"
TEAM = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
CHAN = "cccccccc-cccc-cccc-cccc-cccccccccccc"
OTHER_CHAN = "dddddddd-dddd-dddd-dddd-dddddddddddd"

REMOVAL = {
    "userId": ALICE,
    "teamId": TEAM,
    "scope": "project",
    "projectIds": [7],
    "channels": [{"kind": 3, "id": CHAN}],
}


# --- the body ----------------------------------------------------------------


def test_a_good_body_becomes_a_removal():
    assert build_membership_removal(REMOVAL) == REMOVAL


def test_duplicates_are_dropped_and_extras_are_ignored():
    got = build_membership_removal({**REMOVAL, "projectIds": [7, 7, 8], "x": 1})
    assert got["projectIds"] == [7, 8]
    assert "x" not in got


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "x",
        {},
        {**REMOVAL, "scope": "everything"},
        {**REMOVAL, "userId": ""},
        {**REMOVAL, "userId": "a b"},
        {**REMOVAL, "userId": "x" * 65},
        {**REMOVAL, "userId": 5},
        {**REMOVAL, "teamId": None},
        {**REMOVAL, "projectIds": "7"},
        {**REMOVAL, "projectIds": [0]},
        {**REMOVAL, "projectIds": [True]},
        {**REMOVAL, "projectIds": ["7"]},
        {**REMOVAL, "channels": [{"kind": 9, "id": CHAN}]},
        {**REMOVAL, "channels": [{"kind": True, "id": CHAN}]},
        {**REMOVAL, "channels": [{"kind": 2, "id": "../x"}]},
        {**REMOVAL, "channels": ["channel:2:x"]},
        {**REMOVAL, "projectIds": list(range(1, 502))},
    ],
)
def test_a_malformed_body_builds_nothing(payload):
    assert build_membership_removal(payload) is None


def test_a_team_removal_also_leaves_the_teams_own_room():
    rooms = rooms_to_leave(build_membership_removal({**REMOVAL, "scope": "team"}))
    assert TEAM in rooms["/"]
    assert f"team:{TEAM}" in rooms["/v3"]
    assert "prj-7" in rooms["/"]
    assert f"channel:3:{CHAN}" in rooms["/v3"]


def test_a_project_or_chat_removal_keeps_the_team_room():
    for scope in ("project", "channel"):
        rooms = rooms_to_leave(build_membership_removal({**REMOVAL, "scope": scope}))
        assert TEAM not in rooms["/"]
        assert f"team:{TEAM}" not in rooms["/v3"]


@pytest.mark.parametrize("scope", ["project", "channel"])
def test_leave_team_room_also_leaves_the_teams_own_room(scope):
    """MIP-2684: a person from another team who has nothing left in this one."""
    removal = build_membership_removal({**REMOVAL, "scope": scope, "leaveTeamRoom": True})
    rooms = rooms_to_leave(removal)
    assert TEAM in rooms["/"]
    assert f"team:{TEAM}" in rooms["/v3"]
    assert "prj-7" in rooms["/"]


@pytest.mark.parametrize("value", [False, 1, "true", None])
def test_only_a_literal_true_leaves_the_team_room(value):
    removal = build_membership_removal({**REMOVAL, "leaveTeamRoom": value})
    assert removal == REMOVAL


# --- the route, with real rooms ----------------------------------------------


@pytest.fixture
def stack():
    """An app where Alice and Bob are both in project 7, its chat, and the team rooms, on
    both namespaces, as `connect` leaves them; Alice is also in project 8 and another chat."""
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test"
    sio = SocketIO(app, cors_allowed_origins="*")

    def _join(who, v3):
        rooms = [f"user:{who}", f"team:{TEAM}", f"channel:3:{CHAN}", f"channel:2:{OTHER_CHAN}"]
        if not v3:
            rooms = [who, TEAM, "prj-7", "prj-8"]
        for room in rooms:
            join_room(room)

    @sio.on("connect")
    def _connect():
        _join(request.args.get("user"), False)

    @sio.on("connect", namespace="/v3")
    def _connect_v3():
        _join(request.args.get("user"), True)

    register_internal_routes(app, sio, secret=SECRET)
    clients = {}
    for who in (ALICE, BOB):
        v2 = sio.test_client(app, query_string=f"user={who}")
        v3 = sio.test_client(app, namespace="/v3", query_string=f"user={who}")
        clients[who] = (v2, v3)
        v2.get_received()
        v3.get_received("/v3")
    return app.test_client(), sio, clients


def _post(client, payload, *, secret=SECRET, ts=None, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    ts = str(int(time.time())) if ts is None else ts
    return client.post(
        MEMBERSHIP_REMOVED_PATH,
        data=body,
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(secret, ts, body),
            "Content-Type": "application/json",
        },
    )


def _heard(sio, clients, who, room, namespace):
    """Does `who` receive a message sent to `room`?"""
    v2, v3 = clients[who]
    client = v3 if namespace == "/v3" else v2
    client.get_received(namespace)
    sio.emit("ping", {"n": 1}, to=room, namespace=namespace)
    return any(m["name"] == "ping" for m in client.get_received(namespace))


def test_a_project_removal_stops_the_task_events_and_the_projects_chat(stack):
    http, sio, clients = stack
    assert _heard(sio, clients, ALICE, "prj-7", "/")
    assert _post(http, REMOVAL).status_code == 200
    assert not _heard(sio, clients, ALICE, "prj-7", "/")
    assert not _heard(sio, clients, ALICE, f"channel:3:{CHAN}", "/v3")


def test_everyone_else_keeps_receiving_it(stack):
    http, sio, clients = stack
    _post(http, REMOVAL)
    assert _heard(sio, clients, BOB, "prj-7", "/")
    assert _heard(sio, clients, BOB, f"channel:3:{CHAN}", "/v3")


def test_what_the_person_was_not_removed_from_keeps_arriving(stack):
    http, sio, clients = stack
    _post(http, REMOVAL)
    assert _heard(sio, clients, ALICE, "prj-8", "/")
    assert _heard(sio, clients, ALICE, f"channel:2:{OTHER_CHAN}", "/v3")
    assert _heard(sio, clients, ALICE, TEAM, "/")
    assert _heard(sio, clients, ALICE, f"team:{TEAM}", "/v3")
    assert _heard(sio, clients, ALICE, ALICE, "/")
    assert _heard(sio, clients, ALICE, f"user:{ALICE}", "/v3")


def test_a_team_removal_also_leaves_the_teams_own_rooms(stack):
    http, sio, clients = stack
    assert _post(http, {**REMOVAL, "scope": "team"}).status_code == 200
    assert not _heard(sio, clients, ALICE, TEAM, "/")
    assert not _heard(sio, clients, ALICE, f"team:{TEAM}", "/v3")
    # Their own rooms are theirs, whatever team they were removed from.
    assert _heard(sio, clients, ALICE, ALICE, "/")
    assert _heard(sio, clients, ALICE, f"user:{ALICE}", "/v3")
    assert _heard(sio, clients, BOB, f"team:{TEAM}", "/v3")


def test_leave_team_room_moves_them_out_and_the_notice_keeps_its_scope(stack):
    http, sio, clients = stack
    _, v3 = clients[ALICE]
    v3.get_received("/v3")
    assert _post(http, {**REMOVAL, "leaveTeamRoom": True}).status_code == 200
    # The app is told of a project removal, never of a team one.
    got = [m for m in v3.get_received("/v3") if m["name"] == "membership.removed"]
    assert got[0]["args"][0] == {k: v for k, v in REMOVAL.items() if k != "userId"}
    assert not _heard(sio, clients, ALICE, TEAM, "/")
    assert not _heard(sio, clients, ALICE, f"team:{TEAM}", "/v3")
    assert _heard(sio, clients, BOB, TEAM, "/")


def test_a_chat_removal_leaves_only_that_chat(stack):
    http, sio, clients = stack
    body = {**REMOVAL, "scope": "channel", "projectIds": [], "channels": [{"kind": 3, "id": CHAN}]}
    assert _post(http, body).status_code == 200
    assert not _heard(sio, clients, ALICE, f"channel:3:{CHAN}", "/v3")
    assert _heard(sio, clients, ALICE, "prj-7", "/")


def test_the_person_is_told_so_the_app_can_update_its_lists(stack):
    http, sio, clients = stack
    _, v3 = clients[ALICE]
    v3.get_received("/v3")
    _post(http, REMOVAL)
    got = [m for m in v3.get_received("/v3") if m["name"] == "membership.removed"]
    assert len(got) == 1
    notice = got[0]["args"][0]
    assert notice["scope"] == "project"
    assert notice["projectIds"] == [7]
    assert notice["channels"] == [{"kind": 3, "id": CHAN}]
    # Bob hears nothing about it.
    assert not [m for m in clients[BOB][1].get_received("/v3") if m["name"] == "membership.removed"]


def test_it_reports_how_many_sockets_it_moved(stack):
    http, _, _ = stack
    resp = _post(http, REMOVAL)
    assert resp.get_json() == {"ok": True, "sockets": 2}  # one per namespace


def test_a_person_who_is_not_connected_is_a_quiet_success(stack):
    http, _, _ = stack
    resp = _post(http, {**REMOVAL, "userId": "33333333-3333-3333-3333-333333333333"})
    assert resp.status_code == 200
    assert resp.get_json()["sockets"] == 0


# --- who may ask -------------------------------------------------------------


def test_an_unsigned_or_wrongly_signed_or_stale_request_is_refused(stack):
    http, sio, clients = stack
    assert _post(http, REMOVAL, secret="another-secret").status_code == 401
    assert _post(http, REMOVAL, ts=str(int(time.time()) - 600)).status_code == 401
    assert http.post(MEMBERSHIP_REMOVED_PATH, json=REMOVAL).status_code == 401
    # Nothing moved.
    assert _heard(sio, clients, ALICE, "prj-7", "/")


def test_a_body_changed_after_signing_is_refused(stack):
    http, _, _ = stack
    ts = str(int(time.time()))
    signed = json.dumps(REMOVAL).encode()
    tampered = json.dumps({**REMOVAL, "userId": BOB}).encode()
    resp = http.post(
        MEMBERSHIP_REMOVED_PATH,
        data=tampered,
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(SECRET, ts, signed),
            "Content-Type": "application/json",
        },
    )
    assert resp.status_code == 401


def test_a_malformed_body_is_a_400(stack):
    http, _, _ = stack
    assert _post(http, {**REMOVAL, "scope": "all"}).status_code == 400
    assert _post(http, None, raw=b"not json").status_code == 400


def test_a_huge_body_is_refused(stack):
    http, _, _ = stack
    assert _post(http, None, raw=b"x" * 70000).status_code == 413


def test_with_no_secret_configured_everything_is_refused():
    app = Flask(__name__)
    sio = SocketIO(app)
    register_internal_routes(app, sio, secret="")
    assert _post(app.test_client(), REMOVAL, secret="").status_code == 503

"""The shared user-room nudge helper behind `/internal/broadcast/inbox` and `.../todo` (MIP-1635).

Both routes were two copies of one flow; they now come from `register_user_nudge`. Each route's
own test file (`test_internal_inbox.py`, `test_internal_todo.py`) is unchanged and still passes,
which is the proof the fold changed nothing. These pin the helper itself, and that the two routes
refuse a bad signature, a missing field and a wrong-type id in exactly the same way (same status,
same body, nothing sent, a refusal log naming the route).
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
    INBOX_PATH,
    MAX_INBOX_BODY_BYTES,
    MAX_TODO_BODY_BYTES,
    TODO_PATH,
    build_inbox_push,
    build_todo_push,
    build_user_nudge,
    register_internal_routes,
    register_user_nudge,
)
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

SECRET = "sockets-internal-test-secret"
PUSH = {"userId": "u-1", "teamId": "t-1"}

# path, event, label in the refusal log
ROUTES = [
    pytest.param(INBOX_PATH, "inbox.changed", "inbox", id="inbox"),
    pytest.param(TODO_PATH, "todo.changed", "todo", id="todo"),
]
# path, event, that route's size limit
LIMITS = [
    pytest.param(INBOX_PATH, "inbox.changed", MAX_INBOX_BODY_BYTES, id="inbox"),
    pytest.param(TODO_PATH, "todo.changed", MAX_TODO_BODY_BYTES, id="todo"),
]


def _stack(register):
    """Flask + Socket.IO with `register(app, sio)` applied; clients on `/v3`: two tabs of u-1, u-2."""
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test"
    sio = SocketIO(app, cors_allowed_origins="*")

    @sio.on("connect", namespace="/v3")
    def _connect():
        join_room(f"user:{request.args.get('user')}")

    register(app, sio)

    def client(user):
        c = sio.test_client(app, namespace="/v3", query_string=f"user={user}")
        c.get_received("/v3")
        return c

    return app, app.test_client(), client("u-1"), client("u-1"), client("u-2")


@pytest.fixture
def stack():
    return _stack(lambda app, sio: register_internal_routes(app, sio, secret=SECRET))


@pytest.fixture
def refusals(monkeypatch):
    """The warnings the module logs, so a refusal's log line can be checked."""
    seen = []
    monkeypatch.setattr(
        internal_routes.logger, "warning", lambda msg, *a, **k: seen.append(msg % a if a else msg)
    )
    return seen


def _post(http, path, payload, *, secret=SECRET, ts=None, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    ts = str(int(time.time())) if ts is None else ts
    return http.post(
        path,
        data=body,
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(secret, ts, body),
            "Content-Type": "application/json",
        },
    )


def _received(client, event):
    return [m for m in client.get_received("/v3") if m["name"] == event]


# --- the one builder -------------------------------------------------------------------------


def test_both_routes_validate_with_the_same_builder():
    assert build_inbox_push is build_user_nudge
    assert build_todo_push is build_user_nudge
    assert build_user_nudge(PUSH) == ("u-1", "t-1")
    assert build_user_nudge({"userId": "u-1"}) == ("u-1", None)


# --- the helper on its own: a made-up route proves nothing is tied to inbox or todo ----------


def test_the_helper_serves_any_path_and_event_to_one_user_room_only():
    def register(app, sio):
        register_user_nudge(
            app,
            sio,
            SECRET,
            path="/internal/broadcast/example",
            event="example.changed",
            endpoint="broadcast_example",
            label="example",
            max_body_bytes=256,
        )

    app, http, tab_a, tab_b, other = _stack(register)

    resp = _post(http, "/internal/broadcast/example", PUSH)
    assert (resp.status_code, resp.get_json()) == (200, {"ok": True})
    for tab in (tab_a, tab_b):
        got = _received(tab, "example.changed")
        assert [m["args"][0] for m in got] == [{"teamId": "t-1"}]
    assert _received(other, "example.changed") == []

    # No team id: the event still says so explicitly.
    assert _post(http, "/internal/broadcast/example", {"userId": "u-2"}).status_code == 200
    assert [m["args"][0] for m in _received(other, "example.changed")] == [{"teamId": None}]
    assert _received(tab_a, "example.changed") == []

    # Its own size limit applies, and only POST is served.
    big = {**PUSH, "pad": "x" * 300}
    assert _post(http, "/internal/broadcast/example", big).status_code == 413
    assert http.get("/internal/broadcast/example").status_code == 405
    assert "broadcast_example" in app.view_functions


@pytest.mark.parametrize("secret", [None, ""])
def test_the_helper_with_no_secret_refuses_everything(secret):
    app = Flask(__name__)
    sio = SocketIO(app)
    register_user_nudge(
        app,
        sio,
        secret,
        path="/n",
        event="n.changed",
        endpoint="n",
        label="n",
        max_body_bytes=1024,
    )
    resp = app.test_client().post("/n", data=b"{}", headers={"Content-Type": "application/json"})
    assert resp.status_code == 503
    assert resp.get_json() == {"error": "internal broadcast is not configured"}


# --- both real routes refuse the same things the same way -----------------------------------


@pytest.mark.parametrize("path,event,label", ROUTES)
def test_a_bad_signature_is_a_401_that_sends_and_logs_per_route(
    stack, refusals, path, event, label
):
    http, tab_a, _b, other = stack[1:]
    resp = _post(http, path, PUSH, secret="another-secret")
    assert (resp.status_code, resp.get_json()) == (401, {"error": "unauthorized"})
    assert _received(tab_a, event) == []
    assert _received(other, event) == []
    assert refusals == [f"internal {label} push refused: bad or stale signature"]


@pytest.mark.parametrize("path,event,label", ROUTES)
def test_a_missing_signature_header_is_a_401(stack, refusals, path, event, label):
    http, tab_a = stack[1], stack[2]
    body = json.dumps(PUSH).encode()
    resp = http.post(path, data=body, headers={"Content-Type": "application/json"})
    assert (resp.status_code, resp.get_json()) == (401, {"error": "unauthorized"})
    assert _received(tab_a, event) == []
    assert len(refusals) == 1


@pytest.mark.parametrize("path,event,label", ROUTES)
@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({}, id="empty"),
        pytest.param({"teamId": "t-1"}, id="missing-userId"),
        pytest.param({"userId": 1}, id="int-userId"),
        pytest.param({"userId": ["u-1"]}, id="list-userId"),
        pytest.param({"userId": True}, id="bool-userId"),
        pytest.param({"userId": None}, id="null-userId"),
        pytest.param({"userId": "u-1", "teamId": 5}, id="int-teamId"),
        pytest.param({"userId": "u-1", "teamId": ["t-1"]}, id="list-teamId"),
        pytest.param({"userId": "u-1", "teamId": "t 1"}, id="bad-chars-teamId"),
        pytest.param({"userId": "u-1/../u-2"}, id="room-injection-userId"),
        pytest.param({"userId": "u" * 65}, id="too-long-userId"),
        pytest.param([PUSH], id="array-body"),
    ],
)
def test_a_missing_field_or_wrong_type_id_is_the_same_400(
    stack, refusals, path, event, label, payload
):
    http, tab_a, _b, other = stack[1:]
    resp = _post(http, path, payload)
    assert (resp.status_code, resp.get_json()) == (400, {"error": "invalid body"})
    assert _received(tab_a, event) == []
    assert _received(other, event) == []
    assert refusals == []  # a bad body is not an auth failure


@pytest.mark.parametrize("path,event,label", ROUTES)
def test_a_body_that_is_not_json_is_a_400(stack, path, event, label):
    http, tab_a = stack[1], stack[2]
    resp = _post(http, path, None, raw=b"not json")
    assert (resp.status_code, resp.get_json()) == (400, {"error": "invalid body"})
    assert _received(tab_a, event) == []


@pytest.mark.parametrize("path,event,limit", LIMITS)
def test_the_size_limit_is_checked_before_the_signature(stack, refusals, path, event, limit):
    http, tab_a = stack[1], stack[2]
    big = {**PUSH, "pad": "x" * (limit + 10)}
    resp = _post(http, path, big, secret="another-secret")
    assert (resp.status_code, resp.get_json()) == (413, {"error": "body too large"})
    assert _received(tab_a, event) == []
    assert refusals == []


@pytest.mark.parametrize("path,event,label", ROUTES)
def test_a_signed_push_is_a_200_to_the_one_user_room(stack, path, event, label):
    http, tab_a, tab_b, other = stack[1:]
    resp = _post(http, path, PUSH)
    assert (resp.status_code, resp.get_json()) == (200, {"ok": True})
    for tab in (tab_a, tab_b):
        assert [m["args"][0] for m in _received(tab, event)] == [{"teamId": "t-1"}]
    assert _received(other, event) == []


def test_each_route_sends_only_its_own_event(stack):
    """An inbox push is never a `todo.changed`, nor the other way round."""
    http, tab_a = stack[1], stack[2]
    assert _post(http, INBOX_PATH, PUSH).status_code == 200
    got = tab_a.get_received("/v3")
    assert [m["name"] for m in got] == ["inbox.changed"]
    assert _post(http, TODO_PATH, PUSH).status_code == 200
    got = tab_a.get_received("/v3")
    assert [m["name"] for m in got] == ["todo.changed"]

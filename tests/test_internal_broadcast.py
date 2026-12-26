"""genos-api -> sockets: `/internal/broadcast/task-comment` (MIP-1347).

A task comment written outside the `task_comment` socket handler (the agent's
and MCP's comment tools, undo, plain REST) was never announced, so another
person's open task did not show it. genos-api now posts the change here after it
commits and this route sends it to the project room.

These pin: only a request signed by the right secret, in time, is accepted;
the event goes to the task's project room and nowhere else; and it is the same
`wsType: "task"` shape the browser already handles.
"""

import json
import os
import sys
import time

import pytest
from flask import Flask
from flask_socketio import SocketIO, join_room

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from internal_routes import (
    TASK_COMMENT_PATH,
    build_task_comment_event,
    build_task_comment_v3,
    register_internal_routes,
)
from utils.internal_auth import (
    MAX_SKEW_SECONDS,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    sign,
    verify,
)

SECRET = "sockets-internal-test-secret"
CREATED = {"projectId": 7, "taskId": 42, "commentId": 3, "action": "created"}


# --- the signature -----------------------------------------------------------


def test_a_signature_made_with_the_secret_verifies():
    ts = str(int(time.time()))
    assert verify(SECRET, ts, sign(SECRET, ts, b'{"a":1}'), b'{"a":1}')


@pytest.mark.parametrize("secret", ["", "another-secret"])
def test_a_signature_from_another_or_an_empty_secret_does_not_verify(secret):
    ts = str(int(time.time()))
    assert not verify(SECRET, ts, sign(secret, ts, b"{}") if secret else "sha256=", b"{}")


def test_an_empty_server_secret_refuses_even_a_signature_made_with_an_empty_key():
    ts = str(int(time.time()))
    assert not verify("", ts, sign("", ts, b"{}"), b"{}")


def test_a_changed_body_does_not_verify():
    ts = str(int(time.time()))
    sig = sign(SECRET, ts, b'{"projectId":7}')
    assert not verify(SECRET, ts, sig, b'{"projectId":8}')


@pytest.mark.parametrize("offset", [MAX_SKEW_SECONDS + 5, -(MAX_SKEW_SECONDS + 5)])
def test_a_stale_or_future_timestamp_does_not_verify(offset):
    ts = str(int(time.time()) + offset)
    assert not verify(SECRET, ts, sign(SECRET, ts, b"{}"), b"{}")


@pytest.mark.parametrize("ts", [None, "", "soon"])
def test_a_missing_or_malformed_timestamp_does_not_verify(ts):
    assert not verify(SECRET, ts, "sha256=00", b"{}")


def test_a_missing_signature_does_not_verify():
    assert not verify(SECRET, str(int(time.time())), None, b"{}")


# --- the event ---------------------------------------------------------------


def test_a_new_comment_event_has_the_shape_the_app_reads():
    assert build_task_comment_event(CREATED) == {
        "wsType": "task",
        "isReactionUpdated": False,
        "projectId": 7,
        "taskId": 42,
        "commentId": 3,
        "isEdited": False,
        "isPrivate": False,
    }


def test_an_edit_is_marked_edited_so_the_comment_count_is_left_alone():
    event = build_task_comment_event({**CREATED, "action": "edited"})
    assert event["isEdited"] is True
    assert "isDeleted" not in event


def test_a_delete_carries_the_live_count_the_chip_is_set_from():
    event = build_task_comment_event(
        {**CREATED, "action": "deleted", "taskCommentCount": 2, "isPrivate": True}
    )
    assert event["isDeleted"] is True
    assert event["taskCommentCount"] == 2
    assert event["isPrivate"] is True


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "x",
        {},
        {**CREATED, "action": "reacted"},
        {**CREATED, "projectId": 0},
        {**CREATED, "projectId": -1},
        {**CREATED, "projectId": "7"},
        {**CREATED, "projectId": True},
        {**CREATED, "taskId": None},
        {**CREATED, "commentId": 1.5},
        {**CREATED, "isPrivate": "yes"},
        # A delete without a usable count would corrupt the chip.
        {**CREATED, "action": "deleted"},
        {**CREATED, "action": "deleted", "taskCommentCount": -1},
        {**CREATED, "action": "deleted", "taskCommentCount": "2"},
        {**CREATED, "action": "deleted", "taskCommentCount": True},
    ],
)
def test_a_malformed_body_builds_no_event(payload):
    assert build_task_comment_event(payload) is None


def test_comment_text_sent_by_the_caller_is_never_relayed():
    event = build_task_comment_event({**CREATED, "commentBody": [{"text": "secret"}], "x": 1})
    assert "commentBody" not in event and "x" not in event


# --- the route, with real room delivery --------------------------------------


@pytest.fixture
def stack():
    """An app with two connected users: one in project 7's room, one in 8's."""
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test"
    sio = SocketIO(app, cors_allowed_origins="*")

    @sio.on("connect")
    def _connect():
        from flask import request

        join_room(f"prj-{request.args.get('project')}")

    register_internal_routes(app, sio, secret=SECRET)
    in_seven = sio.test_client(app, query_string="project=7")
    in_eight = sio.test_client(app, query_string="project=8")
    in_seven.get_received()
    in_eight.get_received()
    return app.test_client(), in_seven, in_eight


def _post(client, payload, *, secret=SECRET, ts=None, raw=None, headers=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    ts = str(int(time.time())) if ts is None else ts
    sent = {
        TIMESTAMP_HEADER: ts,
        SIGNATURE_HEADER: sign(secret, ts, body),
        "Content-Type": "application/json",
    }
    sent.update(headers or {})
    return client.post(TASK_COMMENT_PATH, data=body, headers=sent)


def _messages(socket_client):
    return [m for m in socket_client.get_received() if m["name"] == "message"]


def _event(message):
    """The event a client's `socket.on("message", ...)` receives. The test
    client hands a `send(dict)` through as the dict, a list otherwise."""
    args = message["args"]
    return args[0] if isinstance(args, list) else args


def test_a_signed_push_reaches_that_projects_room_only(stack):
    http, in_seven, in_eight = stack
    resp = _post(http, CREATED)

    assert resp.status_code == 200
    got = _messages(in_seven)
    assert len(got) == 1
    assert _event(got[0])["wsType"] == "task"
    assert _event(got[0])["taskId"] == 42
    assert _messages(in_eight) == []


def test_a_push_for_another_project_does_not_reach_this_room(stack):
    http, in_seven, in_eight = stack
    assert _post(http, {**CREATED, "projectId": 8}).status_code == 200
    assert _messages(in_seven) == []
    assert len(_messages(in_eight)) == 1


def test_an_unsigned_push_is_refused_and_announces_nothing(stack):
    http, in_seven, _ = stack
    resp = http.post(TASK_COMMENT_PATH, json=CREATED)
    assert resp.status_code == 401
    assert _messages(in_seven) == []


def test_a_push_signed_with_the_wrong_secret_is_refused(stack):
    http, in_seven, _ = stack
    assert _post(http, CREATED, secret="not-the-secret").status_code == 401
    assert _messages(in_seven) == []


def test_a_stale_push_is_refused(stack):
    http, in_seven, _ = stack
    stale = str(int(time.time()) - MAX_SKEW_SECONDS - 30)
    assert _post(http, CREATED, ts=stale).status_code == 401
    assert _messages(in_seven) == []


def test_a_user_access_token_is_not_a_credential(stack):
    http, in_seven, _ = stack
    resp = http.post(
        TASK_COMMENT_PATH, json=CREATED, headers={"Authorization": "Bearer eyJ.user.token"}
    )
    assert resp.status_code == 401
    assert _messages(in_seven) == []


def test_editing_the_project_in_a_captured_request_does_not_verify(stack):
    http, in_seven, in_eight = stack
    body = json.dumps(CREATED).encode()
    ts = str(int(time.time()))
    resp = http.post(
        TASK_COMMENT_PATH,
        data=body.replace(b'"projectId": 7', b'"projectId": 8'),
        headers={TIMESTAMP_HEADER: ts, SIGNATURE_HEADER: sign(SECRET, ts, body)},
        content_type="application/json",
    )
    assert resp.status_code == 401
    assert _messages(in_eight) == []


def test_a_malformed_body_is_a_400_not_a_broadcast(stack):
    http, in_seven, _ = stack
    assert _post(http, {**CREATED, "action": "explode"}).status_code == 400
    assert _post(http, None, raw=b"not json").status_code == 400
    assert _messages(in_seven) == []


def test_an_oversized_body_is_refused_before_it_is_read(stack):
    http, in_seven, _ = stack
    assert _post(http, None, raw=b"x" * 5000).status_code == 413
    assert _messages(in_seven) == []


def test_an_unconfigured_secret_refuses_everything():
    app = Flask(__name__)
    sio = SocketIO(app, cors_allowed_origins="*")
    register_internal_routes(app, sio, secret="")
    # Even a request signed with the empty key, which would verify if "" counted.
    ts = str(int(time.time()))
    body = json.dumps(CREATED).encode()
    resp = app.test_client().post(
        TASK_COMMENT_PATH,
        data=body,
        headers={TIMESTAMP_HEADER: ts, SIGNATURE_HEADER: sign("", ts, body)},
        content_type="application/json",
    )
    assert resp.status_code == 503


# --- the /v3 event (MIP-3740) -------------------------------------------------

V3 = {**CREATED, "channelId": "c-1", "readerIds": ["u-1"]}


def test_the_v3_event_goes_to_the_project_chat_and_to_those_outside_it():
    rooms, data = build_task_comment_v3(V3)
    assert rooms == ["channel:3:c-1", "user:u-1"]
    assert data == CREATED


def test_without_readers_it_goes_to_the_chat_alone():
    rooms, _ = build_task_comment_v3({**CREATED, "channelId": "c-1"})
    assert rooms == ["channel:3:c-1"]


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"channelId": 5},
        {"channelId": "c:1"},
        {"channelId": "c-1", "readerIds": "u-1"},
        {"channelId": "c-1", "readerIds": ["u 1"]},
        {"channelId": "c-1", "readerIds": [f"u-{n}" for n in range(11)]},
    ],
)
def test_no_v3_event_for_a_chat_or_readers_that_are_not_ids(extra):
    assert build_task_comment_v3({**CREATED, **extra}) is None


def _v3_app():
    app = Flask(__name__)
    socketio = SocketIO(app, async_mode="threading")
    register_internal_routes(app, socketio, SECRET)

    @socketio.on("connect", namespace="/v3")
    def _connect(auth=None):
        for room in (auth or {}).get("rooms", []):
            join_room(room)

    def client(*rooms):
        return socketio.test_client(app, namespace="/v3", auth={"rooms": list(rooms)})

    def post(payload):
        body = json.dumps(payload).encode()
        ts = str(int(time.time()))
        headers = {TIMESTAMP_HEADER: ts, SIGNATURE_HEADER: sign(SECRET, ts, body)}
        return app.test_client().post(
            TASK_COMMENT_PATH, data=body, headers=headers, content_type="application/json"
        )

    return client, post


def _heard(client):
    return [p["args"][0] for p in client.get_received("/v3") if p["name"] == "task.comment_changed"]


def test_only_those_named_hear_it_and_each_of_them_once():
    client, post = _v3_app()
    member = client("channel:3:c-1", "user:u-2")
    both = client("channel:3:c-1", "user:u-1")
    holder = client("user:u-1")
    other = client("channel:3:c-2", "user:u-3")

    assert post(V3).status_code == 200

    assert _heard(member) == [CREATED]
    assert _heard(both) == [CREATED]
    assert _heard(holder) == [CREATED]
    assert _heard(other) == []


def test_a_body_with_no_chat_is_still_taken():
    client, post = _v3_app()
    member = client("channel:3:c-1")
    assert post(CREATED).status_code == 200
    assert _heard(member) == []

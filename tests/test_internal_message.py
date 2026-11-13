"""genos-api -> sockets: `/internal/broadcast/message` (MIP-1459).

genos-api writes some chat messages with no socket handler to announce them: the task card it
posts for a task made over MCP is one. After it commits the message genos-api posts it here, and
this route sends `message.created` / `message.updated` to the channel's `/v3` room, the event and
room the chat already listens on, so a colleague who has that chat open sees the card now.

These pin: only a request signed by the right secret, in time, is accepted; the event goes to that
channel's room and nowhere else; it is the message exactly as given; the room comes from the
message itself; and anything that is not a well-formed message is refused.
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
    MAX_MESSAGE_BODY_BYTES,
    MESSAGE_PATH,
    build_message_push,
    register_internal_routes,
)
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

SECRET = "sockets-internal-test-secret"
CHANNEL_A = "6f1b2c3e-0000-4000-8000-00000000000a"
CHANNEL_B = "6f1b2c3e-0000-4000-8000-00000000000b"
MESSAGE = {
    "id": "6f1b2c3e-0000-4000-8000-000000000001",
    "channelId": CHANNEL_A,
    "channelKind": 3,
    "senderId": "u-1",
    "body": [{"type": "heading", "content": [{"type": "text", "text": "🧾 Ship it"}]}],
    "bodyText": "Ship it",
    "taskId": 7,
    "metadata": {"taskId": 7, "displayId": "WRD-7", "taskStatus": "Open"},
    "isThreadReply": False,
}
PUSH = {"event": "created", "message": MESSAGE}


# --- what is accepted --------------------------------------------------------


def test_a_well_formed_message_is_accepted_as_given_for_its_own_channels_room():
    assert build_message_push(PUSH) == ("message.created", f"channel:3:{CHANNEL_A}", MESSAGE)


def test_an_updated_message_goes_out_as_message_updated():
    event, room, _ = build_message_push({"event": "updated", "message": MESSAGE})
    assert (event, room) == ("message.updated", f"channel:3:{CHANNEL_A}")


@pytest.mark.parametrize("kind", [1, 2, 3, 4])
def test_every_channel_kind_is_accepted(kind):
    pushed = build_message_push({**PUSH, "message": {**MESSAGE, "channelKind": kind}})
    assert pushed[1] == f"channel:{kind}:{CHANNEL_A}"


def test_an_internal_underscore_key_never_reaches_the_room():
    """The Django->Flask hop's private keys (per-recipient notification data) stay private."""
    pushed = build_message_push({**PUSH, "message": {**MESSAGE, "_v3_activities": [{"a": 1}]}})
    assert "_v3_activities" not in pushed[2]


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "x",
        {},
        {"event": "created"},
        {"message": MESSAGE},
        {"event": "deleted", "message": MESSAGE},
        {"event": "", "message": MESSAGE},
        {"event": ["created"], "message": MESSAGE},
        {"event": None, "message": MESSAGE},
        {"event": "created", "message": "x"},
        {"event": "created", "message": []},
        {"event": "created", "message": {**MESSAGE, "id": None}},
        {"event": "created", "message": {**MESSAGE, "id": "a/b"}},
        {"event": "created", "message": {**MESSAGE, "id": 5}},
        {"event": "created", "message": {**MESSAGE, "channelId": None}},
        {"event": "created", "message": {**MESSAGE, "channelId": "room:x"}},
        {"event": "created", "message": {**MESSAGE, "channelKind": 0}},
        {"event": "created", "message": {**MESSAGE, "channelKind": 5}},
        {"event": "created", "message": {**MESSAGE, "channelKind": True}},
        {"event": "created", "message": {**MESSAGE, "channelKind": "3"}},
    ],
)
def test_a_malformed_body_is_refused(payload):
    assert build_message_push(payload) is None


def test_a_room_named_outside_the_message_is_ignored():
    """The room is derived from the message's own channel; a body cannot name one place and
    carry another's message."""
    pushed = build_message_push({**PUSH, "room": f"channel:3:{CHANNEL_B}", "channelId": CHANNEL_B})
    assert pushed[1] == f"channel:3:{CHANNEL_A}"


# --- the route, with real room delivery --------------------------------------


@pytest.fixture
def stack():
    """An app with clients on `/v3`: two in channel A (two members), one in channel B."""
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test"
    sio = SocketIO(app, cors_allowed_origins="*")

    @sio.on("connect", namespace="/v3")
    def _connect():
        join_room(f"channel:3:{request.args.get('channel')}")

    register_internal_routes(app, sio, secret=SECRET)

    def client(channel):
        c = sio.test_client(app, namespace="/v3", query_string=f"channel={channel}")
        c.get_received("/v3")
        return c

    return app.test_client(), client(CHANNEL_A), client(CHANNEL_A), client(CHANNEL_B)


def _post(http, payload, *, secret=SECRET, ts=None, raw=None, headers=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    ts = str(int(time.time())) if ts is None else ts
    sent = {
        TIMESTAMP_HEADER: ts,
        SIGNATURE_HEADER: sign(secret, ts, body),
        "Content-Type": "application/json",
    }
    sent.update(headers or {})
    return http.post(MESSAGE_PATH, data=body, headers=sent)


def _events(client, name="message.created"):
    return [m for m in client.get_received("/v3") if m["name"] == name]


def test_a_signed_push_reaches_every_member_of_that_channel_only(stack):
    http, member_a, member_b, outsider = stack
    resp = _post(http, PUSH)

    assert resp.status_code == 200
    for member in (member_a, member_b):
        got = _events(member)
        assert len(got) == 1
        assert got[0]["args"][0] == MESSAGE
    assert _events(outsider) == []


def test_an_update_is_sent_as_message_updated_and_not_as_created(stack):
    http, member_a, _b, _out = stack
    assert _post(http, {"event": "updated", "message": MESSAGE}).status_code == 200

    received = member_a.get_received("/v3")
    assert [m["name"] for m in received] == ["message.updated"]


def test_the_other_channels_push_does_not_reach_this_channel(stack):
    http, member_a, _b, outsider = stack
    other = {**MESSAGE, "channelId": CHANNEL_B}
    assert _post(http, {"event": "created", "message": other}).status_code == 200
    assert _events(member_a) == []
    assert len(_events(outsider)) == 1


@pytest.mark.parametrize("secret", ["another-secret", ""])
def test_a_wrong_secret_is_refused_and_nothing_is_sent(stack, secret):
    http, member_a, _b, _c = stack
    resp = _post(http, PUSH, secret=secret)
    assert resp.status_code == 401
    assert _events(member_a) == []


def test_a_stale_timestamp_is_refused(stack):
    http, member_a, _b, _c = stack
    resp = _post(http, PUSH, ts=str(int(time.time()) - 3600))
    assert resp.status_code == 401
    assert _events(member_a) == []


def test_a_tampered_body_is_refused(stack):
    http, member_a, _b, _c = stack
    body = json.dumps(PUSH).encode()
    ts = str(int(time.time()))
    resp = http.post(
        MESSAGE_PATH,
        data=body.replace(CHANNEL_A.encode(), CHANNEL_B.encode()),
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(SECRET, ts, body),
            "Content-Type": "application/json",
        },
    )
    assert resp.status_code == 401
    assert _events(member_a) == []


def test_a_malformed_body_is_a_400_and_sends_nothing(stack):
    http, member_a, _b, _c = stack
    assert _post(http, {"event": "created", "message": {"id": "x"}}).status_code == 400
    assert _post(http, None, raw=b"not json").status_code == 400
    assert _events(member_a) == []


def test_a_body_over_the_limit_is_refused(stack):
    http, member_a, _b, _c = stack
    big = {**MESSAGE, "bodyText": "x" * (MAX_MESSAGE_BODY_BYTES + 10)}
    assert _post(http, {"event": "created", "message": big}).status_code == 413
    assert _events(member_a) == []


def test_an_unconfigured_secret_refuses_everything():
    app = Flask(__name__)
    sio = SocketIO(app)
    register_internal_routes(app, sio, secret="")
    http = app.test_client()
    resp = http.post(MESSAGE_PATH, data=b"{}", headers={"Content-Type": "application/json"})
    assert resp.status_code == 503

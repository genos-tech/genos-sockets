"""The sender's ack says why genos-api did not take a message or a comment (MIP-3688).

The content filter answers `422 {"error", "code", "found"}`. The ack carries those three under
`refusal`, beside the fields it had before, and `found` (a word or a link out of the writer's text)
is in no log. The HTTP sessions are mocked with real `requests.Response` objects, so both ways of
calling genos-api run as they do in production.
"""

import json
from unittest.mock import patch

import pytest
import requests

from django_request_handlers import main_handler
from socketio_events.task_comment_handlers import register_task_comment_events
from tests._v3_harness import connect_dispatch, create_v3_app, make_legacy_app, v3_connect
from utils.refusal import refusal_of

FOUND = "https://evil.example.com/a"
SENTENCE = "This link is on a list of known scam pages."
REFUSAL = {"error": SENTENCE, "code": "filter_link", "found": FOUND}
BODY = [{"type": "paragraph", "content": [{"type": "text", "text": "look"}]}]

V3 = "socketio_events_v3._http._session"
CONNECT = "socketio_events_v3.connect_handlers.django_call"
COMMENT = "socketio_events.task_comment_handlers"

SEND = ("message.send", {"channel_id": "c-1", "body": BODY, "correlation_id": "corr-1"})
REPLY = (
    "message.send",
    {"channel_id": "c-1", "body": BODY, "parent_id": "m-0", "correlation_id": "corr-1"},
)
EDIT = ("message.edit", {"message_id": "m-1", "body": BODY, "correlation_id": "corr-1"})


def _answer(status, body):
    response = requests.Response()
    response.status_code = status
    response.url = "http://api.internal/somewhere/"
    response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return response


def _emit_v3(event, payload, answer):
    app, sio = create_v3_app()
    with patch(CONNECT, side_effect=connect_dispatch(channels=[])), patch(V3) as session:
        client = v3_connect(sio, app)
        session.request.return_value = answer
        ack = client.emit(event, payload, namespace="/v3", callback=True)
        client.disconnect(namespace="/v3")
    return ack


def _emit_comment(method_type, answer):
    app, sio = make_legacy_app(register_task_comment_events)
    client = sio.test_client(
        app,
        query_string="teamId=t1&userId=u1",
        headers={"Authorization": "Bearer tok"},
    )
    data = {"method_type": method_type, "task_id": 42, "comment_id": 5, "comment_body": BODY}
    with patch.object(main_handler, "_session") as session, patch(f"{COMMENT}.send") as send:
        session.post.return_value = session.put.return_value = answer
        ack = client.emit("task_comment", data, callback=True)
    client.disconnect()
    send.assert_not_called()
    return ack


@pytest.mark.parametrize("event, payload", [SEND, REPLY, EDIT], ids=["send", "reply", "edit"])
def test_a_refused_message_says_why(event, payload, caplog):
    ack = _emit_v3(event, payload, _answer(422, REFUSAL))

    assert ack == {
        "ok": False,
        "code": "BACKEND_ERROR",
        "message": f"422: {SENTENCE}",
        "refusal": REFUSAL,
        "correlation_id": "corr-1",
    }
    assert FOUND not in caplog.text


@pytest.mark.parametrize("method_type", ["POST", "PUT"], ids=["comment", "comment edit"])
def test_a_refused_task_comment_says_why(method_type, caplog):
    ack = _emit_comment(method_type, _answer(422, REFUSAL))

    assert ack == {"ok": False, "error": "refused", "refusal": REFUSAL}
    assert FOUND not in caplog.text


@pytest.mark.parametrize(
    "status, body",
    [
        (403, {"error": "You can only view this project.", "code": "view_only"}),
        (422, {"error": SENTENCE}),
        (422, {"detail": SENTENCE}),
        (422, b"<html>Unprocessable</html>"),
        (500, REFUSAL),
    ],
    ids=["another status", "no code", "another shape", "a page", "a 500"],
)
def test_any_other_failure_carries_no_refusal(status, body):
    assert "refusal" not in _emit_v3(*SEND, _answer(status, body))
    assert _emit_comment("POST", _answer(status, body)) == {"ok": False, "error": "refused"}


def test_found_is_left_out_when_the_api_sends_none():
    body = {"error": SENTENCE, "code": "filter_file"}

    assert refusal_of(422, body) == body
    assert refusal_of(422, {**body, "found": 7, "more": "x"}) == body

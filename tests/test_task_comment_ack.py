"""The sender's ack of `task_comment` carries the outcome (MIP-1318).

`handle_task_comment` used to return nothing on every path, so a delete
Django refused (403/404, network drop) and one it did were the same empty
ack, and the app could not tell the user the delete failed. It now returns
`{"ok": True, "commentId", "taskCommentCount"}` or `{"ok": False, "error"}`.

The broadcast is separate and must not change: a refused write announces
nothing, an accepted one still goes to the task's project room.
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO

from django_request_handlers.main_handler import methodType

COMMENT = "socketio_events.task_comment_handlers"


def _body(text):
    return [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]


def _client():
    from socketio_events.task_comment_handlers import register_task_comment_events

    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")
    register_task_comment_events(sio)
    return sio.test_client(
        app,
        query_string="teamId=t1&userId=u1&userName=Alice",
        headers={"Authorization": "Bearer tok"},
    )


def _saved(**extra):
    return {
        "comment_id": 5,
        "comment_body": _body("hi"),
        "ts_sent_at": "t",
        "ts_updated_at": "t",
        "sender": "u1",
        "projectId": 7,
        **extra,
    }


# What Django's write returns when it refuses (http_request_with_token
# swallows the HTTP error and hands back {"error": ...}).
REFUSALS = [
    ("forbidden", {"error": "403 Forbidden"}),
    ("not_found", {"error": "404 Not Found"}),
    ("network", {"error": "ConnectionError"}),
]


@patch(f"{COMMENT}.emit")
@patch(f"{COMMENT}.new_task_comment_mentions", return_value=[])
@patch(f"{COMMENT}.update_task_comment_mentions", return_value=([], []))
@patch(f"{COMMENT}.send")
@patch(f"{COMMENT}.http_request_with_token")
class TestTaskCommentAck(unittest.TestCase):
    def _emit(self, method, **extra):
        client = _client()
        try:
            return client.emit(
                "task_comment",
                {
                    "method_type": method,
                    "task_id": 42,
                    "comment_id": 5,
                    "comment_body": _body("hi"),
                    **extra,
                },
                callback=True,
            )
        finally:
            client.disconnect()

    # --- accepted ---------------------------------------------------------

    def test_accepted_post_acks_ok_with_the_new_comment_id(self, http, send, *_):
        http.return_value = _saved(comment_id=9, taskCommentCount=3)
        ack = self._emit(methodType.POST.value)
        self.assertEqual(ack, {"ok": True, "commentId": 9, "taskCommentCount": 3})
        self.assertEqual([c.kwargs["to"] for c in send.call_args_list], ["prj-7"])

    def test_accepted_put_acks_ok(self, http, send, *_):
        http.return_value = _saved()
        ack = self._emit(methodType.PUT.value)
        self.assertEqual(ack["ok"], True)
        self.assertEqual(ack["commentId"], 5)
        self.assertEqual([c.kwargs["to"] for c in send.call_args_list], ["prj-7"])

    def test_accepted_delete_acks_ok_with_the_live_count(self, http, send, *_):
        http.return_value = {"projectId": 7, "taskCommentCount": 0}
        ack = self._emit(methodType.DELETE.value)
        self.assertEqual(ack, {"ok": True, "commentId": 5, "taskCommentCount": 0})
        self.assertEqual([c.kwargs["to"] for c in send.call_args_list], ["prj-7"])
        self.assertEqual(send.call_args.args[0]["taskCommentCount"], 0)
        self.assertIs(send.call_args.args[0]["isDeleted"], True)

    def test_accepted_write_without_a_project_is_still_ok_but_not_broadcast(self, http, send, *_):
        # An API that predates MIP-715 sends no projectId: the write is done,
        # only the room is skipped.
        http.return_value = {"taskCommentCount": 1}
        ack = self._emit(methodType.DELETE.value)
        self.assertEqual(ack["ok"], True)
        send.assert_not_called()

    # --- refused ------------------------------------------------------------

    def test_refused_writes_ack_not_ok_and_announce_nothing(
        self, http, send, mock_update, mock_new, mock_emit
    ):
        for method in (methodType.POST.value, methodType.PUT.value, methodType.DELETE.value):
            for name, refusal in REFUSALS:
                with self.subTest(f"{method} {name}"):
                    http.return_value = refusal
                    ack = self._emit(method)
                    self.assertEqual(ack, {"ok": False, "error": "refused"})
        send.assert_not_called()
        mock_emit.assert_not_called()
        mock_new.assert_not_called()
        mock_update.assert_not_called()

    def test_each_refused_ack_is_its_own_dict(self, http, *_):
        # A caller mutating one ack must not leak into the next.
        http.return_value = {"error": "403 Forbidden"}
        first = self._emit(methodType.DELETE.value)
        first["error"] = "tampered"
        self.assertEqual(self._emit(methodType.DELETE.value)["error"], "refused")

    def test_unknown_method_acks_not_ok(self, http, send, *_):
        ack = self._emit("PATCH")
        self.assertEqual(ack, {"ok": False, "error": "unsupported_method"})
        http.assert_not_called()
        send.assert_not_called()

    # --- old clients ------------------------------------------------------------

    def test_a_client_without_an_ack_callback_is_unaffected(self, http, send, *_):
        http.return_value = _saved()
        client = _client()
        client.emit(
            "task_comment",
            {"method_type": "POST", "task_id": 42, "comment_body": _body("hi")},
        )
        client.disconnect()
        self.assertEqual([c.kwargs["to"] for c in send.call_args_list], ["prj-7"])


if __name__ == "__main__":
    unittest.main()

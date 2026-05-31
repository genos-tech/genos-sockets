"""Integration tests for the bug-3 mention -> v3 activity path.

These machine-verify what was previously only backend-unit-verified: that
emitting the legacy `/`-namespace socket events `task_body_mention`,
`note_mention`, and `task_comment` results in (a) a POST to the v3
`api/v3/activities/surface/` endpoint (for body/note surfaces) or a
`_v3_activities` fan-out (for comments), and (b) an `activity.created`
emit to each recipient's `user:{id}` room on the `/v3` namespace.

Run (pytest is NOT installed in this env):
    cd backend && python -m unittest tests.test_socketio_mention_activity -v

Patch targets note: `django_call` and `emit` are bound into
`utils.activity_emitter` at import, so they are patched THERE
(`utils.activity_emitter.django_call` / `.emit`) — not at their
definition sites. `task_comment` bypasses `utils.activity_emitter`
entirely and emits via the `emit` imported into its own handler module.

Cross-namespace emits (a `/` handler emitting to a `/v3` room) are
invisible to the legacy test client's `get_received()`, so emits are
observed by patching `emit` and asserting on `call_args_list`.
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO

from django_request_handlers.main_handler import methodType


def _make_app(register):
    """A SocketIO app with ONLY the handler under test registered — so no
    connect-handler HTTP calls need mocking."""
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")
    register(sio)
    return app, sio


def _connect(sio, app):
    # Connect-time query_string + Authorization header are readable from
    # request.args / request.headers during a SUBSEQUENT event (proven by
    # the existing heartbeat test).
    return sio.test_client(
        app,
        query_string="teamId=t1&userId=u1&userName=Alice",
        headers={"Authorization": "Bearer tok"},
    )


def _activity_emits(mock_emit):
    return [c for c in mock_emit.call_args_list if c.args and c.args[0] == "activity.created"]


class TestTaskBodyMentionActivity(unittest.TestCase):
    @patch("utils.activity_emitter.emit")
    @patch("utils.activity_emitter.django_call")
    def test_surface_post_and_v3_emit(self, mock_django_call, mock_emit):
        from socketio_events.task_body_mention_handlers import (
            register_task_body_mention_events,
        )

        mock_django_call.return_value = {
            "activities": [
                {"recipientUserId": "u2", "id": "a1", "surfaceType": 5},
                {"recipientUserId": "u3", "id": "a2", "surfaceType": 5},
            ]
        }
        app, sio = _make_app(register_task_body_mention_events)
        client = _connect(sio, app)
        self.assertTrue(client.is_connected())

        client.emit(
            "task_body_mention",
            {
                "task_id": 42,
                "task_title": "Ship it",
                "project_id": 7,
                "project_name": "Proj",
                "display_id": "PROJ-42",
                "ts_mentioned_at": "2026-05-30T00:00:00Z",
                "newly_mentioned_user_ids": ["u2", "u3"],
                "all_mentioned_user_ids": ["u2", "u3"],
                # omit mentioned_group_ids so resolve_groups is never called
            },
        )

        # (a) the v3 surface POST — django_call called positionally:
        #     (access_token, post, url, payload)
        self.assertEqual(mock_django_call.call_count, 1)
        access_token, _verb, url, payload = mock_django_call.call_args.args
        self.assertEqual(access_token, "Bearer tok")  # from the connect header
        self.assertEqual(url, "api/v3/activities/surface/")
        self.assertEqual(payload["surface_type"], 5)
        self.assertEqual(payload["entity_key"], "task:42")
        self.assertEqual(payload["team_id"], "t1")  # from request.args
        self.assertEqual(sorted(payload["newly_mentioned_user_ids"]), ["u2", "u3"])

        # (b) one activity.created per recipient on /v3
        emitted = _activity_emits(mock_emit)
        self.assertEqual(len(emitted), 2)
        self.assertEqual({c.kwargs["to"] for c in emitted}, {"user:u2", "user:u3"})
        for c in emitted:
            self.assertEqual(c.kwargs["namespace"], "/v3")
        client.disconnect()


class TestNoteMentionActivity(unittest.TestCase):
    @patch("utils.activity_emitter.emit")
    @patch("utils.activity_emitter.django_call")
    def test_task_note_surface_post(self, mock_django_call, mock_emit):
        from socketio_events.note_mention_handlers import register_note_mention_events

        mock_django_call.return_value = {"activities": [{"recipientUserId": "u2", "id": "a1"}]}
        app, sio = _make_app(register_note_mention_events)
        client = _connect(sio, app)

        client.emit(
            "note_mention",
            {
                "note_type": 2,  # task note -> surface chat_type 7
                "note_id": 55,
                "note_title": "Synthesis methodology",
                "ts_mentioned_at": "2026-05-30T00:00:00Z",
                "newly_mentioned_user_ids": ["u2"],
                "all_mentioned_user_ids": ["u2"],
                "project_id": 7,
                "task_id": 9,
            },
        )

        self.assertEqual(mock_django_call.call_count, 1)
        _t, _v, url, payload = mock_django_call.call_args.args
        self.assertEqual(url, "api/v3/activities/surface/")
        self.assertEqual(payload["surface_type"], 7)
        self.assertEqual(payload["entity_key"], "note:2:55")
        emitted = _activity_emits(mock_emit)
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0].kwargs["to"], "user:u2")
        self.assertEqual(emitted[0].kwargs["namespace"], "/v3")
        client.disconnect()

    @patch("utils.activity_emitter.emit")
    @patch("utils.activity_emitter.django_call")
    def test_invalid_note_payload_is_noop(self, mock_django_call, mock_emit):
        from socketio_events.note_mention_handlers import register_note_mention_events

        app, sio = _make_app(register_note_mention_events)
        client = _connect(sio, app)
        client.emit("note_mention", {})  # missing note_type/note_id -> early return
        self.assertEqual(mock_django_call.call_count, 0)
        self.assertEqual(len(_activity_emits(mock_emit)), 0)
        client.disconnect()


class TestTaskCommentMentionActivity(unittest.TestCase):
    # task_comment bypasses utils.activity_emitter entirely: it emits via
    # the `emit` imported INTO its own handler module and gets the
    # activities from the comment POST's `_v3_activities`.
    @patch("socketio_events.task_comment_handlers.emit")
    @patch("socketio_events.task_comment_handlers.new_task_comment_mentions")
    @patch("socketio_events.task_comment_handlers.http_request_with_token")
    def test_comment_post_returns_v3_activities(self, mock_http, mock_new_mentions, mock_emit):
        from socketio_events.task_comment_handlers import register_task_comment_events

        mock_http.return_value = {
            "comment_id": 99,
            "comment_body": "hi @u2",
            "ts_sent_at": "t",
            "ts_updated_at": "t",
            "sender": "u1",
            "_v3_activities": [{"recipientUserId": "u2", "id": "a1"}],
        }
        mock_new_mentions.return_value = ["u2"]

        app, sio = _make_app(register_task_comment_events)
        client = _connect(sio, app)
        client.emit(
            "task_comment",
            {
                "method_type": methodType.POST.value,
                "task_id": 42,
                "project_id": 7,
                "project_name": "Proj",
                "is_private": False,
                "comment_body": "hi @u2",
            },
        )

        emitted = _activity_emits(mock_emit)
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0].kwargs["to"], "user:u2")
        self.assertEqual(emitted[0].kwargs["namespace"], "/v3")
        client.disconnect()


class TestMentionActivityBackendFailure(unittest.TestCase):
    # Regression guard for the bug-3 silent-swallow: if the v3 surface
    # persist fails, the handler must NOT crash and must NOT emit.
    @patch("utils.activity_emitter.emit")
    @patch("utils.activity_emitter.django_call")
    def test_backend_error_no_emit_no_crash(self, mock_django_call, mock_emit):
        from socketio_events_v3._helpers import BackendError
        from socketio_events.task_body_mention_handlers import (
            register_task_body_mention_events,
        )

        mock_django_call.side_effect = BackendError("500: boom")
        app, sio = _make_app(register_task_body_mention_events)
        client = _connect(sio, app)
        client.emit(
            "task_body_mention",
            {
                "task_id": 42,
                "task_title": "x",
                "project_id": 7,
                "project_name": "P",
                "ts_mentioned_at": "t",
                "newly_mentioned_user_ids": ["u2"],
                "all_mentioned_user_ids": ["u2"],
            },
        )
        self.assertEqual(mock_emit.call_count, 0)  # swallowed -> no live push
        self.assertTrue(client.is_connected())  # handler did not crash
        client.disconnect()


if __name__ == "__main__":
    unittest.main()

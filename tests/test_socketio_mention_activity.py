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

    @patch("utils.activity_emitter.emit")
    @patch("utils.activity_emitter.django_call")
    def test_legacy_single_list_maps_to_newly_and_all(self, mock_django_call, mock_emit):
        # Legacy clients send only `mentioned_user_ids` (neither
        # `newly_*` nor `all_*`). The handler treats that single list as
        # BOTH newly and all, so the surface POST's newly list mirrors it.
        from socketio_events.task_body_mention_handlers import (
            register_task_body_mention_events,
        )

        mock_django_call.return_value = {"activities": [{"recipientUserId": "u2", "id": "a1"}]}
        app, sio = _make_app(register_task_body_mention_events)
        client = _connect(sio, app)
        client.emit(
            "task_body_mention",
            {
                "task_id": 42,
                "task_title": "t",
                "project_id": 7,
                "project_name": "P",
                "ts_mentioned_at": "t",
                "mentioned_user_ids": ["u2", "u3"],  # legacy single list
                # no newly_/all_ keys → exercises the legacy else-branch
            },
        )
        self.assertEqual(mock_django_call.call_count, 1)
        _t, _v, _url, payload = mock_django_call.call_args.args
        self.assertEqual(sorted(payload["newly_mentioned_user_ids"]), ["u2", "u3"])
        client.disconnect()

    @patch("utils.activity_emitter.emit")
    @patch("utils.activity_emitter.django_call")
    @patch("socketio_events.task_body_mention_handlers.resolve_groups")
    def test_group_mentions_resolve_and_merge_into_recipients(
        self, mock_resolve, mock_django_call, mock_emit
    ):
        # A direct socket call carrying mentioned_group_ids: resolve_groups
        # returns {group_id: [member_ids]}; the handler flattens those member
        # lists and unions them with the direct mentions. (Regression guard:
        # this path previously raised `TypeError: set | dict`.)
        from socketio_events.task_body_mention_handlers import (
            register_task_body_mention_events,
        )

        mock_resolve.return_value = {"5": ["u9", "u10"]}
        mock_django_call.return_value = {"activities": []}
        app, sio = _make_app(register_task_body_mention_events)
        client = _connect(sio, app)
        client.emit(
            "task_body_mention",
            {
                "task_id": 42,
                "task_title": "t",
                "project_id": 7,
                "project_name": "P",
                "ts_mentioned_at": "t",
                "newly_mentioned_user_ids": ["u2"],
                "all_mentioned_user_ids": ["u2"],
                "mentioned_group_ids": [5],
            },
        )
        # Group ids are str-coerced into the resolve_groups arg set.
        mock_resolve.assert_called_once()
        self.assertEqual(mock_resolve.call_args.args[1], {"5"})
        self.assertEqual(mock_django_call.call_count, 1)
        _t, _v, _url, payload = mock_django_call.call_args.args
        # direct u2 + group-resolved u9, u10, deduped.
        self.assertEqual(sorted(payload["newly_mentioned_user_ids"]), ["u10", "u2", "u9"])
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
    def test_chat_note_thread_forwards_parent_chat_uuid(self, mock_django_call, mock_emit):
        # Regression guard: a chat note (note_type=3 -> surface 8) inside a
        # DM THREAD forwards the parent chat's routing. `thread_id` is the
        # thread-root Message UUID. The handler must NOT int()-parse it (that
        # raises ValueError) and that failure must NOT clobber `chat_type`,
        # or `_build_meta` drops the whole parent-chat block and the activity
        # renders with a generic icon instead of the parent chat's avatar.
        from socketio_events.note_mention_handlers import register_note_mention_events

        mock_django_call.return_value = {"activities": [{"recipientUserId": "u2", "id": "a1"}]}
        app, sio = _make_app(register_note_mention_events)
        client = _connect(sio, app)

        client.emit(
            "note_mention",
            {
                "note_type": 3,  # chat note -> surface chat_type 8
                "note_id": 120,
                "note_title": "Thread chat note",
                "ts_mentioned_at": "2026-06-06T00:00:00Z",
                "newly_mentioned_user_ids": ["u2"],
                "all_mentioned_user_ids": ["u2"],
                "chat_type": 1,  # DM
                "chat_id": "873e9667-065d-44d9-94ad-c6c2c4d3706e",  # channel UUID
                "thread_id": "2cd3dc95-67a4-49fe-8af8-156a31973826",  # thread-root UUID
            },
        )

        self.assertEqual(mock_django_call.call_count, 1)
        _t, _v, url, payload = mock_django_call.call_args.args
        self.assertEqual(url, "api/v3/activities/surface/")
        self.assertEqual(payload["surface_type"], 8)
        meta = payload["meta"]
        # The parent-chat routing survived: chat_type parsed to int,
        # chat_id + thread_id passed through opaque (UUIDs intact).
        self.assertEqual(meta["chatType"], 1)
        self.assertEqual(meta["chatId"], "873e9667-065d-44d9-94ad-c6c2c4d3706e")
        self.assertEqual(meta["threadId"], "2cd3dc95-67a4-49fe-8af8-156a31973826")
        client.disconnect()

    @patch("utils.activity_emitter.emit")
    @patch("utils.activity_emitter.django_call")
    def test_chat_note_nonthread_parent_chat_defaults_thread_zero(
        self, mock_django_call, mock_emit
    ):
        # A non-thread chat note omits thread_id: the parent-chat block is
        # still emitted and threadId defaults to 0 (not dropped).
        from socketio_events.note_mention_handlers import register_note_mention_events

        mock_django_call.return_value = {"activities": [{"recipientUserId": "u2", "id": "a1"}]}
        app, sio = _make_app(register_note_mention_events)
        client = _connect(sio, app)

        client.emit(
            "note_mention",
            {
                "note_type": 3,
                "note_id": 121,
                "note_title": "Plain chat note",
                "ts_mentioned_at": "2026-06-06T00:00:00Z",
                "newly_mentioned_user_ids": ["u2"],
                "all_mentioned_user_ids": ["u2"],
                "chat_type": 2,  # GM
                "chat_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                # thread_id omitted -> None -> defaults to 0
            },
        )

        self.assertEqual(mock_django_call.call_count, 1)
        _t, _v, _url, payload = mock_django_call.call_args.args
        meta = payload["meta"]
        self.assertEqual(meta["chatType"], 2)
        self.assertEqual(meta["chatId"], "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
        self.assertEqual(meta["threadId"], 0)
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

    @patch("utils.activity_emitter.emit")
    @patch("utils.activity_emitter.django_call")
    def test_unknown_note_type_is_noop(self, mock_django_call, mock_emit):
        # note_type parses as an int but isn't in {1,2,3} -> no surface
        # chat_type -> early return (distinct from the missing-key return).
        from socketio_events.note_mention_handlers import register_note_mention_events

        app, sio = _make_app(register_note_mention_events)
        client = _connect(sio, app)
        client.emit(
            "note_mention",
            {
                "note_type": 99,
                "note_id": 1,
                "newly_mentioned_user_ids": ["u2"],
                "all_mentioned_user_ids": ["u2"],
            },
        )
        self.assertEqual(mock_django_call.call_count, 0)
        self.assertEqual(len(_activity_emits(mock_emit)), 0)
        client.disconnect()

    @patch("utils.activity_emitter.emit")
    @patch("utils.activity_emitter.django_call")
    def test_task_note_unparseable_fk_is_swallowed_and_still_persists(
        self, mock_django_call, mock_emit
    ):
        # A task note (note_type=2) forwards project_id/task_id. If they're
        # non-numeric, the int() parse raises ValueError, which the handler
        # catches and nulls out — the surface persist still proceeds.
        from socketio_events.note_mention_handlers import register_note_mention_events

        mock_django_call.return_value = {"activities": [{"recipientUserId": "u2", "id": "a1"}]}
        app, sio = _make_app(register_note_mention_events)
        client = _connect(sio, app)
        client.emit(
            "note_mention",
            {
                "note_type": 2,
                "note_id": 55,
                "note_title": "N",
                "newly_mentioned_user_ids": ["u2"],
                "all_mentioned_user_ids": ["u2"],
                "project_id": "not-an-int",  # int() -> ValueError -> swallowed
                "task_id": "also-bad",
            },
        )
        # The persist is unaffected by the bad FK values.
        self.assertEqual(mock_django_call.call_count, 1)
        _t, _v, url, payload = mock_django_call.call_args.args
        self.assertEqual(url, "api/v3/activities/surface/")
        self.assertEqual(payload["entity_key"], "note:2:55")
        # project/task ids were nulled out, so they don't appear in meta.
        self.assertNotIn("projectId", payload["meta"])
        self.assertNotIn("taskId", payload["meta"])
        client.disconnect()

    @patch("utils.activity_emitter.emit")
    @patch("utils.activity_emitter.django_call")
    @patch("socketio_events.note_mention_handlers.resolve_groups")
    def test_group_mentions_resolve_and_merge_into_recipients(
        self, mock_resolve, mock_django_call, mock_emit
    ):
        # Same group-resolution fan-out as task body: resolve_groups returns
        # {group_id: [member_ids]}, flattened + unioned with direct mentions.
        # (Regression guard: previously raised `TypeError: set | dict`.)
        from socketio_events.note_mention_handlers import register_note_mention_events

        mock_resolve.return_value = {"5": ["u9"]}
        mock_django_call.return_value = {"activities": []}
        app, sio = _make_app(register_note_mention_events)
        client = _connect(sio, app)
        client.emit(
            "note_mention",
            {
                "note_type": 1,
                "note_id": 55,
                "newly_mentioned_user_ids": ["u2"],
                "all_mentioned_user_ids": ["u2"],
                "mentioned_group_ids": [5],
            },
        )
        mock_resolve.assert_called_once()
        self.assertEqual(mock_django_call.call_count, 1)
        _t, _v, _url, payload = mock_django_call.call_args.args
        self.assertEqual(sorted(payload["newly_mentioned_user_ids"]), ["u2", "u9"])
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

    @patch("socketio_events.task_comment_handlers.emit")
    @patch("socketio_events.task_comment_handlers.update_task_comment_mentions")
    @patch("socketio_events.task_comment_handlers.http_request_with_token")
    def test_comment_put_edits_via_update_mentions(self, mock_http, mock_update, mock_emit):
        # The PUT (edit) branch proxies a PUT to task/comment/ and routes
        # the mention diff through update_task_comment_mentions (NOT the
        # new_* path used by POST). The _v3_activities fan-out is shared.
        from socketio_events.task_comment_handlers import register_task_comment_events

        mock_http.return_value = {
            "comment_id": 99,
            "comment_body": "edited @u2",
            "ts_sent_at": "t",
            "ts_updated_at": "t2",
            "sender": "u1",
            "_v3_activities": [{"recipientUserId": "u2", "id": "a1"}],
        }
        mock_update.return_value = (["u3"], ["u2"])  # (deleted, mentioned)

        app, sio = _make_app(register_task_comment_events)
        client = _connect(sio, app)
        client.emit(
            "task_comment",
            {
                "method_type": methodType.PUT.value,
                "task_id": 42,
                "comment_id": 99,
                "project_id": 7,
                "project_name": "Proj",
                "is_private": True,
                "comment_body": "edited @u2",
            },
        )

        # Django edit proxied as a PUT to the comment endpoint.
        self.assertEqual(mock_http.call_count, 1)
        kw = mock_http.call_args.kwargs
        self.assertEqual(kw["method"], methodType.PUT)
        self.assertEqual(kw["url"], "task/comment/")
        self.assertEqual(kw["data"]["comment_id"], 99)
        # Edit path uses the update (diff) mention helper.
        mock_update.assert_called_once()
        # _v3_activities still fan out to the recipient's /v3 user room.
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
        from socketio_events.task_body_mention_handlers import (
            register_task_body_mention_events,
        )
        from socketio_events_v3._helpers import BackendError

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

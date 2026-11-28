"""Additional v3 `message_handlers` coverage beyond
`test_socketio_events_v3.py` (which covers `message.send` happy-path +
BACKEND_ERROR).

This module fills the gaps for the remaining mutation-event branches:

  * `message.edit` — validation (missing `message_id`, non-list `body`),
    the `message.updated` broadcast (room derived from the *server*
    response, not the client), correlation echo, ack-carries-data, and
    BACKEND_ERROR (e.g. Django 403 for a non-sender) skipping the
    broadcast.
  * `message.delete` — validation (requires `message_id` + `channel_id`
    + `channel_kind`, where the kind check is `is None` so kind 0 is
    valid), the whitelisted `message.deleted` broadcast (NOT a full
    message echo), the no-`data` success ack, the thread-parent
    `message.reply_count_changed` delta when `parent_id` is set, and the
    non-fatal parent-fetch failure path.
  * `message.send` — the branches beyond the happy-path/BACKEND_ERROR
    already in test_socketio_events_v3.py: non-list `body` validation, the
    per-recipient `activity.created` fan-out (incl. the recipient-less skip
    and stripping the internal `_v3_activities` key from the channel
    broadcast), and the thread `message.reply_count_changed` delta (+ its
    non-fatal parent-fetch failure), symmetric to the delete path.

Notes from reading the source:
  * The delete handler's docstring says it broadcasts `message.updated`
    for the parent; the code actually emits the narrower
    `message.reply_count_changed`. The code (and this module's FOCUS) is
    canonical — we assert `message.reply_count_changed`.
  * The `if not access_token: UNAUTHENTICATED` branch in edit/delete is
    unreachable from a connected client: connect already rejects a
    missing token, so any live session carries one. It's gated upstream
    at connect; not exercised here.

Patch rule: every handler does `from socketio_events_v3._http import
django_call` into its OWN module, so we patch
`socketio_events_v3.message_handlers.django_call`. We also patch
`socketio_events_v3.connect_handlers.django_call` on every test (even
pure-validation ones) so no real Django call can leak, and so the
connecting client joins `channel:2:c-1` and can observe the broadcast.
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect


def _by_name(received, name):
    """All broadcast frames with the given event name."""
    return [m for m in received if m["name"] == name]


# ---- message.edit ----------------------------------------------------------


class TestMessageEdit(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_edit_missing_message_id_validation_failed(self, mock_msg, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.edit",
            {"body": [{"type": "p"}], "correlation_id": "edit-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("message_id", ack["message"])
        self.assertEqual(ack["correlation_id"], "edit-1")
        # No Django call was made on a validation failure.
        mock_msg.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_edit_non_list_body_validation_failed(self, mock_msg, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.edit",
            {"message_id": "m-1", "body": "not-a-list", "correlation_id": "edit-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("body", ack["message"])
        self.assertEqual(ack["correlation_id"], "edit-2")
        mock_msg.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_edit_happy_path_broadcasts_message_updated(self, mock_msg, mock_connect):
        # Member of c-1 (kind 2) → joined room channel:2:c-1.
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        # The broadcast room is derived from the SERVER response's
        # channelKind/channelId — match the connected room so the
        # message.updated broadcast lands back on this client.
        mock_msg.return_value = {
            "id": "m-1",
            "channelKind": 2,
            "channelId": "c-1",
            "body": [{"type": "p", "text": "edited"}],
        }
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.edit",
            {
                "message_id": "m-1",
                "body": [{"type": "p", "text": "edited"}],
                "body_text": "edited",
                "correlation_id": "edit-7",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "edit-7")
        # The success ack carries the updated message back as `data`.
        self.assertIn("data", ack)
        self.assertEqual(ack["data"]["id"], "m-1")

        received = client.get_received(namespace="/v3")
        updated = _by_name(received, "message.updated")
        self.assertEqual(len(updated), 1)
        payload = updated[0]["args"][0]
        self.assertEqual(payload["id"], "m-1")
        self.assertEqual(payload["correlation_id"], "edit-7")
        # Body from the server response is echoed in the broadcast.
        self.assertEqual(payload["body"], [{"type": "p", "text": "edited"}])
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_edit_room_derived_from_server_not_connection(self, mock_msg, mock_connect):
        # The client is in channel:2:c-1. The server says the message
        # actually belongs to a DIFFERENT channel (c-OTHER). The handler
        # routes the broadcast to the server-derived room, so this client
        # (not a member of c-OTHER) must NOT receive message.updated even
        # though the edit ack succeeds.
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_msg.return_value = {
            "id": "m-9",
            "channelKind": 2,
            "channelId": "c-OTHER",
        }
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.edit",
            {"message_id": "m-9", "body": [{"type": "p"}], "correlation_id": "edit-9"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        received = client.get_received(namespace="/v3")
        self.assertEqual(len(_by_name(received, "message.updated")), 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_edit_backend_error_no_broadcast(self, mock_msg, mock_connect):
        from socketio_events_v3._helpers import BackendError

        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        # Django rejects the edit (e.g. 403 non-sender) → BackendError →
        # BACKEND_ERROR ack, and the message.updated broadcast is skipped.
        mock_msg.side_effect = BackendError("403: Only the sender can edit.")
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.edit",
            {
                "message_id": "m-1",
                "body": [{"type": "p"}],
                "correlation_id": "edit-403",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("403", ack["message"])
        self.assertEqual(ack["correlation_id"], "edit-403")
        # The broadcast must never reach subscribers on an error.
        received = client.get_received(namespace="/v3")
        self.assertEqual(len(_by_name(received, "message.updated")), 0)
        client.disconnect(namespace="/v3")


# ---- message.delete --------------------------------------------------------


class TestMessageDelete(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_delete_missing_channel_kind_validation_failed(self, mock_msg, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)

        # message_id + channel_id present, but channel_kind omitted →
        # VALIDATION_FAILED (the handler requires all three).
        ack = client.emit(
            "message.delete",
            {"message_id": "m-1", "channel_id": "c-1", "correlation_id": "del-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_kind", ack["message"])
        self.assertEqual(ack["correlation_id"], "del-1")
        mock_msg.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_delete_missing_message_id_validation_failed(self, mock_msg, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.delete",
            {"channel_id": "c-1", "channel_kind": 2, "correlation_id": "del-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("message_id", ack["message"])
        mock_msg.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_delete_missing_channel_id_validation_failed(self, mock_msg, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.delete",
            {"message_id": "m-1", "channel_kind": 2, "correlation_id": "del-3"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_id", ack["message"])
        mock_msg.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_delete_channel_kind_zero_passes_validation(self, mock_msg, mock_connect):
        # The validation guard is `channel_kind is None`, not a falsy
        # check — so kind 0 is a valid kind and must NOT be rejected.
        # The Django DELETE returns 204 (None body).
        mock_connect.side_effect = connect_dispatch(channels=[])
        mock_msg.return_value = None
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.delete",
            {
                "message_id": "m-1",
                "channel_id": "c-1",
                "channel_kind": 0,
                "correlation_id": "del-0",
            },
            namespace="/v3",
            callback=True,
        )
        # Reaches Django and succeeds — not a validation failure.
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "del-0")
        mock_msg.assert_called_once()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_delete_happy_path_broadcasts_whitelisted_deleted(self, mock_msg, mock_connect):
        # Member of c-1 (kind 2). Delete routes to channel:2:c-1 (the
        # client's own delete args), so the broadcast lands back here.
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_msg.return_value = None  # Django 204 No Content.
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.delete",
            {
                "message_id": "m-1",
                "channel_id": "c-1",
                "channel_kind": 2,
                "correlation_id": "del-7",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "del-7")
        # Delete's success ack carries NO data (ok_ack(correlation_id=corr)).
        self.assertNotIn("data", ack)

        received = client.get_received(namespace="/v3")
        deleted = _by_name(received, "message.deleted")
        self.assertEqual(len(deleted), 1)
        payload = deleted[0]["args"][0]
        # Whitelisted payload — exactly these keys, derived from the
        # client-supplied delete args (not a full message echo).
        self.assertEqual(
            payload,
            {
                "id": "m-1",
                "channelId": "c-1",
                "channelKind": 2,
                "correlation_id": "del-7",
            },
        )
        # No parent_id → no reply-count delta.
        self.assertEqual(len(_by_name(received, "message.reply_count_changed")), 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_delete_backend_error_no_broadcast(self, mock_msg, mock_connect):
        from socketio_events_v3._helpers import BackendError

        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_msg.side_effect = BackendError("403: not allowed")
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.delete",
            {
                "message_id": "m-1",
                "channel_id": "c-1",
                "channel_kind": 2,
                "correlation_id": "del-403",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("403", ack["message"])
        self.assertEqual(ack["correlation_id"], "del-403")
        received = client.get_received(namespace="/v3")
        self.assertEqual(len(_by_name(received, "message.deleted")), 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_delete_thread_reply_broadcasts_reply_count_changed(self, mock_msg, mock_connect):
        # Deleting a thread reply: two Django calls in order —
        #   1) DELETE the message (204 → None)
        #   2) GET the parent (returns fresh parent with replyCount)
        # → broadcasts message.reply_count_changed (narrow delta) to the
        # same channel room as the delete args.
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_msg.side_effect = [
            None,  # DELETE message
            {"channelId": "c-1", "channelKind": 2, "replyCount": 3},  # GET parent
        ]
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.delete",
            {
                "message_id": "m-reply",
                "channel_id": "c-1",
                "channel_kind": 2,
                "parent_id": "m-parent",
                "correlation_id": "del-thread",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "del-thread")

        received = client.get_received(namespace="/v3")
        # The reply itself was deleted (message.deleted) ...
        self.assertEqual(len(_by_name(received, "message.deleted")), 1)
        # ... and the parent's reply-count chip is updated via the narrow
        # delta event (NOT a full message.updated re-broadcast).
        delta = _by_name(received, "message.reply_count_changed")
        self.assertEqual(len(delta), 1)
        payload = delta[0]["args"][0]
        self.assertEqual(payload["id"], "m-parent")
        self.assertEqual(payload["channelId"], "c-1")
        self.assertEqual(payload["channelKind"], 2)
        self.assertEqual(payload["replyCount"], 3)
        self.assertEqual(payload["correlation_id"], "del-thread")
        # The handler does NOT re-broadcast the full parent row.
        self.assertEqual(len(_by_name(received, "message.updated")), 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_delete_parent_fetch_failure_is_non_fatal(self, mock_msg, mock_connect):
        from socketio_events_v3._helpers import BackendError

        # The DELETE succeeds, but the follow-up parent GET fails. The
        # handler swallows that error (logs a warning) — the delete still
        # acks ok, message.deleted still broadcast, and no reply-count
        # delta is emitted.
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_msg.side_effect = [
            None,  # DELETE succeeds
            BackendError("500: parent fetch broke"),  # GET parent fails
        ]
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.delete",
            {
                "message_id": "m-reply",
                "channel_id": "c-1",
                "channel_kind": 2,
                "parent_id": "m-parent",
                "correlation_id": "del-nf",
            },
            namespace="/v3",
            callback=True,
        )
        # The deletion itself is unaffected by the parent-fetch failure.
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "del-nf")

        received = client.get_received(namespace="/v3")
        self.assertEqual(len(_by_name(received, "message.deleted")), 1)
        self.assertEqual(len(_by_name(received, "message.reply_count_changed")), 0)
        client.disconnect(namespace="/v3")


# ---- message.send (activity fan-out + thread reply-count) ------------------


class TestMessageSend(unittest.TestCase):
    """Send-path branches beyond the happy-path + BACKEND_ERROR already in
    test_socketio_events_v3.py: non-list body validation, the per-recipient
    activity.created fan-out (with the recipient-less skip + internal-key
    strip), and the thread reply_count_changed delta (+ non-fatal parent
    fetch failure)."""

    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_send_non_list_body_validation_failed(self, mock_msg, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.send",
            {"channel_id": "c-1", "body": "not-a-list", "correlation_id": "send-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("body", ack["message"])
        self.assertEqual(ack["correlation_id"], "send-2")
        # No Django call on a validation failure.
        mock_msg.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_send_passes_also_in_channel_only_when_true(self, mock_msg, mock_connect):
        # "Also send to <chat>" on a thread reply (MIP-2486).
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_msg.return_value = {"id": "m-1", "channelKind": 2, "channelId": "c-1"}
        client = v3_connect(self.sio, self.app)
        for sent, forwarded in ((True, True), (False, None), ("true", None), (None, None)):
            mock_msg.reset_mock()
            payload = {"channel_id": "c-1", "body": [{"type": "p"}]}
            if sent is not None:
                payload["also_in_channel"] = sent
            client.emit("message.send", payload, namespace="/v3", callback=True)
            data = mock_msg.call_args_list[0].kwargs["data"]
            self.assertIs(data.get("also_in_channel"), forwarded, sent)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_send_broadcasts_activity_created_and_strips_internal_key(
        self, mock_msg, mock_connect
    ):
        # Connected as u1 (harness default) → joined BOTH user:u1 and
        # channel:2:c-1, so this client observes the channel broadcast and
        # the activity routed to its own user room.
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        # Django returns the created message carrying the internal
        # _v3_activities payload. One activity targets u1 (this client's user
        # room); one has NO recipientUserId and must be skipped.
        mock_msg.return_value = {
            "id": "m-1",
            "channelKind": 2,
            "channelId": "c-1",
            "_v3_activities": [
                {"id": "a-1", "recipientUserId": "u1"},
                {"id": "a-2"},  # no recipientUserId → skipped by the guard
            ],
        }
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.send",
            {"channel_id": "c-1", "body": [{"type": "p"}], "correlation_id": "send-act"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        # The internal key is stripped from BOTH the ack data and the channel
        # broadcast — it's only for the Django→Flask hop.
        self.assertNotIn("_v3_activities", ack["data"])

        received = client.get_received(namespace="/v3")
        created = _by_name(received, "message.created")
        self.assertEqual(len(created), 1)
        self.assertNotIn("_v3_activities", created[0]["args"][0])
        # Exactly one activity.created — the recipient-less activity was skipped.
        activities = _by_name(received, "activity.created")
        self.assertEqual(len(activities), 1)
        act = activities[0]["args"][0]
        self.assertEqual(act["id"], "a-1")
        self.assertEqual(act["correlation_id"], "send-act")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_send_thread_reply_broadcasts_reply_count_changed(self, mock_msg, mock_connect):
        # Sending a thread reply: two Django calls in order —
        #   1) POST create the reply (returns the created message)
        #   2) GET the parent (returns the fresh parent with replyCount)
        # → broadcasts the narrow message.reply_count_changed delta alongside
        # the message.created for the reply. Symmetric to the delete path.
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_msg.side_effect = [
            {"id": "m-reply", "channelKind": 2, "channelId": "c-1"},  # POST create
            {"channelId": "c-1", "channelKind": 2, "replyCount": 5},  # GET parent
        ]
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.send",
            {
                "channel_id": "c-1",
                "body": [{"type": "p"}],
                "parent_id": "m-parent",
                "correlation_id": "send-thread",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])

        received = client.get_received(namespace="/v3")
        self.assertEqual(len(_by_name(received, "message.created")), 1)
        delta = _by_name(received, "message.reply_count_changed")
        self.assertEqual(len(delta), 1)
        payload = delta[0]["args"][0]
        # The delta carries the PARENT's id (not the reply's) + fresh count.
        self.assertEqual(payload["id"], "m-parent")
        self.assertEqual(payload["channelId"], "c-1")
        self.assertEqual(payload["channelKind"], 2)
        self.assertEqual(payload["replyCount"], 5)
        self.assertEqual(payload["correlation_id"], "send-thread")
        # No full parent re-broadcast (the documented anti-clobber choice).
        self.assertEqual(len(_by_name(received, "message.updated")), 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_send_parent_fetch_failure_is_non_fatal(self, mock_msg, mock_connect):
        from socketio_events_v3._helpers import BackendError

        # The reply POST succeeds but the follow-up parent GET fails. The
        # handler swallows it (logs a warning): the send still acks ok, the
        # reply's message.created still broadcasts, and NO reply-count delta
        # is emitted.
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_msg.side_effect = [
            {"id": "m-reply", "channelKind": 2, "channelId": "c-1"},  # POST create
            BackendError("500: parent fetch broke"),  # GET parent fails
        ]
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.send",
            {
                "channel_id": "c-1",
                "body": [{"type": "p"}],
                "parent_id": "m-parent",
                "correlation_id": "send-nf",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "send-nf")
        received = client.get_received(namespace="/v3")
        self.assertEqual(len(_by_name(received, "message.created")), 1)
        self.assertEqual(len(_by_name(received, "message.reply_count_changed")), 0)
        client.disconnect(namespace="/v3")


# ---- task_card.updated -----------------------------------------------------


class TestTaskCardUpdated(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_missing_task_id_validation_failed(self, mock_msg, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "task_card.updated",
            {"body": [{"type": "p"}], "correlation_id": "tc-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("task_id", ack["message"])
        self.assertEqual(ack["correlation_id"], "tc-1")
        mock_msg.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_non_list_body_validation_failed(self, mock_msg, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "task_card.updated",
            {"task_id": 5, "body": "nope", "correlation_id": "tc-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("body", ack["message"])
        mock_msg.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_happy_path_broadcasts_message_updated(self, mock_msg, mock_connect):
        # Member of the PM channel c-1 (kind 3) → joined room channel:3:c-1.
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 3}])
        # The card message the server rewrote + returned — broadcast room is
        # derived from ITS channelKind/channelId.
        mock_msg.return_value = {
            "id": "card-1",
            "channelKind": 3,
            "channelId": "c-1",
            "taskStatus": "WIP",
            "body": [{"type": "heading", "content": [{"type": "text", "text": "New"}]}],
        }
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "task_card.updated",
            {
                "task_id": 42,
                "body": [{"type": "heading"}],
                "body_text": "New",
                "metadata": {"taskId": 42, "taskStatus": "WIP"},
                "correlation_id": "tc-7",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "tc-7")
        self.assertEqual(ack["data"]["id"], "card-1")
        # Proxied to the by-task-id REST endpoint.
        _, kwargs = mock_msg.call_args
        self.assertIn("api/v3/tasks/42/card-message/", kwargs["url"])

        received = client.get_received(namespace="/v3")
        updated = _by_name(received, "message.updated")
        self.assertEqual(len(updated), 1)
        payload = updated[0]["args"][0]
        self.assertEqual(payload["id"], "card-1")
        self.assertEqual(payload["correlation_id"], "tc-7")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_no_card_message_skips_broadcast(self, mock_msg, mock_connect):
        # Django returns the "no card message" sentinel (no `id`): ack ok,
        # but NO broadcast (nothing to sync, and no spurious client error).
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 3}])
        mock_msg.return_value = {"updated": False}
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "task_card.updated",
            {"task_id": 99, "body": [{"type": "p"}], "correlation_id": "tc-8"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertIsNone(ack.get("data"))
        received = client.get_received(namespace="/v3")
        self.assertEqual(len(_by_name(received, "message.updated")), 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_backend_error_skips_broadcast(self, mock_msg, mock_connect):
        # A Django error (e.g. 404 non-member) → BACKEND_ERROR ack, no
        # broadcast.
        from socketio_events_v3._helpers import BackendError

        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 3}])
        mock_msg.side_effect = BackendError("404: Task card message not found.")
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "task_card.updated",
            {"task_id": 7, "body": [{"type": "p"}], "correlation_id": "tc-9"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        received = client.get_received(namespace="/v3")
        self.assertEqual(len(_by_name(received, "message.updated")), 0)
        client.disconnect(namespace="/v3")


if __name__ == "__main__":
    unittest.main()


class InternalKeysNeverBroadcast(unittest.TestCase):
    """No underscore-prefixed key from Django ever reaches a client.

    `_v3_activities` is stripped by name, and there is a test for it.
    This is the generalisation: the NEXT internal key someone adds to
    the Django→Flask hop gets caught here rather than being broadcast to
    every member of the channel until somebody notices.

    The convention is worth defending because of what these keys are.
    `_v3_activities` is per-recipient notification data — who was
    mentioned, and how — so broadcasting it to a channel hands everyone
    else's notifications to everyone in the room. That is a disclosure,
    not a cosmetic leak.
    """

    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_no_underscore_key_survives_into_a_broadcast(self, mock_msg, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_msg.return_value = {
            "id": "m-1",
            "channelKind": 2,
            "channelId": "c-1",
            "_v3_activities": [{"id": "a-1", "recipientUserId": "u1"}],
            # A hypothetical future internal key. Nothing strips this by
            # name, so if it reaches the client the convention is not
            # actually enforced anywhere.
            "_internal_debug": {"secret": "should never ship"},
        }
        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "message.send",
            {"channel_id": "c-1", "body": [{"type": "p"}], "correlation_id": "leak-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])

        received = client.get_received(namespace="/v3")
        created = _by_name(received, "message.created")
        self.assertEqual(len(created), 1)
        payload = created[0]["args"][0]
        leaked = [k for k in payload if k.startswith("_")]
        self.assertEqual(
            leaked,
            [],
            f"internal keys reached the channel broadcast: {leaked}",
        )
        # And the same for the ack, which goes back to the sender.
        self.assertEqual([k for k in ack["data"] if k.startswith("_")], [])
        client.disconnect(namespace="/v3")

"""Tests for the v3 pin/flag SocketIO handlers (`pin_flag_handlers`).

The four events — pin.add / pin.remove / flag.add / flag.remove — are
PER-USER bookmarks. The defining invariant (per the module docstring) is
that their broadcast scope is the `user:<userId>` room ONLY, never the
channel room: every other tab of the same user hears about the change,
but other channel members get nothing.

Because a connected client also sits in its channel rooms, asserting the
broadcast via `get_received` would only prove *delivery to* the user room,
not that the emit was user-*only*. So the scope tests spy the handler's
`emit` directly (the handler did `from flask_socketio import emit`) and
assert the `to=` room, the event name, and the namespace.

Coverage per event:
  1. happy path → ack ok + correct broadcast event name + `user:{id}` room
     + correlation_id echo + ack data shape.
  2. validation failure → VALIDATION_FAILED naming the missing field.
  3. unauth (missing access token) → UNAUTHENTICATED.
  4. BackendError from django_call → BACKEND_ERROR ack (never silent).
  5. server-derived override: `userId` comes from the connection's query
     args, NOT the client payload, so a spoofed `userId` in the payload is
     ignored and the broadcast still targets the connected user's room.
"""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from socketio_events_v3._helpers import BackendError, room_for_user  # noqa: E402
from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect  # noqa: E402


def _no_token_request(user_id="u1"):
    """A stand-in for the handler module's `request` whose Authorization
    header is absent (so the handler's own `if not access_token` guard
    fires) but whose `userId` query arg is still present.

    We pass this via `patch.object(..., new=<obj>)` — supplying an explicit
    `new` avoids `unittest.mock` introspecting the real werkzeug request
    proxy, which would raise "Working outside of request context" at
    patch-entry time.
    """

    class _Headers:
        def get(self, key, default=None):
            return None  # No Authorization header.

    class _Args:
        def get(self, key, default=None):
            return user_id if key == "userId" else default

    return SimpleNamespace(headers=_Headers(), args=_Args())


# ---- pin.add ---------------------------------------------------------------


class TestPinAdd(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_happy_path_ack_and_broadcast(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        # Django returns the server-authoritative Pin row.
        pin_row = {"id": "pin-uuid", "channelId": "c-1", "tsCreated": "2026-05-31T00:00:00Z"}
        mock_call.return_value = pin_row

        client = v3_connect(self.sio, self.app)
        self.assertTrue(client.is_connected("/v3"))

        ack = client.emit(
            "pin.add",
            {"channel_id": "c-1", "correlation_id": "p-1"},
            namespace="/v3",
            callback=True,
        )
        # Ack: ok with the server Pin row echoed as data.
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["data"], pin_row)
        self.assertEqual(ack["correlation_id"], "p-1")

        # Broadcast lands back on this connection (it joined user:u1).
        received = client.get_received(namespace="/v3")
        added = [m for m in received if m["name"] == "pin.added"]
        self.assertEqual(len(added), 1)
        body = added[0]["args"][0]
        self.assertEqual(body["pin"], pin_row)
        self.assertEqual(body["correlation_id"], "p-1")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.emit")
    def test_broadcast_scope_is_user_room_only(self, mock_emit, mock_call, mock_connect):
        # Spy emit to prove the broadcast targets `user:u1` ONLY (not the
        # channel room) and ignores a spoofed userId in the payload.
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_call.return_value = {"id": "pin-uuid"}

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "pin.add",
            {"channel_id": "c-1", "userId": "u2", "correlation_id": "p-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])

        self.assertEqual(mock_emit.call_count, 1)
        args, kwargs = mock_emit.call_args
        self.assertEqual(args[0], "pin.added")
        # Server-derived: userId from the connection query args (u1), not
        # the payload's spoofed u2.
        self.assertEqual(kwargs["to"], room_for_user("u1"))
        self.assertEqual(kwargs["to"], "user:u1")
        self.assertEqual(kwargs["namespace"], "/v3")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_validation_failed_missing_channel_id(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "pin.add",
            {"correlation_id": "p-3"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_id", ack["message"])
        self.assertEqual(ack["correlation_id"], "p-3")
        # No Django call on a validation failure.
        self.assertEqual(mock_call.call_count, 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.emit")
    def test_unauthenticated_when_token_missing(self, mock_emit, mock_call, mock_connect):
        # The connect handler guarantees a token on the connection, so to
        # exercise the handler's own `if not access_token` branch we patch
        # the handler module's `request` so the auth header reads as absent.
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        client = v3_connect(self.sio, self.app)

        with patch.object(
            sys.modules["socketio_events_v3.pin_flag_handlers"],
            "request",
            new=_no_token_request(),
        ):
            ack = client.emit(
                "pin.add",
                {"channel_id": "c-1", "correlation_id": "p-4"},
                namespace="/v3",
                callback=True,
            )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "UNAUTHENTICATED")
        self.assertEqual(ack["correlation_id"], "p-4")
        # No backend call and no broadcast once auth fails.
        self.assertEqual(mock_call.call_count, 0)
        self.assertEqual(mock_emit.call_count, 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.emit")
    def test_backend_error_becomes_backend_error_ack(self, mock_emit, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_call.side_effect = BackendError("500: pin boom")

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "pin.add",
            {"channel_id": "c-1", "correlation_id": "p-5"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("pin boom", ack["message"])
        self.assertEqual(ack["correlation_id"], "p-5")
        # The error short-circuits before the broadcast.
        self.assertEqual(mock_emit.call_count, 0)
        client.disconnect(namespace="/v3")


# ---- pin.remove ------------------------------------------------------------


class TestPinRemove(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_happy_path_ack_has_no_data_and_broadcast_uses_channelId(
        self, mock_call, mock_connect
    ):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_call.return_value = None  # DELETE returns nothing useful.

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "pin.remove",
            {"channel_id": "c-1", "correlation_id": "pr-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        # Remove acks carry no data payload (only ok + correlation_id).
        self.assertNotIn("data", ack)
        self.assertEqual(ack["correlation_id"], "pr-1")

        received = client.get_received(namespace="/v3")
        removed = [m for m in received if m["name"] == "pin.removed"]
        self.assertEqual(len(removed), 1)
        body = removed[0]["args"][0]
        # Broadcast echoes the client channel id under the camelCase key.
        self.assertEqual(body["channelId"], "c-1")
        self.assertEqual(body["correlation_id"], "pr-1")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.emit")
    def test_broadcast_scope_is_user_room_only(self, mock_emit, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_call.return_value = None

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "pin.remove",
            {"channel_id": "c-1", "userId": "u2", "correlation_id": "pr-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(mock_emit.call_count, 1)
        args, kwargs = mock_emit.call_args
        self.assertEqual(args[0], "pin.removed")
        self.assertEqual(kwargs["to"], room_for_user("u1"))
        self.assertEqual(kwargs["namespace"], "/v3")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_validation_failed_missing_channel_id(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "pin.remove",
            {"correlation_id": "pr-3"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_id", ack["message"])
        self.assertEqual(mock_call.call_count, 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.emit")
    def test_unauthenticated_when_token_missing(self, mock_emit, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        client = v3_connect(self.sio, self.app)

        with patch.object(
            sys.modules["socketio_events_v3.pin_flag_handlers"],
            "request",
            new=_no_token_request(),
        ):
            ack = client.emit(
                "pin.remove",
                {"channel_id": "c-1", "correlation_id": "pr-5"},
                namespace="/v3",
                callback=True,
            )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "UNAUTHENTICATED")
        self.assertEqual(ack["correlation_id"], "pr-5")
        self.assertEqual(mock_call.call_count, 0)
        self.assertEqual(mock_emit.call_count, 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_backend_error_becomes_backend_error_ack(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_call.side_effect = BackendError("404: no pin")

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "pin.remove",
            {"channel_id": "c-1", "correlation_id": "pr-4"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("no pin", ack["message"])
        self.assertEqual(ack["correlation_id"], "pr-4")
        client.disconnect(namespace="/v3")


# ---- flag.add --------------------------------------------------------------


class TestFlagAdd(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_happy_path_ack_and_broadcast(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        flag_row = {"id": "flag-uuid", "messageId": "m-1"}
        mock_call.return_value = flag_row

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "flag.add",
            {"message_id": "m-1", "correlation_id": "f-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["data"], flag_row)
        self.assertEqual(ack["correlation_id"], "f-1")

        received = client.get_received(namespace="/v3")
        added = [m for m in received if m["name"] == "flag.added"]
        self.assertEqual(len(added), 1)
        body = added[0]["args"][0]
        self.assertEqual(body["flag"], flag_row)
        self.assertEqual(body["correlation_id"], "f-1")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.emit")
    def test_broadcast_scope_is_user_room_only(self, mock_emit, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_call.return_value = {"id": "flag-uuid"}

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "flag.add",
            {"message_id": "m-1", "userId": "u2", "correlation_id": "f-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(mock_emit.call_count, 1)
        args, kwargs = mock_emit.call_args
        self.assertEqual(args[0], "flag.added")
        self.assertEqual(kwargs["to"], room_for_user("u1"))
        self.assertEqual(kwargs["namespace"], "/v3")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_validation_failed_missing_message_id(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "flag.add",
            {"correlation_id": "f-3"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("message_id", ack["message"])
        self.assertEqual(mock_call.call_count, 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.emit")
    def test_unauthenticated_when_token_missing(self, mock_emit, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        client = v3_connect(self.sio, self.app)

        with patch.object(
            sys.modules["socketio_events_v3.pin_flag_handlers"],
            "request",
            new=_no_token_request(),
        ):
            ack = client.emit(
                "flag.add",
                {"message_id": "m-1", "correlation_id": "f-4"},
                namespace="/v3",
                callback=True,
            )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "UNAUTHENTICATED")
        self.assertEqual(ack["correlation_id"], "f-4")
        self.assertEqual(mock_call.call_count, 0)
        self.assertEqual(mock_emit.call_count, 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_backend_error_becomes_backend_error_ack(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_call.side_effect = BackendError("500: flag boom")

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "flag.add",
            {"message_id": "m-1", "correlation_id": "f-5"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("flag boom", ack["message"])
        self.assertEqual(ack["correlation_id"], "f-5")
        client.disconnect(namespace="/v3")


# ---- flag.remove -----------------------------------------------------------


class TestFlagRemove(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_happy_path_ack_has_no_data_and_broadcast_uses_messageId(
        self, mock_call, mock_connect
    ):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_call.return_value = None

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "flag.remove",
            {"message_id": "m-1", "correlation_id": "fr-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertNotIn("data", ack)
        self.assertEqual(ack["correlation_id"], "fr-1")

        received = client.get_received(namespace="/v3")
        removed = [m for m in received if m["name"] == "flag.removed"]
        self.assertEqual(len(removed), 1)
        body = removed[0]["args"][0]
        self.assertEqual(body["messageId"], "m-1")
        self.assertEqual(body["correlation_id"], "fr-1")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.emit")
    def test_broadcast_scope_is_user_room_only(self, mock_emit, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_call.return_value = None

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "flag.remove",
            {"message_id": "m-1", "userId": "u2", "correlation_id": "fr-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(mock_emit.call_count, 1)
        args, kwargs = mock_emit.call_args
        self.assertEqual(args[0], "flag.removed")
        self.assertEqual(kwargs["to"], room_for_user("u1"))
        self.assertEqual(kwargs["namespace"], "/v3")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_validation_failed_missing_message_id(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "flag.remove",
            {"correlation_id": "fr-3"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("message_id", ack["message"])
        self.assertEqual(mock_call.call_count, 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.emit")
    def test_unauthenticated_when_token_missing(self, mock_emit, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        client = v3_connect(self.sio, self.app)

        with patch.object(
            sys.modules["socketio_events_v3.pin_flag_handlers"],
            "request",
            new=_no_token_request(),
        ):
            ack = client.emit(
                "flag.remove",
                {"message_id": "m-1", "correlation_id": "fr-5"},
                namespace="/v3",
                callback=True,
            )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "UNAUTHENTICATED")
        self.assertEqual(ack["correlation_id"], "fr-5")
        self.assertEqual(mock_call.call_count, 0)
        self.assertEqual(mock_emit.call_count, 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_backend_error_becomes_backend_error_ack(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_call.side_effect = BackendError("404: no flag")

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "flag.remove",
            {"message_id": "m-1", "correlation_id": "fr-4"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("no flag", ack["message"])
        self.assertEqual(ack["correlation_id"], "fr-4")
        client.disconnect(namespace="/v3")


class TestFlagCompleteUncomplete(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_complete_proxies_patch_true_and_broadcasts_completed(
        self, mock_call, mock_connect
    ):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        flag_row = {"id": "flag-uuid", "messageId": "m-1", "completedAt": "2026-07-12T00:00:00Z"}
        mock_call.return_value = flag_row

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "flag.complete",
            {"message_id": "m-1", "correlation_id": "fc-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["data"], flag_row)
        # Proxied PATCH carries {"completed": True}.
        self.assertEqual(mock_call.call_args.kwargs["data"], {"completed": True})
        self.assertIn("m-1", mock_call.call_args.kwargs["url"])

        received = client.get_received(namespace="/v3")
        completed = [m for m in received if m["name"] == "flag.completed"]
        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0]["args"][0]["flag"], flag_row)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_uncomplete_proxies_patch_false_and_broadcasts_uncompleted(
        self, mock_call, mock_connect
    ):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        flag_row = {"id": "flag-uuid", "messageId": "m-1", "completedAt": None}
        mock_call.return_value = flag_row

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "flag.uncomplete",
            {"message_id": "m-1", "correlation_id": "fu-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(mock_call.call_args.kwargs["data"], {"completed": False})

        received = client.get_received(namespace="/v3")
        uncompleted = [m for m in received if m["name"] == "flag.uncompleted"]
        self.assertEqual(len(uncompleted), 1)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.emit")
    def test_complete_broadcast_scope_is_user_room_only(
        self, mock_emit, mock_call, mock_connect
    ):
        mock_connect.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_call.return_value = {"id": "flag-uuid", "completedAt": "2026-07-12T00:00:00Z"}

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "flag.complete",
            {"message_id": "m-1", "correlation_id": "fc-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(mock_emit.call_count, 1)
        args, kwargs = mock_emit.call_args
        self.assertEqual(args[0], "flag.completed")
        self.assertEqual(kwargs["to"], room_for_user("u1"))
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.pin_flag_handlers.django_call")
    def test_validation_failed_missing_message_id(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "flag.complete",
            {"correlation_id": "fc-3"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertEqual(mock_call.call_count, 0)
        client.disconnect(namespace="/v3")


if __name__ == "__main__":
    unittest.main()

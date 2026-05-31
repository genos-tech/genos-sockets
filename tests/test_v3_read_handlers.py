"""Tests for the v3 `read.advance` handler (`read_handlers.py`).

`read.advance` is the read-cursor mutation event. It:

  1. Validates `channel_id` + `last_read_message_id` are both present
     (`VALIDATION_FAILED` otherwise). `thread_root_id` is optional.
  2. Requires a connect-time access token + `userId`
     (`UNAUTHENTICATED` otherwise).
  3. Proxies to `PUT /api/v3/channels/{id}/read_cursor/`.
  4. Broadcasts `read.advanced` ONLY to the user's own room
     (`user:{user_id}`) — never the channel room — because read state
     is per-user cross-tab state, not channel-wide.
  5. Echoes `correlation_id` on the broadcast (server-derived: it
     overrides any `correlation_id` already on the Django cursor).

Patch rule: every handler does `from socketio_events_v3._http import
django_call`, binding the name into its OWN module — so we patch
`socketio_events_v3.read_handlers.django_call` for the read path and
`socketio_events_v3.connect_handlers.django_call` to let the client
connect (and join `user:u1` so the cross-tab broadcast lands back).
"""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect  # noqa: E402


class TestReadAdvance(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    # ---- happy path --------------------------------------------------------

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.read_handlers.django_call")
    def test_happy_path_ack_and_broadcast(self, mock_read_call, mock_connect_call):
        # Member of c-1 at connect → joined `channel:2:c-1` AND `user:u1`.
        mock_connect_call.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        cursor = {"channelId": "c-1", "lastReadMessageId": "m-9", "unreadCount": 0}
        mock_read_call.return_value = cursor

        client = v3_connect(self.sio, self.app)
        self.assertTrue(client.is_connected("/v3"))
        client.get_received(namespace="/v3")  # drain connect-time events

        ack = client.emit(
            "read.advance",
            {
                "channel_id": "c-1",
                "last_read_message_id": "m-9",
                "correlation_id": "read-1",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["data"], cursor)
        self.assertEqual(ack["correlation_id"], "read-1")

        # The broadcast lands back on this same session (it's in `user:u1`).
        received = client.get_received(namespace="/v3")
        advanced = [m for m in received if m["name"] == "read.advanced"]
        self.assertEqual(len(advanced), 1)
        body = advanced[0]["args"][0]
        # Broadcast is the cursor merged with the correlation_id.
        self.assertEqual(body["channelId"], "c-1")
        self.assertEqual(body["lastReadMessageId"], "m-9")
        self.assertEqual(body["correlation_id"], "read-1")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.read_handlers.django_call")
    def test_django_called_with_put_and_thread_root(self, mock_read_call, mock_connect_call):
        mock_connect_call.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_read_call.return_value = {"channelId": "c-1"}

        client = v3_connect(self.sio, self.app)
        client.get_received(namespace="/v3")
        ack = client.emit(
            "read.advance",
            {
                "channel_id": "c-1",
                "last_read_message_id": "m-9",
                "thread_root_id": "t-3",
                "correlation_id": "read-2",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        # PUT to the read_cursor endpoint with the thread root forwarded.
        from socketio_events_v3._http import put

        self.assertEqual(mock_read_call.call_count, 1)
        kwargs = mock_read_call.call_args.kwargs
        self.assertEqual(kwargs["method"], put)
        self.assertEqual(kwargs["url"], "api/v3/channels/c-1/read_cursor/")
        self.assertEqual(
            kwargs["data"],
            {"last_read_message_id": "m-9", "thread_root_id": "t-3"},
        )
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.read_handlers.django_call")
    def test_missing_thread_root_passes_none(self, mock_read_call, mock_connect_call):
        # `thread_root_id` is optional → falsy becomes None in the PUT body.
        mock_connect_call.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_read_call.return_value = {"channelId": "c-1"}

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "read.advance",
            {"channel_id": "c-1", "last_read_message_id": "m-9"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertIsNone(mock_read_call.call_args.kwargs["data"]["thread_root_id"])
        client.disconnect(namespace="/v3")

    # ---- validation --------------------------------------------------------

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.read_handlers.django_call")
    def test_missing_channel_id_validation_failed(self, mock_read_call, mock_connect_call):
        mock_connect_call.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "read.advance",
            {"last_read_message_id": "m-9", "correlation_id": "v-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_id", ack["message"])
        self.assertEqual(ack["correlation_id"], "v-1")
        # No Django proxy call on a validation failure.
        mock_read_call.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.read_handlers.django_call")
    def test_missing_last_read_message_id_validation_failed(
        self, mock_read_call, mock_connect_call
    ):
        mock_connect_call.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "read.advance",
            {"channel_id": "c-1", "correlation_id": "v-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("last_read_message_id", ack["message"])
        self.assertEqual(ack["correlation_id"], "v-2")
        mock_read_call.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.read_handlers.django_call")
    def test_empty_payload_validation_failed_with_generated_corr(
        self, mock_read_call, mock_connect_call
    ):
        mock_connect_call.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)
        ack = client.emit("read.advance", {}, namespace="/v3", callback=True)
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        # No client-supplied correlation_id → one is generated and echoed.
        self.assertIn("correlation_id", ack)
        self.assertTrue(ack["correlation_id"])
        client.disconnect(namespace="/v3")

    # ---- backend error -----------------------------------------------------

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.read_handlers.django_call")
    def test_backend_error_becomes_backend_error_ack(self, mock_read_call, mock_connect_call):
        from socketio_events_v3._helpers import BackendError

        mock_connect_call.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_read_call.side_effect = BackendError("500: read cursor boom")

        client = v3_connect(self.sio, self.app)
        client.get_received(namespace="/v3")
        ack = client.emit(
            "read.advance",
            {
                "channel_id": "c-1",
                "last_read_message_id": "m-9",
                "correlation_id": "be-1",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("boom", ack["message"])
        self.assertEqual(ack["correlation_id"], "be-1")
        # No broadcast on backend failure — half-written state never fans out.
        received = client.get_received(namespace="/v3")
        self.assertEqual([m for m in received if m["name"] == "read.advanced"], [])
        client.disconnect(namespace="/v3")

    # ---- auth gate ---------------------------------------------------------

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.read_handlers.django_call")
    def test_unauthenticated_when_token_missing(self, mock_read_call, mock_connect_call):
        # A live connection always carries the connect-time token + userId,
        # so to exercise the UNAUTHENTICATED branch we replace the module's
        # `request` proxy with one whose Authorization header is absent.
        mock_connect_call.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        client = v3_connect(self.sio, self.app)

        fake_request = MagicMock()
        fake_request.headers.get.return_value = None  # no Authorization
        fake_request.args.get.return_value = "u1"  # userId present
        with patch("socketio_events_v3.read_handlers.request", fake_request):
            ack = client.emit(
                "read.advance",
                {
                    "channel_id": "c-1",
                    "last_read_message_id": "m-9",
                    "correlation_id": "ua-1",
                },
                namespace="/v3",
                callback=True,
            )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "UNAUTHENTICATED")
        self.assertEqual(ack["correlation_id"], "ua-1")
        mock_read_call.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.read_handlers.django_call")
    def test_unauthenticated_when_user_id_missing(self, mock_read_call, mock_connect_call):
        mock_connect_call.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        client = v3_connect(self.sio, self.app)

        fake_request = MagicMock()
        fake_request.headers.get.return_value = "Bearer tok"  # token present
        fake_request.args.get.return_value = None  # no userId
        with patch("socketio_events_v3.read_handlers.request", fake_request):
            ack = client.emit(
                "read.advance",
                {
                    "channel_id": "c-1",
                    "last_read_message_id": "m-9",
                    "correlation_id": "ua-2",
                },
                namespace="/v3",
                callback=True,
            )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "UNAUTHENTICATED")
        self.assertEqual(ack["correlation_id"], "ua-2")
        mock_read_call.assert_not_called()
        client.disconnect(namespace="/v3")

    # ---- broadcast scoping: user room only ---------------------------------

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.read_handlers.django_call")
    def test_broadcast_targets_user_room_only(self, mock_read_call, mock_connect_call):
        # Spy on the handler's emit to assert the broadcast room is
        # `user:u1` and NOT the channel room (`channel:2:c-1`).
        mock_connect_call.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_read_call.return_value = {"channelId": "c-1", "lastReadMessageId": "m-9"}

        client = v3_connect(self.sio, self.app)
        with patch("socketio_events_v3.read_handlers.emit") as mock_emit:
            ack = client.emit(
                "read.advance",
                {
                    "channel_id": "c-1",
                    "last_read_message_id": "m-9",
                    "correlation_id": "scope-1",
                },
                namespace="/v3",
                callback=True,
            )
        self.assertTrue(ack["ok"])
        self.assertEqual(mock_emit.call_count, 1)
        args, kwargs = mock_emit.call_args
        self.assertEqual(args[0], "read.advanced")
        self.assertEqual(kwargs["to"], "user:u1")
        self.assertEqual(kwargs["namespace"], "/v3")
        # Explicitly NOT the channel room.
        self.assertNotEqual(kwargs["to"], "channel:2:c-1")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.read_handlers.django_call")
    def test_other_channel_member_does_not_receive_advanced(
        self, mock_read_call, mock_connect_call
    ):
        # u1 and u2 are both members of c-1, but read.advanced is scoped to
        # `user:u1` — u2 (same channel room) must NOT receive it.
        mock_connect_call.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_read_call.return_value = {"channelId": "c-1", "lastReadMessageId": "m-9"}

        client1 = v3_connect(self.sio, self.app)  # u1
        # u2: token resolves to u2 and userId=u2 so the spoof check passes.
        mock_connect_call.side_effect = connect_dispatch(
            channels=[{"id": "c-1", "kind": 2}], user_id="u2"
        )
        client2 = v3_connect(
            self.sio,
            self.app,
            query="userId=u2&teamId=t1",
            token="Bearer u2-token",
        )
        self.assertTrue(client2.is_connected("/v3"))
        client1.get_received(namespace="/v3")
        client2.get_received(namespace="/v3")

        ack = client1.emit(
            "read.advance",
            {
                "channel_id": "c-1",
                "last_read_message_id": "m-9",
                "correlation_id": "scope-2",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])

        # u1 (own room) receives it; u2 (only channel room) does not.
        own = [m for m in client1.get_received(namespace="/v3") if m["name"] == "read.advanced"]
        other = [
            m for m in client2.get_received(namespace="/v3") if m["name"] == "read.advanced"
        ]
        self.assertEqual(len(own), 1)
        self.assertEqual(len(other), 0)
        client1.disconnect(namespace="/v3")
        client2.disconnect(namespace="/v3")

    # ---- server-derived correlation_id override ----------------------------

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.read_handlers.django_call")
    def test_broadcast_correlation_id_overrides_cursor_value(
        self, mock_read_call, mock_connect_call
    ):
        # If the Django cursor itself carries a stray `correlation_id`, the
        # handler's `{**cursor, "correlation_id": corr}` ordering means the
        # request's corr wins in the broadcast.
        mock_connect_call.side_effect = connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        mock_read_call.return_value = {
            "channelId": "c-1",
            "correlation_id": "stale-from-django",
        }

        client = v3_connect(self.sio, self.app)
        client.get_received(namespace="/v3")
        ack = client.emit(
            "read.advance",
            {
                "channel_id": "c-1",
                "last_read_message_id": "m-9",
                "correlation_id": "override-1",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        advanced = [
            m for m in client.get_received(namespace="/v3") if m["name"] == "read.advanced"
        ]
        self.assertEqual(len(advanced), 1)
        self.assertEqual(advanced[0]["args"][0]["correlation_id"], "override-1")
        client.disconnect(namespace="/v3")


if __name__ == "__main__":
    unittest.main()

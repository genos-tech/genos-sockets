"""Tests for the v3 reaction handlers (`reaction.add` / `reaction.remove`).

These cover the invariants specific to `reaction_handlers.py`:

  1. Happy path: ack ok + correct broadcast event name + room +
     correlation_id echo.
  2. Validation: each of `message_id`, `channel_id`, `channel_kind`,
     `emoji` is required → VALIDATION_FAILED.
  3. Auth: a session whose Authorization header is missing →
     UNAUTHENTICATED.
  4. BackendError from `django_call` → BACKEND_ERROR ack (never silent).
  5. Server-derived `channelId`/`channelKind` OVERRIDE the client-asserted
     values when present, and fall back to the client values when the
     server omits them. The override is observable as the *room* the
     broadcast lands in — a client in the server-derived channel room
     receives the broadcast; the client-asserted channel is ignored.
  6. The internal `_v3_activities` side-channel is stripped from the
     forwarded reaction payload and fanned out to each
     `recipientUserId` as a `user:{id}`-room `activity.created` event.

The connecting client auto-joins `channel:{kind}:{id}` rooms for the
channels passed to `connect_dispatch(channels=...)`, plus its own
`user:{auth_user_id}` room. Broadcasts to those rooms come back via
`client.get_received("/v3")`; broadcasts to rooms the client is NOT in
are asserted by spying the handler module's `emit`.
"""

import unittest
from unittest.mock import patch

from socketio_events_v3._helpers import BackendError
from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect

# Server-derived channel: the client connects as a member of THIS channel,
# so a broadcast routed here is observable via get_received().
SERVER_CHANNEL_ID = "c-server"
SERVER_CHANNEL_KIND = 2
# Client-asserted channel: distinct from the server's (different id AND kind)
# so the override assertions on BOTH channelId and channelKind are
# load-bearing. The client is NOT a member of this one, so a broadcast
# misrouted here would NOT be received.
CLIENT_CHANNEL_ID = "c-client"
CLIENT_CHANNEL_KIND = 3


def _events(client, name):
    received = client.get_received(namespace="/v3")
    return [m for m in received if m["name"] == name]


class ReactionTestBase(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    def _connect_member_of_server_channel(self, mock_connect_call):
        """Connect a client that is a member of the SERVER channel room
        (and its own user room) so server-derived-room broadcasts and
        activity fanout to user:u1 are observable via get_received()."""
        mock_connect_call.side_effect = connect_dispatch(
            channels=[{"id": SERVER_CHANNEL_ID, "kind": SERVER_CHANNEL_KIND}],
            user_id="u1",
        )
        client = v3_connect(self.sio, self.app)
        self.assertTrue(client.is_connected("/v3"))
        # Drain any connect-time received events.
        client.get_received(namespace="/v3")
        return client

    def _connect_member_of_client_channel(self, mock_connect_call):
        """Connect a client that is a member of the CLIENT-asserted channel
        room — used for the fallback test where the server omits channel
        coordinates and the handler should route to the client's values."""
        mock_connect_call.side_effect = connect_dispatch(
            channels=[{"id": CLIENT_CHANNEL_ID, "kind": CLIENT_CHANNEL_KIND}],
            user_id="u1",
        )
        client = v3_connect(self.sio, self.app)
        self.assertTrue(client.is_connected("/v3"))
        client.get_received(namespace="/v3")
        return client


# ---- reaction.add ----------------------------------------------------------


class TestReactionAdd(ReactionTestBase):
    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_happy_path_ack_and_broadcast(self, mock_reaction_call, mock_connect_call):
        client = self._connect_member_of_server_channel(mock_connect_call)
        # Django returns the new reaction row with server-derived channel
        # coordinates that match the room the client is in.
        mock_reaction_call.return_value = {
            "id": "r-1",
            "emoji": "👍",
            "channelId": SERVER_CHANNEL_ID,
            "channelKind": SERVER_CHANNEL_KIND,
        }

        ack = client.emit(
            "reaction.add",
            {
                "message_id": "m-1",
                "channel_id": SERVER_CHANNEL_ID,
                "channel_kind": SERVER_CHANNEL_KIND,
                "emoji": "👍",
                "correlation_id": "add-1",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "add-1")
        # ok_ack carries the (cleaned) reaction row as data; the server
        # popped channelId/channelKind off it before forwarding.
        self.assertEqual(ack["data"]["id"], "r-1")
        self.assertNotIn("channelId", ack["data"])
        self.assertNotIn("channelKind", ack["data"])

        broadcasts = _events(client, "reaction.added")
        self.assertEqual(len(broadcasts), 1)
        payload = broadcasts[0]["args"][0]
        self.assertEqual(payload["messageId"], "m-1")
        self.assertEqual(payload["channelId"], SERVER_CHANNEL_ID)
        self.assertEqual(payload["channelKind"], SERVER_CHANNEL_KIND)
        self.assertEqual(payload["correlation_id"], "add-1")
        self.assertEqual(payload["reaction"]["id"], "r-1")

        # POST to the right REST endpoint with just the emoji in the body.
        _, kwargs = mock_reaction_call.call_args
        self.assertEqual(kwargs["url"], "api/v3/messages/m-1/reactions/")
        self.assertEqual(kwargs["data"], {"emoji": "👍"})
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_correlation_id_auto_generated_and_echoed(self, mock_reaction_call, mock_connect_call):
        client = self._connect_member_of_server_channel(mock_connect_call)
        mock_reaction_call.return_value = {
            "id": "r-2",
            "channelId": SERVER_CHANNEL_ID,
            "channelKind": SERVER_CHANNEL_KIND,
        }
        ack = client.emit(
            "reaction.add",
            {
                "message_id": "m-1",
                "channel_id": SERVER_CHANNEL_ID,
                "channel_kind": SERVER_CHANNEL_KIND,
                "emoji": "🎉",
                # no correlation_id supplied
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertIn("correlation_id", ack)
        self.assertTrue(ack["correlation_id"])
        # The auto-generated id is echoed on the broadcast too.
        broadcasts = _events(client, "reaction.added")
        self.assertEqual(len(broadcasts), 1)
        self.assertEqual(broadcasts[0]["args"][0]["correlation_id"], ack["correlation_id"])
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_server_channel_overrides_client_channel(self, mock_reaction_call, mock_connect_call):
        # Client is a member of SERVER_CHANNEL_ID only. It asserts a DIFFERENT
        # channel in the payload, but Django returns the real (server) channel
        # coordinates. The broadcast must land in the server room (received by
        # this client) and carry the server coordinates — NOT the client's.
        client = self._connect_member_of_server_channel(mock_connect_call)
        mock_reaction_call.return_value = {
            "id": "r-3",
            "channelId": SERVER_CHANNEL_ID,
            "channelKind": SERVER_CHANNEL_KIND,
        }
        ack = client.emit(
            "reaction.add",
            {
                "message_id": "m-1",
                "channel_id": CLIENT_CHANNEL_ID,  # misrouting attempt
                "channel_kind": CLIENT_CHANNEL_KIND,
                "emoji": "👍",
                "correlation_id": "add-3",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        broadcasts = _events(client, "reaction.added")
        # The client received the broadcast → it landed in the server room,
        # not the client-asserted room.
        self.assertEqual(len(broadcasts), 1)
        payload = broadcasts[0]["args"][0]
        self.assertEqual(payload["channelId"], SERVER_CHANNEL_ID)
        self.assertNotEqual(payload["channelId"], CLIENT_CHANNEL_ID)
        self.assertEqual(payload["channelKind"], SERVER_CHANNEL_KIND)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_falls_back_to_client_channel_when_server_omits(
        self, mock_reaction_call, mock_connect_call
    ):
        # Server returns a reaction row WITHOUT channelId/channelKind. The
        # handler must fall back to the client-asserted values, so the
        # broadcast lands in the client-asserted room. The client connects as
        # a member of that very room so it can observe the broadcast.
        client = self._connect_member_of_client_channel(mock_connect_call)
        mock_reaction_call.return_value = {"id": "r-4", "emoji": "👍"}
        ack = client.emit(
            "reaction.add",
            {
                "message_id": "m-1",
                "channel_id": CLIENT_CHANNEL_ID,
                "channel_kind": CLIENT_CHANNEL_KIND,
                "emoji": "👍",
                "correlation_id": "add-4",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        broadcasts = _events(client, "reaction.added")
        self.assertEqual(len(broadcasts), 1)
        payload = broadcasts[0]["args"][0]
        self.assertEqual(payload["channelId"], CLIENT_CHANNEL_ID)
        self.assertEqual(payload["channelKind"], CLIENT_CHANNEL_KIND)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_mixed_server_id_with_kind_fallback(
        self, mock_reaction_call, mock_connect_call
    ):
        # Mixed case: the server supplies channelId but omits channelKind.
        # The server id is used for the room; the absent kind falls back to
        # the client value. (channelKind uses `pop(...)` + `if ... is None`,
        # so only a *missing* server kind triggers the client fallback.)
        client = self._connect_member_of_client_channel(mock_connect_call)
        mock_reaction_call.return_value = {
            "id": "r-5",
            "channelId": CLIENT_CHANNEL_ID,
            # channelKind omitted
        }
        ack = client.emit(
            "reaction.add",
            {
                "message_id": "m-1",
                "channel_id": "ignored-because-server-supplied-id",
                "channel_kind": CLIENT_CHANNEL_KIND,
                "emoji": "👍",
                "correlation_id": "add-5",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        broadcasts = _events(client, "reaction.added")
        self.assertEqual(len(broadcasts), 1)
        payload = broadcasts[0]["args"][0]
        # Server-supplied id wins; kind falls back to the client value.
        self.assertEqual(payload["channelId"], CLIENT_CHANNEL_ID)
        self.assertEqual(payload["channelKind"], CLIENT_CHANNEL_KIND)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_activity_fanout_to_recipient_user_room(self, mock_reaction_call, mock_connect_call):
        # Activities are fanned out to `user:{recipientUserId}` rooms — a
        # cross-user broadcast that does NOT come back via the connecting
        # client's get_received(). Spy the handler module's `emit` to assert
        # the fanout target/room/payload directly.
        client = self._connect_member_of_server_channel(mock_connect_call)
        mock_reaction_call.return_value = {
            "id": "r-6",
            "channelId": SERVER_CHANNEL_ID,
            "channelKind": SERVER_CHANNEL_KIND,
            "_v3_activities": [
                {"id": "act-1", "recipientUserId": "u-recipient", "type": "reaction"},
                {"id": "act-2", "recipientUserId": None},  # skipped (no recipient)
            ],
        }
        with patch("socketio_events_v3.reaction_handlers.emit") as spy_emit:
            ack = client.emit(
                "reaction.add",
                {
                    "message_id": "m-1",
                    "channel_id": SERVER_CHANNEL_ID,
                    "channel_kind": SERVER_CHANNEL_KIND,
                    "emoji": "👍",
                    "correlation_id": "add-6",
                },
                namespace="/v3",
                callback=True,
            )
        self.assertTrue(ack["ok"])
        # _v3_activities must be stripped from the ack data the client gets.
        self.assertNotIn("_v3_activities", ack["data"])

        # Collect the spied emits by event name.
        by_event = {}
        for call in spy_emit.call_args_list:
            args, kwargs = call
            by_event.setdefault(args[0], []).append((args, kwargs))

        # The channel-wide reaction.added broadcast (cleaned reaction payload).
        added = [e for e in client.get_received("/v3") if e["name"] == "reaction.added"]
        self.assertEqual(len(added), 1)
        self.assertNotIn("_v3_activities", added[0]["args"][0]["reaction"])

        # Exactly one activity.created — the recipient-less one is skipped.
        activity_calls = by_event.get("activity.created", [])
        self.assertEqual(len(activity_calls), 1)
        act_args, act_kwargs = activity_calls[0]
        act_payload = act_args[1]
        self.assertEqual(act_payload["id"], "act-1")
        self.assertEqual(act_payload["recipientUserId"], "u-recipient")
        self.assertEqual(act_payload["correlation_id"], "add-6")
        # Routed to the recipient's personal room.
        self.assertEqual(act_kwargs["to"], "user:u-recipient")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_validation_missing_message_id(self, mock_reaction_call, mock_connect_call):
        client = self._connect_member_of_server_channel(mock_connect_call)
        ack = client.emit(
            "reaction.add",
            {
                "channel_id": SERVER_CHANNEL_ID,
                "channel_kind": SERVER_CHANNEL_KIND,
                "emoji": "👍",
                "correlation_id": "v-1",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("message_id", ack["message"])
        self.assertEqual(ack["correlation_id"], "v-1")
        mock_reaction_call.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_validation_missing_channel_id(self, mock_reaction_call, mock_connect_call):
        client = self._connect_member_of_server_channel(mock_connect_call)
        ack = client.emit(
            "reaction.add",
            {
                "message_id": "m-1",
                "channel_kind": SERVER_CHANNEL_KIND,
                "emoji": "👍",
                "correlation_id": "v-2",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_id", ack["message"])
        mock_reaction_call.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_validation_missing_channel_kind(self, mock_reaction_call, mock_connect_call):
        client = self._connect_member_of_server_channel(mock_connect_call)
        # channel_kind absent → None → VALIDATION_FAILED.
        ack = client.emit(
            "reaction.add",
            {
                "message_id": "m-1",
                "channel_id": SERVER_CHANNEL_ID,
                "emoji": "👍",
                "correlation_id": "v-3",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_kind", ack["message"])
        mock_reaction_call.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_validation_missing_emoji(self, mock_reaction_call, mock_connect_call):
        client = self._connect_member_of_server_channel(mock_connect_call)
        ack = client.emit(
            "reaction.add",
            {
                "message_id": "m-1",
                "channel_id": SERVER_CHANNEL_ID,
                "channel_kind": SERVER_CHANNEL_KIND,
                "correlation_id": "v-4",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("emoji", ack["message"])
        mock_reaction_call.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_backend_error_becomes_structured_ack(self, mock_reaction_call, mock_connect_call):
        client = self._connect_member_of_server_channel(mock_connect_call)
        mock_reaction_call.side_effect = BackendError("500: reactions exploded")
        ack = client.emit(
            "reaction.add",
            {
                "message_id": "m-1",
                "channel_id": SERVER_CHANNEL_ID,
                "channel_kind": SERVER_CHANNEL_KIND,
                "emoji": "👍",
                "correlation_id": "be-1",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("reactions exploded", ack["message"])
        self.assertEqual(ack["correlation_id"], "be-1")
        # No broadcast should have gone out.
        self.assertEqual(len(_events(client, "reaction.added")), 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_unauthenticated_when_no_token(self, mock_reaction_call, mock_connect_call):
        # Connect WITHOUT an Authorization header is refused at connect time,
        # so we can't reach the handler's auth check via a normal client.
        # Instead drive the handler directly inside a fake request context
        # with no Authorization header to exercise the UNAUTHENTICATED branch.
        mock_connect_call.side_effect = connect_dispatch(
            channels=[{"id": SERVER_CHANNEL_ID, "kind": SERVER_CHANNEL_KIND}],
            user_id="u1",
        )
        from socketio_events_v3 import reaction_handlers

        captured = {}

        def fake_on(event, namespace=None):
            def deco(fn):
                captured[event] = fn
                return fn

            return deco

        class FakeSocket:
            on = staticmethod(fake_on)

        reaction_handlers.register_reaction_events(FakeSocket, "/v3")
        handler = captured["reaction.add"]

        with self.app.test_request_context("/v3", headers={}):
            ack = handler(
                {
                    "message_id": "m-1",
                    "channel_id": SERVER_CHANNEL_ID,
                    "channel_kind": SERVER_CHANNEL_KIND,
                    "emoji": "👍",
                    "correlation_id": "u-1",
                }
            )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "UNAUTHENTICATED")
        self.assertEqual(ack["correlation_id"], "u-1")
        mock_reaction_call.assert_not_called()


# ---- reaction.remove -------------------------------------------------------


class TestReactionRemove(ReactionTestBase):
    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_happy_path_ack_and_broadcast(self, mock_reaction_call, mock_connect_call):
        client = self._connect_member_of_server_channel(mock_connect_call)
        # DELETE now returns the message's real channel coordinates.
        mock_reaction_call.return_value = {
            "channelId": SERVER_CHANNEL_ID,
            "channelKind": SERVER_CHANNEL_KIND,
        }
        ack = client.emit(
            "reaction.remove",
            {
                "message_id": "m-1",
                "channel_id": SERVER_CHANNEL_ID,
                "channel_kind": SERVER_CHANNEL_KIND,
                "emoji": "👍",
                "correlation_id": "rm-1",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "rm-1")
        # remove acks with no data payload.
        self.assertNotIn("data", ack)

        broadcasts = _events(client, "reaction.removed")
        self.assertEqual(len(broadcasts), 1)
        payload = broadcasts[0]["args"][0]
        self.assertEqual(payload["messageId"], "m-1")
        self.assertEqual(payload["channelId"], SERVER_CHANNEL_ID)
        self.assertEqual(payload["channelKind"], SERVER_CHANNEL_KIND)
        self.assertEqual(payload["emoji"], "👍")
        self.assertEqual(payload["correlation_id"], "rm-1")
        # userId is server-derived from the connect-validated request.args.
        self.assertEqual(payload["userId"], "u1")

        _, kwargs = mock_reaction_call.call_args
        self.assertEqual(kwargs["url"], "api/v3/messages/m-1/reactions/")
        self.assertEqual(kwargs["data"], {"emoji": "👍"})
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_server_channel_overrides_client_channel(self, mock_reaction_call, mock_connect_call):
        # Client member of SERVER channel; asserts CLIENT channel in payload;
        # server returns SERVER channel → broadcast lands in SERVER room.
        client = self._connect_member_of_server_channel(mock_connect_call)
        mock_reaction_call.return_value = {
            "channelId": SERVER_CHANNEL_ID,
            "channelKind": SERVER_CHANNEL_KIND,
        }
        ack = client.emit(
            "reaction.remove",
            {
                "message_id": "m-1",
                "channel_id": CLIENT_CHANNEL_ID,
                "channel_kind": CLIENT_CHANNEL_KIND,
                "emoji": "👍",
                "correlation_id": "rm-2",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        broadcasts = _events(client, "reaction.removed")
        self.assertEqual(len(broadcasts), 1)
        payload = broadcasts[0]["args"][0]
        self.assertEqual(payload["channelId"], SERVER_CHANNEL_ID)
        self.assertNotEqual(payload["channelId"], CLIENT_CHANNEL_ID)
        self.assertEqual(payload["channelKind"], SERVER_CHANNEL_KIND)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_falls_back_to_client_channel_when_server_returns_none(
        self, mock_reaction_call, mock_connect_call
    ):
        # DELETE may return None (204-style); the handler tolerates it and
        # falls back to the client-asserted channel coordinates.
        client = self._connect_member_of_client_channel(mock_connect_call)
        mock_reaction_call.return_value = None
        ack = client.emit(
            "reaction.remove",
            {
                "message_id": "m-1",
                "channel_id": CLIENT_CHANNEL_ID,
                "channel_kind": CLIENT_CHANNEL_KIND,
                "emoji": "👍",
                "correlation_id": "rm-3",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        broadcasts = _events(client, "reaction.removed")
        self.assertEqual(len(broadcasts), 1)
        payload = broadcasts[0]["args"][0]
        self.assertEqual(payload["channelId"], CLIENT_CHANNEL_ID)
        self.assertEqual(payload["channelKind"], CLIENT_CHANNEL_KIND)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_validation_missing_emoji(self, mock_reaction_call, mock_connect_call):
        client = self._connect_member_of_server_channel(mock_connect_call)
        ack = client.emit(
            "reaction.remove",
            {
                "message_id": "m-1",
                "channel_id": SERVER_CHANNEL_ID,
                "channel_kind": SERVER_CHANNEL_KIND,
                "correlation_id": "rv-1",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("emoji", ack["message"])
        mock_reaction_call.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_validation_missing_channel_kind(self, mock_reaction_call, mock_connect_call):
        client = self._connect_member_of_server_channel(mock_connect_call)
        ack = client.emit(
            "reaction.remove",
            {
                "message_id": "m-1",
                "channel_id": SERVER_CHANNEL_ID,
                "emoji": "👍",
                "correlation_id": "rv-2",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_kind", ack["message"])
        mock_reaction_call.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_backend_error_becomes_structured_ack(self, mock_reaction_call, mock_connect_call):
        client = self._connect_member_of_server_channel(mock_connect_call)
        mock_reaction_call.side_effect = BackendError("403: not your reaction")
        ack = client.emit(
            "reaction.remove",
            {
                "message_id": "m-1",
                "channel_id": SERVER_CHANNEL_ID,
                "channel_kind": SERVER_CHANNEL_KIND,
                "emoji": "👍",
                "correlation_id": "rbe-1",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("not your reaction", ack["message"])
        self.assertEqual(ack["correlation_id"], "rbe-1")
        self.assertEqual(len(_events(client, "reaction.removed")), 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.reaction_handlers.django_call")
    def test_unauthenticated_when_no_token(self, mock_reaction_call, mock_connect_call):
        from socketio_events_v3 import reaction_handlers

        captured = {}

        def fake_on(event, namespace=None):
            def deco(fn):
                captured[event] = fn
                return fn

            return deco

        class FakeSocket:
            on = staticmethod(fake_on)

        reaction_handlers.register_reaction_events(FakeSocket, "/v3")
        handler = captured["reaction.remove"]

        with self.app.test_request_context("/v3", headers={}):
            ack = handler(
                {
                    "message_id": "m-1",
                    "channel_id": SERVER_CHANNEL_ID,
                    "channel_kind": SERVER_CHANNEL_KIND,
                    "emoji": "👍",
                    "correlation_id": "ru-1",
                }
            )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "UNAUTHENTICATED")
        self.assertEqual(ack["correlation_id"], "ru-1")
        mock_reaction_call.assert_not_called()


if __name__ == "__main__":
    unittest.main()

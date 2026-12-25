"""Tests for the v3 `channel_handlers` module.

Covers the four channel/membership mutation events:

  channel.create        — POST proxy; per-member `user:{id}` fanout of
                          `channel.created`; creator's session auto-joins
                          the new channel room; an unexpected POST/detail
                          shape becomes BACKEND_ERROR (never silent ok).
  channel.update        — PATCH proxy; whitelist filter to
                          title/profile_image_url/is_private/owner_user_id;
                          `channel.updated` broadcast to the channel room
                          (room derived from the *payload* kind, not the
                          returned channel).
  channel.member.add    — POST proxy; `channel.member_added` to the channel
                          room (existing members) + `channel.created` to each
                          newly added user's `user:{id}` room; missing channel
                          on the follow-up GET → BACKEND_ERROR.
  channel.join          — self-join a public GM; single POST to /join/ then
                          `channel.member_added` (channel room) + `channel.
                          created` (joiner's `user:{id}` room) + the joiner's
                          session auto-joins the channel room.
  channel.member.remove — DELETE proxy; dual `channel.member_removed`
                          broadcast to both the channel room and the removed
                          user's `user:{id}` room.

Patch rule: each handler binds `django_call` into the
`channel_handlers` module namespace via `from socketio_events_v3._http
import django_call`, so we patch `socketio_events_v3.channel_handlers
.django_call`. To let a client connect we also patch
`socketio_events_v3.connect_handlers.django_call` with a
`connect_dispatch(...)` side effect. `emit` and `join_room` are likewise
imported into the handler module (`from flask_socketio import ...`), so we
spy them at `socketio_events_v3.channel_handlers.{emit,join_room}` when we
need to assert cross-room fanout the connecting client isn't in.

The UNAUTHENTICATED branch in each handler reads the *same* Authorization
header as the handshake; connect already refuses a tokenless socket, so a
connected client's handler can never see a missing token. That branch is
defense-in-depth shadowed by connect and is intentionally not exercised
here (it's unreachable through the test harness).
"""

import unittest
from unittest.mock import patch

from socketio_events_v3._helpers import BackendError
from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect

# The connecting client is u1, a member of channel c-1 (kind 2). Passing it
# to connect_dispatch makes the client join `channel:2:c-1` and `user:u1` at
# connect time, so broadcasts to those rooms land in get_received.
CONNECT_CHANNELS = [{"id": "c-1", "kind": 2}]


def _find(received, name):
    return [m for m in received if m["name"] == name]


class ChannelCreateTests(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.channel_handlers.join_room")
    @patch("socketio_events_v3.channel_handlers.emit")
    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_happy_path_fanout_and_autojoin(self, mock_call, mock_connect, mock_emit, mock_join):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        # Both the POST (reads "channel") and the GET detail (reads "members")
        # route through this one mock; each call reads a different key.
        mock_call.return_value = {
            "channel": {"id": "c-9", "kind": 4},
            "members": [{"userId": "u1"}, {"userId": "u2"}, {"userId": "u3"}],
        }
        client = v3_connect(self.sio, self.app)
        self.assertTrue(client.is_connected("/v3"))

        ack = client.emit(
            "channel.create",
            {"kind": 4, "team_id": "t1", "correlation_id": "cc-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "cc-1")
        self.assertEqual(ack["data"], {"id": "c-9", "kind": 4})

        # One `channel.created` per member, each to that member's user room,
        # each carrying the server-set correlation_id.
        created = [
            c for c in mock_emit.call_args_list if c.args and c.args[0] == "channel.created"
        ]
        self.assertEqual(len(created), 3)
        rooms = {c.kwargs["to"] for c in created}
        self.assertEqual(rooms, {"user:u1", "user:u2", "user:u3"})
        for c in created:
            self.assertEqual(c.args[1]["correlation_id"], "cc-1")
            # The full channel dict is carried in the notification.
            self.assertEqual(c.args[1]["id"], "c-9")

        # Creator's session auto-joins the new channel room.
        mock_join.assert_called_once_with("channel:4:c-9")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_create_tells_genos_api_it_announces_the_chat_itself(self, mock_call, mock_connect):
        """MIP-1719: genos-api announces a chat made by any other caller, so this handler's
        create (which broadcasts `channel.created` itself) must say so, or it would be
        announced twice. Only the create POST carries it."""
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.return_value = {"channel": {"id": "c-9", "kind": 2}, "members": []}
        client = v3_connect(self.sio, self.app)

        client.emit(
            "channel.create",
            {"kind": 2, "team_id": "t1", "title": "Squad", "correlation_id": "cc-3"},
            namespace="/v3",
            callback=True,
        )
        post_call = mock_call.call_args_list[0]
        self.assertEqual(post_call.kwargs["url"], "api/v3/channels/")
        self.assertEqual(post_call.kwargs["extra_headers"], {"X-Genos-Relay": "sockets"})
        for later in mock_call.call_args_list[1:]:
            self.assertNotIn("extra_headers", later.kwargs)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_create_passes_payload_through_minus_correlation_id(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.return_value = {"channel": {"id": "c-9", "kind": 2}, "members": []}
        client = v3_connect(self.sio, self.app)

        client.emit(
            "channel.create",
            {
                "kind": 2,
                "team_id": "t1",
                "title": "Squad",
                "member_user_ids": ["u2"],
                "correlation_id": "cc-2",
            },
            namespace="/v3",
            callback=True,
        )
        # The POST is the first django_call; its body strips correlation_id
        # but passes every other field straight through (no validation).
        post_call = mock_call.call_args_list[0]
        self.assertEqual(post_call.kwargs["url"], "api/v3/channels/")
        body = post_call.kwargs["data"]
        self.assertNotIn("correlation_id", body)
        self.assertEqual(body["kind"], 2)
        self.assertEqual(body["team_id"], "t1")
        self.assertEqual(body["title"], "Squad")
        self.assertEqual(body["member_user_ids"], ["u2"])
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_post_missing_channel_key_is_backend_error(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        # POST returns a dict with no "channel" key → explicit err_ack.
        mock_call.return_value = {"unexpected": True}
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.create",
            {"kind": 2, "team_id": "t1", "correlation_id": "cc-3"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("unexpected shape", ack["message"])
        self.assertEqual(ack["correlation_id"], "cc-3")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_post_non_dict_result_is_backend_error(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        # Non-dict result → `isinstance(result, dict)` False → channel None.
        mock_call.return_value = None
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.create",
            {"kind": 2, "team_id": "t1", "correlation_id": "cc-4"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("unexpected shape", ack["message"])
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_django_raised_backend_error(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        # A raised BackendError is caught by with_ack — a *different* path than
        # the explicit "unexpected shape" err_ack, so the message differs.
        mock_call.side_effect = BackendError("500: create boom")
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.create",
            {"kind": 2, "team_id": "t1", "correlation_id": "cc-5"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("create boom", ack["message"])
        self.assertNotIn("unexpected shape", ack["message"])
        self.assertEqual(ack["correlation_id"], "cc-5")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_correlation_id_auto_generated_when_omitted(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.return_value = {"channel": {"id": "c-9", "kind": 2}, "members": []}
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.create",
            {"kind": 2, "team_id": "t1"},  # no correlation_id
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        # A uuid4 hex is generated and echoed — don't assert a specific value.
        self.assertIn("correlation_id", ack)
        self.assertTrue(ack["correlation_id"])
        client.disconnect(namespace="/v3")


class ChannelUpdateTests(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_happy_path_broadcast_to_channel_room(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.return_value = {"channel": {"id": "c-1", "kind": 2, "title": "New"}}
        # Connecting client is in `channel:2:c-1`, so the broadcast lands in
        # get_received without needing an emit spy.
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.update",
            {
                "channel_id": "c-1",
                "channel_kind": 2,
                "title": "New",
                "correlation_id": "cu-1",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "cu-1")
        self.assertEqual(ack["data"], {"id": "c-1", "kind": 2, "title": "New"})

        received = client.get_received(namespace="/v3")
        updated = _find(received, "channel.updated")
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0]["args"][0]["correlation_id"], "cu-1")
        self.assertEqual(updated[0]["args"][0]["title"], "New")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.channel_handlers.emit")
    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_broadcast_room_derived_from_payload_kind(self, mock_call, mock_connect, mock_emit):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        # Returned channel has kind 2, but the room must come from the
        # *payload* channel_kind (here 4) — verify via emit spy.
        mock_call.return_value = {"channel": {"id": "c-1", "kind": 2}}
        client = v3_connect(self.sio, self.app)

        client.emit(
            "channel.update",
            {"channel_id": "c-1", "channel_kind": 4, "title": "X", "correlation_id": "cu-2"},
            namespace="/v3",
            callback=True,
        )
        updated = [
            c for c in mock_emit.call_args_list if c.args and c.args[0] == "channel.updated"
        ]
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0].kwargs["to"], "channel:4:c-1")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_whitelist_filters_patch_body(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.return_value = {"channel": {"id": "c-1", "kind": 2}}
        client = v3_connect(self.sio, self.app)

        client.emit(
            "channel.update",
            {
                "channel_id": "c-1",
                "channel_kind": 2,
                "title": "T",
                "description": "A topic",
                "profile_image_url": "http://img",
                "is_private": True,
                "is_hidden": True,
                "owner_user_id": "u2",
                # Junk + routing fields that must NOT reach the PATCH body.
                "evil": "drop me",
                "created_at": "nope",
                "correlation_id": "cu-3",
            },
            namespace="/v3",
            callback=True,
        )
        patch_call = mock_call.call_args_list[0]
        self.assertEqual(patch_call.kwargs["url"], "api/v3/channels/c-1/")
        self.assertEqual(
            patch_call.kwargs["data"],
            {
                "title": "T",
                "description": "A topic",
                "profile_image_url": "http://img",
                "is_private": True,
                "is_hidden": True,
                "owner_user_id": "u2",
            },
        )
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_whitelist_omits_absent_fields(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.return_value = {"channel": {"id": "c-1", "kind": 2}}
        client = v3_connect(self.sio, self.app)

        # Only title is provided of the whitelisted set → body holds only it.
        client.emit(
            "channel.update",
            {"channel_id": "c-1", "channel_kind": 2, "title": "Only", "correlation_id": "cu-4"},
            namespace="/v3",
            callback=True,
        )
        patch_call = mock_call.call_args_list[0]
        self.assertEqual(patch_call.kwargs["data"], {"title": "Only"})
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_missing_channel_id_validation_failed(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.update",
            {"channel_kind": 2, "title": "X", "correlation_id": "cu-5"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_id", ack["message"])
        self.assertEqual(ack["correlation_id"], "cu-5")
        # No Django call when validation fails.
        mock_call.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_missing_channel_kind_validation_failed(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.update",
            {"channel_id": "c-1", "title": "X", "correlation_id": "cu-6"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_channel_kind_zero_is_valid(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.return_value = {"channel": {"id": "c-1", "kind": 0}}
        client = v3_connect(self.sio, self.app)

        # `channel_kind is None` is the guard, so 0 passes validation.
        ack = client.emit(
            "channel.update",
            {"channel_id": "c-1", "channel_kind": 0, "title": "X", "correlation_id": "cu-7"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_unexpected_shape_is_backend_error(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.return_value = {"no_channel_key": True}
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.update",
            {"channel_id": "c-1", "channel_kind": 2, "title": "X", "correlation_id": "cu-8"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("unexpected shape", ack["message"])
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_raised_backend_error(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.side_effect = BackendError("403: not the owner")
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.update",
            {"channel_id": "c-1", "channel_kind": 2, "title": "X", "correlation_id": "cu-9"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("not the owner", ack["message"])
        client.disconnect(namespace="/v3")


class ChannelMemberAddTests(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.channel_handlers.emit")
    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_happy_path_dual_fanout(self, mock_call, mock_connect, mock_emit):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        # POST reads "members"; GET detail reads "channel" — both off one dict.
        mock_call.return_value = {
            "members": [{"userId": "u2"}, {"userId": "u3"}],
            "channel": {
                "id": "c-1",
                "kind": 2,
                "latestMessage": {"bodyText": "as the adder reads it"},
                "unreadCount": 4,
            },
        }
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.member.add",
            {"channel_id": "c-1", "user_ids": ["u2", "u3"], "correlation_id": "ma-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "ma-1")
        self.assertEqual(ack["data"], {"members": [{"userId": "u2"}, {"userId": "u3"}]})

        # Existing-member roster refresh: one member_added per added member,
        # all to the channel room (kind from detail, id from payload).
        added = [
            c for c in mock_emit.call_args_list if c.args and c.args[0] == "channel.member_added"
        ]
        self.assertEqual(len(added), 2)
        for c in added:
            self.assertEqual(c.kwargs["to"], "channel:2:c-1")
            self.assertEqual(c.args[1]["channelId"], "c-1")
            self.assertEqual(c.args[1]["channelKind"], 2)
            self.assertEqual(c.args[1]["correlation_id"], "ma-1")
        member_payloads = {c.args[1]["member"]["userId"] for c in added}
        self.assertEqual(member_payloads, {"u2", "u3"})

        # Each newly added user gets channel.created on their user room.
        created = [
            c for c in mock_emit.call_args_list if c.args and c.args[0] == "channel.created"
        ]
        self.assertEqual(len(created), 2)
        self.assertEqual({c.kwargs["to"] for c in created}, {"user:u2", "user:u3"})
        for c in created:
            self.assertEqual(c.args[1]["id"], "c-1")
            self.assertEqual(c.args[1]["correlation_id"], "ma-1")
            self.assertIsNone(c.args[1]["latestMessage"])
            self.assertEqual(c.args[1]["unreadCount"], 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_add_tells_genos_api_it_announces_each_added_person_itself(
        self, mock_call, mock_connect
    ):
        """MIP-1722: genos-api announces an add made by any other caller, so this handler's add
        (which sends `channel.created` to each added person itself) must say so, or they would be
        told twice. Only the add POST carries it, not the detail GET."""
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.return_value = {
            "members": [{"userId": "u2"}],
            "channel": {"id": "c-1", "kind": 2},
        }
        client = v3_connect(self.sio, self.app)

        client.emit(
            "channel.member.add",
            {"channel_id": "c-1", "user_ids": ["u2"], "correlation_id": "ma-3"},
            namespace="/v3",
            callback=True,
        )
        post_call = mock_call.call_args_list[0]
        self.assertEqual(post_call.kwargs["url"], "api/v3/channels/c-1/members/")
        self.assertEqual(post_call.kwargs["extra_headers"], {"X-Genos-Relay": "sockets"})
        for later in mock_call.call_args_list[1:]:
            self.assertNotIn("extra_headers", later.kwargs)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_post_forwards_only_user_ids(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.return_value = {
            "members": [{"userId": "u2"}],
            "channel": {"id": "c-1", "kind": 2},
        }
        client = v3_connect(self.sio, self.app)

        client.emit(
            "channel.member.add",
            {"channel_id": "c-1", "user_ids": ["u2"], "correlation_id": "ma-2"},
            namespace="/v3",
            callback=True,
        )
        post_call = mock_call.call_args_list[0]
        self.assertEqual(post_call.kwargs["url"], "api/v3/channels/c-1/members/")
        self.assertEqual(post_call.kwargs["data"], {"user_ids": ["u2"]})
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_empty_user_ids_validation_failed(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.member.add",
            {"channel_id": "c-1", "user_ids": [], "correlation_id": "ma-3"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("user_ids", ack["message"])
        mock_call.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_missing_channel_id_validation_failed(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.member.add",
            {"user_ids": ["u2"], "correlation_id": "ma-4"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_id", ack["message"])
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_non_list_user_ids_validation_failed(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.member.add",
            {"channel_id": "c-1", "user_ids": "u2", "correlation_id": "ma-5"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_detail_missing_channel_is_backend_error(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        # POST ok (members present), but the follow-up GET detail lacks
        # "channel" → BACKEND_ERROR "Could not fetch channel detail".
        mock_call.side_effect = [
            {"members": [{"userId": "u2"}]},
            {"no_channel": True},
        ]
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.member.add",
            {"channel_id": "c-1", "user_ids": ["u2"], "correlation_id": "ma-6"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("Could not fetch channel detail", ack["message"])
        self.assertEqual(ack["correlation_id"], "ma-6")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_post_raised_backend_error(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.side_effect = BackendError("500: add boom")
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.member.add",
            {"channel_id": "c-1", "user_ids": ["u2"], "correlation_id": "ma-7"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("add boom", ack["message"])
        client.disconnect(namespace="/v3")


class ChannelMemberRemoveTests(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.channel_handlers.emit")
    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_happy_path_dual_broadcast(self, mock_call, mock_connect, mock_emit):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.return_value = None  # DELETE return value is ignored.
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.member.remove",
            {
                "channel_id": "c-1",
                "channel_kind": 2,
                "user_id": "u5",
                "correlation_id": "mr-1",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "mr-1")
        # No data on a remove ack.
        self.assertNotIn("data", ack)

        # DELETE hit the right URL.
        delete_call = mock_call.call_args_list[0]
        self.assertEqual(delete_call.kwargs["url"], "api/v3/channels/c-1/members/u5/")

        removed = [
            c for c in mock_emit.call_args_list if c.args and c.args[0] == "channel.member_removed"
        ]
        self.assertEqual(len(removed), 2)
        rooms = {c.kwargs["to"] for c in removed}
        self.assertEqual(rooms, {"channel:2:c-1", "user:u5"})
        # Identical payload to both rooms.
        for c in removed:
            p = c.args[1]
            self.assertEqual(p["channelId"], "c-1")
            self.assertEqual(p["channelKind"], 2)
            self.assertEqual(p["userId"], "u5")
            self.assertEqual(p["correlation_id"], "mr-1")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_missing_user_id_validation_failed(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.member.remove",
            {"channel_id": "c-1", "channel_kind": 2, "correlation_id": "mr-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("user_id", ack["message"])
        mock_call.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_missing_channel_kind_validation_failed(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.member.remove",
            {"channel_id": "c-1", "user_id": "u5", "correlation_id": "mr-3"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_channel_kind_zero_is_valid(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.return_value = None
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.member.remove",
            {"channel_id": "c-1", "channel_kind": 0, "user_id": "u5", "correlation_id": "mr-4"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_raised_backend_error(self, mock_call, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.side_effect = BackendError("404: not a member")
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.member.remove",
            {"channel_id": "c-1", "channel_kind": 2, "user_id": "u5", "correlation_id": "mr-5"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("not a member", ack["message"])
        self.assertEqual(ack["correlation_id"], "mr-5")
        client.disconnect(namespace="/v3")


class ChannelJoinTests(unittest.TestCase):
    """channel.join — self-join a public GM. One POST to /join/ (returns
    {channel, member}); then `channel.member_added` to the channel room
    (existing members), `channel.created` to the joiner's `user:{id}` room,
    and the joiner's session auto-joins the channel room."""

    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.channel_handlers.join_room")
    @patch("socketio_events_v3.channel_handlers.emit")
    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_happy_path_fanout_and_autojoin(self, mock_call, mock_connect, mock_emit, mock_join):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        # The single POST to /join/ returns the channel + the joiner's row.
        mock_call.return_value = {
            "channel": {"id": "c-1", "kind": 2},
            "member": {"userId": "u1"},
        }
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.join",
            {"channel_id": "c-1", "correlation_id": "jn-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "jn-1")
        self.assertEqual(
            ack["data"],
            {"channel": {"id": "c-1", "kind": 2}, "member": {"userId": "u1"}},
        )

        # POST goes to the join route with an empty body (no client-supplied
        # user id — the server joins request.user).
        post_call = mock_call.call_args_list[0]
        self.assertEqual(post_call.kwargs["url"], "api/v3/channels/c-1/join/")
        self.assertEqual(post_call.kwargs["data"], {})

        # Existing members: one member_added to the channel room.
        added = [
            c for c in mock_emit.call_args_list if c.args and c.args[0] == "channel.member_added"
        ]
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0].kwargs["to"], "channel:2:c-1")
        self.assertEqual(added[0].args[1]["channelId"], "c-1")
        self.assertEqual(added[0].args[1]["channelKind"], 2)
        self.assertEqual(added[0].args[1]["member"]["userId"], "u1")
        self.assertEqual(added[0].args[1]["correlation_id"], "jn-1")

        # Joiner: channel.created on their user room.
        created = [
            c for c in mock_emit.call_args_list if c.args and c.args[0] == "channel.created"
        ]
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].kwargs["to"], "user:u1")
        self.assertEqual(created[0].args[1]["id"], "c-1")
        self.assertEqual(created[0].args[1]["correlation_id"], "jn-1")

        # Joiner's session auto-joins the channel room.
        mock_join.assert_called_once_with("channel:2:c-1")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.channel_handlers.join_room")
    @patch("socketio_events_v3.channel_handlers.emit")
    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_join_tells_genos_api_it_announces_the_joiner_itself(
        self, mock_call, mock_connect, mock_emit, mock_join
    ):
        """MIP-1722: the join POST carries the relay marker, so genos-api does not announce the
        joiner a second time (this handler sends `channel.created` to their user room)."""
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        mock_call.return_value = {
            "channel": {"id": "c-1", "kind": 2},
            "member": {"userId": "u1"},
        }
        client = v3_connect(self.sio, self.app)

        client.emit(
            "channel.join",
            {"channel_id": "c-1", "correlation_id": "jn-3"},
            namespace="/v3",
            callback=True,
        )
        self.assertEqual(len(mock_call.call_args_list), 1)
        post_call = mock_call.call_args_list[0]
        self.assertEqual(post_call.kwargs["url"], "api/v3/channels/c-1/join/")
        self.assertEqual(post_call.kwargs["extra_headers"], {"X-Genos-Relay": "sockets"})
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.channel_handlers.join_room")
    @patch("socketio_events_v3.channel_handlers.emit")
    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_missing_channel_id_validation_failed(
        self, mock_call, mock_connect, mock_emit, mock_join
    ):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.join",
            {"correlation_id": "jn-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_id", ack["message"])
        mock_call.assert_not_called()
        mock_join.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.channel_handlers.join_room")
    @patch("socketio_events_v3.channel_handlers.emit")
    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.channel_handlers.django_call")
    def test_unexpected_shape_backend_error(self, mock_call, mock_connect, mock_emit, mock_join):
        mock_connect.side_effect = connect_dispatch(channels=CONNECT_CHANNELS)
        # Missing "member" key → BACKEND_ERROR, and we never fan out / join.
        mock_call.return_value = {"channel": {"id": "c-1", "kind": 2}}
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.join",
            {"channel_id": "c-1", "correlation_id": "jn-3"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("unexpected shape", ack["message"])
        mock_join.assert_not_called()
        created = [
            c for c in mock_emit.call_args_list if c.args and c.args[0] == "channel.created"
        ]
        self.assertEqual(len(created), 0)
        client.disconnect(namespace="/v3")


if __name__ == "__main__":
    unittest.main()

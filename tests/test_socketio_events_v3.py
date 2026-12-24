"""Tests for the v3 SocketIO namespace.

Coverage targets the structural invariants from the rewrite plan:
  1. Every client→server emit returns a well-formed ack envelope
     ({ok, code?, message?, data?, correlation_id?}). Silent failures
     are structurally impossible.
  2. `correlation_id` is echoed on every broadcast derived from a
     client emit, so a single message's lifecycle is grep-able.
  3. Broadcasts target the right room (`channel:{kind}:{id}`,
     `user:{user_id}`, `team:{team_id}`).
  4. Validation rejects malformed payloads with `VALIDATION_FAILED`.
  5. Missing auth returns `UNAUTHENTICATED`.
  6. `BackendError` from the Django HTTP shim becomes
     `BACKEND_ERROR` — never a silent success.
  7. Reconnect with `?since=<ts>` triggers a `resync.batch` per channel
     when there is data to replay.

These tests run independently from the legacy `/` namespace tests in
`test_socketio_events.py` so a regression in either side fails its own
suite first.
"""

import os
import sys
import unittest
from unittest.mock import Mock, patch

from flask import Flask
from flask_socketio import SocketIO

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ---- Test harness ----------------------------------------------------------


def _create_test_app():
    """Build a minimal Flask + SocketIO app with the v3 namespace
    registered. Mirrors the legacy test harness in
    `test_socketio_events.py:_create_test_app`."""
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")
    from socketio_events_v3 import register_v3_events

    register_v3_events(sio)
    return app, sio


def _v3_connect(sio, app, query="userId=u1&teamId=t1", token="Bearer tok"):
    """Open a v3 namespace client connection. Returns the test client.
    The default mocks `django_call` so the connect handler's channel-list
    fetch returns an empty list — most tests don't need to model the
    connect's channel auto-join."""
    return sio.test_client(
        app,
        namespace="/v3",
        query_string=query,
        headers={"Authorization": token} if token else None,
    )


def _connect_dispatch(
    *,
    channels=None,
    user_id="u1",
    team_ids=("t1",),
    messages_by_channel=None,
    threads_by_channel=None,
):
    """Build a `django_call` side_effect for the v3 connect handler that
    dispatches by URL instead of call order.

    The connect handler now makes up to three Django calls — `user/me`
    (token→identity), `getMyTeams` (team-membership gate), and the
    channel-list fetch — plus per-channel delta fetches when `?since=`
    is present. Keying the mock on the request URL keeps each test
    independent of the exact call count/order.

    `messages_by_channel` / `threads_by_channel` map a channel id to the
    delta envelope (or a `BackendError` instance to simulate a failure)
    for the reconnect-replay tests.
    """
    channels = channels or []
    messages_by_channel = messages_by_channel or {}
    threads_by_channel = threads_by_channel or {}
    _empty_delta = {"server_time": "2026-05-29T10:00:00Z", "data": {"messages": [], "deletes": []}}

    def _call(access_token=None, method=None, url=None, data=None, queries=None):
        u = url or ""
        if "user/me" in u:
            return {"id": user_id}
        if "getMyTeams" in u:
            return [{"teamId": t} for t in team_ids]
        if "/messages/" in u or "/threads/" in u:
            cid = u.split("/channels/")[1].split("/")[0]
            table = messages_by_channel if "/messages/" in u else threads_by_channel
            val = table.get(cid, _empty_delta)
            if isinstance(val, Exception):
                raise val
            return val
        # Channel-list fetch (`api/v3/channels/`).
        return {"channels": channels}

    return _call


def _last_ack(client):
    """Pull the last ack callback's payload from the test client.

    Flask-SocketIO's test client returns acks via `emit(..., callback=...)`,
    but the test client's `emit(..., callback=True)` collects them via
    `get_received()`. We use `client.emit(name, payload, namespace='/v3',
    callback=True)` and then pull the ack from `client.get_received()` —
    they come back as `{'name': 'callback', 'args': [ack_dict]}`.
    """
    received = client.get_received(namespace="/v3")
    callbacks = [m for m in received if m.get("name") == "callback"]
    return callbacks[-1]["args"][0] if callbacks else None


# ---- Ack envelope structure ------------------------------------------------


class TestAckEnvelope(unittest.TestCase):
    """Every handler must return a {ok, ...} dict — never None, never raise."""

    def setUp(self):
        self.app, self.sio = _create_test_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_validation_failed_returns_structured_err(self, mock_call):
        # connect: empty channel list so we skip the auto-resync path.
        mock_call.side_effect = _connect_dispatch(channels=[])
        client = _v3_connect(self.sio, self.app)
        self.assertTrue(client.is_connected("/v3"))

        # Subscribe without channel_id → VALIDATION_FAILED.
        ack = client.emit(
            "channel.subscribe",
            {"correlation_id": "abc-123"},
            namespace="/v3",
            callback=True,
        )
        self.assertIsInstance(ack, dict)
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertEqual(ack["correlation_id"], "abc-123")
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_correlation_id_auto_generated_when_omitted(self, mock_msg_call, mock_connect_call):
        mock_connect_call.side_effect = _connect_dispatch(channels=[])
        client = _v3_connect(self.sio, self.app)
        # message.send without channel_id → VALIDATION_FAILED.
        ack = client.emit(
            "message.send",
            {"body": [{"type": "p"}]},  # missing channel_id
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        # Even without a client-supplied correlation_id, one is auto-
        # generated and echoed back so the FE can track the failure.
        self.assertIn("correlation_id", ack)
        self.assertTrue(ack["correlation_id"])  # truthy
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_backend_error_becomes_structured_ack(self, mock_msg_call, mock_connect_call):
        from socketio_events_v3._helpers import BackendError

        mock_connect_call.side_effect = _connect_dispatch(channels=[])
        # Django barfs on the message POST → BackendError → BACKEND_ERROR ack.
        mock_msg_call.side_effect = BackendError("500: boom")

        client = _v3_connect(self.sio, self.app)
        ack = client.emit(
            "message.send",
            {
                "channel_id": "c-1",
                "body": [{"type": "p"}],
                "correlation_id": "send-1",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("boom", ack["message"])
        self.assertEqual(ack["correlation_id"], "send-1")
        # No HTTP answer to speak of here, so nothing is said about who refused.
        self.assertNotIn("api_refusal", ack)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3._http._session")
    def test_a_refused_send_says_whether_the_api_wrote_it(self, mock_session, mock_connect_call):
        mock_connect_call.side_effect = _connect_dispatch(channels=[])
        client = _v3_connect(self.sio, self.app)

        for body, api_refusal in (
            ({"detail": "Channel not found."}, True),
            ({"message": "Application not found"}, False),
        ):
            with self.subTest(body=body):
                mock_session.request.return_value = Mock(
                    ok=False, status_code=404, **{"json.return_value": body}
                )
                ack = client.emit(
                    "message.send",
                    {"channel_id": "c-1", "body": [{"type": "p"}]},
                    namespace="/v3",
                    callback=True,
                )
                self.assertEqual(ack["code"], "BACKEND_ERROR")
                self.assertTrue(ack["message"].startswith("404: "))
                self.assertIs(ack["api_refusal"], api_refusal)
        client.disconnect(namespace="/v3")


# ---- Correlation echo on broadcast -----------------------------------------


class TestCorrelationIdEcho(unittest.TestCase):
    """`correlation_id` from a client emit must echo back on every server
    broadcast derived from that emit — that's how the FE links broadcast
    payloads to its pending-mutation map to collapse optimistic UI."""

    def setUp(self):
        self.app, self.sio = _create_test_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_handlers.django_call")
    def test_message_send_broadcast_carries_correlation_id(self, mock_msg_call, mock_connect_call):
        # connect: pretend the user is a member of channel c-1 with kind=2.
        mock_connect_call.side_effect = _connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        # message.send happy path: Django returns the created message.
        mock_msg_call.return_value = {
            "id": "m-1",
            "channelKind": 2,
            "channelId": "c-1",
        }
        client = _v3_connect(self.sio, self.app)

        ack = client.emit(
            "message.send",
            {
                "channel_id": "c-1",
                "body": [{"type": "p"}],
                "correlation_id": "send-7",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "send-7")

        # The broadcast lands back on the same connection (creator's own
        # session is in the room). Find the message.created event.
        received = client.get_received(namespace="/v3")
        broadcasts = [m for m in received if m["name"] == "message.created"]
        self.assertEqual(len(broadcasts), 1)
        self.assertEqual(broadcasts[0]["args"][0]["correlation_id"], "send-7")
        client.disconnect(namespace="/v3")


# ---- Auth gate -------------------------------------------------------------


class TestAuthGate(unittest.TestCase):
    """Connect must reject empty / missing tokens. Mutation events must
    reject sessions whose connect-time auth was already lost (defense in
    depth — Django REST is still the authoritative authz layer)."""

    def setUp(self):
        self.app, self.sio = _create_test_app()

    def test_connect_rejects_missing_token(self):
        client = self.sio.test_client(
            self.app,
            namespace="/v3",
            query_string="userId=u1&teamId=t1",
            # No Authorization header.
        )
        self.assertFalse(client.is_connected("/v3"))

    def test_connect_rejects_missing_user_id(self):
        client = self.sio.test_client(
            self.app,
            namespace="/v3",
            query_string="teamId=t1",  # no userId
            headers={"Authorization": "Bearer tok"},
        )
        self.assertFalse(client.is_connected("/v3"))

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_connect_rejects_spoofed_user_id(self, mock_call):
        # Token resolves to u1, but the client claims to be u2. The
        # connection must be refused so it can't join u2's `user:` room
        # (which receives u2's private cross-tab pushes).
        mock_call.side_effect = _connect_dispatch(user_id="u1", channels=[])
        client = self.sio.test_client(
            self.app,
            namespace="/v3",
            query_string="userId=u2&teamId=t1",
            headers={"Authorization": "Bearer u1-token"},
        )
        self.assertFalse(client.is_connected("/v3"))

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_connect_rejects_invalid_token(self, mock_call):
        from socketio_events_v3._helpers import BackendError

        # `user/me` 401s on a bad/expired token → connection refused
        # (closes the prior hole where a bad token still joined rooms).
        mock_call.side_effect = BackendError("401: invalid token")
        client = _v3_connect(self.sio, self.app)
        self.assertFalse(client.is_connected("/v3"))

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_connect_succeeds_for_matching_identity(self, mock_call):
        # Token user == claimed userId, and the user is a member of the
        # claimed team → connection accepted.
        mock_call.side_effect = _connect_dispatch(user_id="u1", team_ids=("t1",), channels=[])
        client = self.sio.test_client(
            self.app,
            namespace="/v3",
            query_string="userId=u1&teamId=t1",
            headers={"Authorization": "Bearer u1-token"},
        )
        self.assertTrue(client.is_connected("/v3"))
        client.disconnect(namespace="/v3")


# ---- Reconnect resync ------------------------------------------------------


class TestReconnectResync(unittest.TestCase):
    """When a client reconnects with `?since=<ts>`, the server replays
    missed events per channel as `resync.batch` envelopes."""

    def setUp(self):
        self.app, self.sio = _create_test_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_no_since_no_replay(self, mock_call):
        # Default: no `?since=` query param → no replay calls.
        mock_call.side_effect = _connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        client = _v3_connect(self.sio, self.app)
        received = client.get_received(namespace="/v3")
        batches = [m for m in received if m["name"] == "resync.batch"]
        self.assertEqual(len(batches), 0)
        # No delta fetches happened (only identity / team / channel-list).
        delta_calls = [
            c
            for c in mock_call.call_args_list
            if "/messages/" in (c.kwargs.get("url") or "")
            or "/threads/" in (c.kwargs.get("url") or "")
        ]
        self.assertEqual(len(delta_calls), 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_since_with_data_emits_batch(self, mock_call):
        # c-1 has a missed message; its threads stream is empty.
        mock_call.side_effect = _connect_dispatch(
            channels=[{"id": "c-1", "kind": 2}],
            messages_by_channel={
                "c-1": {
                    "server_time": "2026-05-29T10:00:00Z",
                    "data": {"messages": [{"id": "m-1"}], "deletes": []},
                }
            },
        )
        client = _v3_connect(
            self.sio,
            self.app,
            query="userId=u1&teamId=t1&since=2026-05-29T09:00:00Z",
        )
        received = client.get_received(namespace="/v3")
        batches = [m for m in received if m["name"] == "resync.batch"]
        self.assertEqual(len(batches), 1)
        batch = batches[0]["args"][0]
        self.assertEqual(batch["channel_id"], "c-1")
        self.assertEqual(batch["envelope"]["data"]["messages"], [{"id": "m-1"}])
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_since_with_no_data_emits_nothing(self, mock_call):
        # Channel known but no events since the watermark → skip the emit
        # (saves one no-op event per channel per reconnect). Delta streams
        # default to empty in the dispatcher.
        mock_call.side_effect = _connect_dispatch(channels=[{"id": "c-1", "kind": 2}])
        client = _v3_connect(
            self.sio,
            self.app,
            query="userId=u1&teamId=t1&since=2026-05-29T09:00:00Z",
        )
        received = client.get_received(namespace="/v3")
        batches = [m for m in received if m["name"] == "resync.batch"]
        self.assertEqual(len(batches), 0)
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_since_per_channel_failure_emits_resync_error(self, mock_call):
        from socketio_events_v3._helpers import BackendError

        # 2 channels; the second's messages delta fetch fails. c-1 has a
        # missed message (threads empty); c-2's messages stream raises →
        # handler logs + emits resync.error, then continues.
        mock_call.side_effect = _connect_dispatch(
            channels=[{"id": "c-1", "kind": 2}, {"id": "c-2", "kind": 2}],
            messages_by_channel={
                "c-1": {
                    "server_time": "2026-05-29T10:00:00Z",
                    "data": {"messages": [{"id": "m-1"}], "deletes": []},
                },
                "c-2": BackendError("500: c-2 broke"),
            },
        )
        client = _v3_connect(
            self.sio,
            self.app,
            query="userId=u1&teamId=t1&since=2026-05-29T09:00:00Z",
        )
        received = client.get_received(namespace="/v3")
        batches = [m for m in received if m["name"] == "resync.batch"]
        errors = [m for m in received if m["name"] == "resync.error"]
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0]["args"][0]["channel_id"], "c-1")
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["args"][0]["channel_id"], "c-2")
        client.disconnect(namespace="/v3")


# ---- Presence / typing (no ack, hint-only) ---------------------------------


class TestPresenceTyping(unittest.TestCase):
    """`typing` and `presence.ping` are fire-and-forget hint events with
    no ack and no Django roundtrip. Their job is to broadcast to the
    right room."""

    def setUp(self):
        self.app, self.sio = _create_test_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_typing_no_ack(self, mock_call):
        mock_call.side_effect = _connect_dispatch(channels=[])
        client = _v3_connect(self.sio, self.app)
        # No callback=True — typing is fire-and-forget. The test just
        # verifies the handler doesn't crash and the connection stays up.
        client.emit(
            "typing",
            {"channel_id": "c-1", "channel_kind": 2},
            namespace="/v3",
        )
        self.assertTrue(client.is_connected("/v3"))
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_typing_drops_silently_on_invalid_payload(self, mock_call):
        mock_call.side_effect = _connect_dispatch(channels=[])
        client = _v3_connect(self.sio, self.app)
        # Missing channel_id — handler drops the emit without acking or
        # emitting an error event. The connection stays up.
        client.emit("typing", {}, namespace="/v3")
        self.assertTrue(client.is_connected("/v3"))
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.presence_handlers.django_call", return_value={})
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_presence_ping_no_ack(self, mock_call, _mock_me):
        mock_call.side_effect = _connect_dispatch(channels=[])
        client = _v3_connect(self.sio, self.app)
        client.emit("presence.ping", {}, namespace="/v3")
        self.assertTrue(client.is_connected("/v3"))
        client.disconnect(namespace="/v3")


class TestHintsStayInJoinedRooms(unittest.TestCase):
    """`typing` and `presence.ping` reach only rooms the sender belongs in (MIP-715).

    A listener sits in channel `c-1` and team `t1`. The sender is u2,
    who is in neither, and names them anyway: the payload names the
    channel and the connect URL names the team. Each room is joined only
    once Django says yes, so a room the sender isn't in is one they
    weren't let into.
    """

    def setUp(self):
        self.app, self.sio = _create_test_app()

    def _listener(self, mock_call):
        mock_call.side_effect = _connect_dispatch(
            channels=[{"kind": 2, "id": "c-1"}], user_id="u1", team_ids=("t1",)
        )
        client = _v3_connect(self.sio, self.app, query="userId=u1&teamId=t1")
        client.get_received(namespace="/v3")
        return client

    def _sender(self, mock_call, *, member):
        mock_call.side_effect = _connect_dispatch(
            channels=[{"kind": 2, "id": "c-1"}] if member else [],
            user_id="u2",
            team_ids=("t1",) if member else ("t-other",),
        )
        return _v3_connect(self.sio, self.app, query="userId=u2&teamId=t1")

    def _heard(self, client, event):
        return [m for m in client.get_received(namespace="/v3") if m["name"] == event]

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_typing_reaches_the_channel_from_a_member(self, mock_call):
        listener = self._listener(mock_call)
        sender = self._sender(mock_call, member=True)
        sender.emit("typing", {"channel_id": "c-1", "channel_kind": 2}, namespace="/v3")
        heard = self._heard(listener, "typing")
        self.assertEqual(len(heard), 1)
        self.assertEqual(heard[0]["args"][0]["userId"], "u2")

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_typing_into_a_channel_you_are_not_in_is_dropped(self, mock_call):
        listener = self._listener(mock_call)
        sender = self._sender(mock_call, member=False)
        sender.emit("typing", {"channel_id": "c-1", "channel_kind": 2}, namespace="/v3")
        self.assertEqual(self._heard(listener, "typing"), [])

    def _ping(self, sender, *, team_ids):
        with (
            patch(
                "socketio_events_v3.presence_handlers.django_call",
                return_value={"id": "u2"},
            ),
            patch(
                "socketio_events.heartbeat_handlers.cached_get",
                return_value={"teamIds": team_ids},
            ),
        ):
            sender.emit("presence.ping", {}, namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_presence_reaches_the_team_from_a_member(self, mock_call):
        listener = self._listener(mock_call)
        sender = self._sender(mock_call, member=True)
        self._ping(sender, team_ids=["t1"])
        heard = self._heard(listener, "presence.changed")
        self.assertEqual(len(heard), 1)
        self.assertEqual(heard[0]["args"][0]["userId"], "u2")

    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_presence_is_told_to_the_teams_genos_api_names(self, mock_call):
        """Who hears a ping is genos-api's answer, not the team the connect URL named."""
        listener = self._listener(mock_call)
        sender = self._sender(mock_call, member=False)
        self._ping(sender, team_ids=["t-other"])
        self.assertEqual(self._heard(listener, "presence.changed"), [])


if __name__ == "__main__":
    unittest.main()

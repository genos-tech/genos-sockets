"""Tests for the v3 `channel.subscribe` / `channel.unsubscribe` handlers.

These events let a client join/leave a channel room mid-session (the
connect handler already auto-joins every channel the user is a member of
at connect time). Coverage:

  channel.subscribe
    1. happy path  → membership verify via Django GET, join_room, ok ack
       echoing the *server-derived* kind + correlation_id.
    2. validation  → missing channel_id → VALIDATION_FAILED.
    3. auth        → missing Authorization header → UNAUTHENTICATED.
    4. forbidden   → a refusal the API wrote (403, or the 404-not-403
       existence-leak guard) → FORBIDDEN ack, no room join. Any other
       failure → BACKEND_ERROR, so the client can try again.
    5. bad shape   → Django returns a dict without a `channel` key (or a
       non-dict) → BACKEND_ERROR ack, no room join.

  channel.unsubscribe
    6. happy path  → no Django roundtrip, local leave_room, ok ack.
    7. validation  → missing channel_id or kind → VALIDATION_FAILED.
    8. kind == 0   → falsy-but-present kind is accepted (the handler uses
       `kind is None`, not a truthiness check).

The handlers emit no broadcast — they only mutate local room membership
and return an ack. Room membership is asserted by spying on the handler
module's `join_room` / `leave_room` names.

Self-contained: reuses the shared harness for app + connect mocking and
the canonical ack-envelope pattern from `test_socketio_events_v3.py`.
"""

import unittest
from unittest.mock import MagicMock, patch

import requests

from socketio_events_v3._helpers import BackendError
from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect

# The connecting client must be a member of c-1 at connect time for any
# auto-join, but subscribe/unsubscribe operate on their own channel ids;
# the connect channel list just needs to let the client connect cleanly.
_CONNECT_CHANNELS = [{"id": "c-1", "kind": 2}]


def _answer(status_code, body):
    """A failed answer: `body` as JSON, or a platform's HTML page when None."""
    response = MagicMock(ok=False, status_code=status_code)
    if body is None:
        response.json.side_effect = ValueError("not JSON")
        response.text = "<html>unavailable</html>"
    else:
        response.json.return_value = body
    return response


def _subscribe_ok_response(channel_id="c-9", kind=3):
    """The 200 body Django returns for `GET /api/v3/channels/{id}/` —
    a dict wrapping the channel under a `channel` key."""
    return {"channel": {"id": channel_id, "kind": kind}}


class TestChannelSubscribe(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    # ---- happy path --------------------------------------------------------

    @patch("socketio_events_v3.subscribe_handlers.join_room")
    @patch("socketio_events_v3.subscribe_handlers.django_call")
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_subscribe_happy_path_joins_room_and_acks(
        self, mock_connect, mock_sub, mock_join
    ):
        mock_connect.side_effect = connect_dispatch(channels=_CONNECT_CHANNELS)
        mock_sub.return_value = _subscribe_ok_response(channel_id="c-9", kind=3)

        client = v3_connect(self.sio, self.app)
        self.assertTrue(client.is_connected("/v3"))

        ack = client.emit(
            "channel.subscribe",
            {"channel_id": "c-9", "correlation_id": "sub-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "sub-1")
        self.assertEqual(ack["data"], {"channel_id": "c-9", "kind": 3})

        # Membership was verified via the channel-detail endpoint.
        self.assertEqual(mock_sub.call_count, 1)
        self.assertEqual(
            mock_sub.call_args.kwargs["url"], "api/v3/channels/c-9/"
        )
        # The local room join used the server-derived kind, not anything
        # the client supplied.
        mock_join.assert_called_once_with("channel:3:c-9")

        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.subscribe_handlers.join_room")
    @patch("socketio_events_v3.subscribe_handlers.django_call")
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_subscribe_uses_server_kind_not_client_kind(
        self, mock_connect, mock_sub, mock_join
    ):
        # The client lies about the kind; the ack + room must reflect the
        # authoritative kind from Django's response, not the payload.
        mock_connect.side_effect = connect_dispatch(channels=_CONNECT_CHANNELS)
        mock_sub.return_value = _subscribe_ok_response(channel_id="c-9", kind=4)

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "channel.subscribe",
            {"channel_id": "c-9", "kind": 1, "correlation_id": "sub-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["data"]["kind"], 4)
        mock_join.assert_called_once_with("channel:4:c-9")
        client.disconnect(namespace="/v3")

    # ---- validation --------------------------------------------------------

    @patch("socketio_events_v3.subscribe_handlers.join_room")
    @patch("socketio_events_v3.subscribe_handlers.django_call")
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_subscribe_missing_channel_id_validation_failed(
        self, mock_connect, mock_sub, mock_join
    ):
        mock_connect.side_effect = connect_dispatch(channels=_CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.subscribe",
            {"correlation_id": "sub-3"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_id", ack["message"])
        self.assertEqual(ack["correlation_id"], "sub-3")
        # No Django roundtrip and no room join on a validation failure.
        mock_sub.assert_not_called()
        mock_join.assert_not_called()
        client.disconnect(namespace="/v3")

    # ---- auth --------------------------------------------------------------

    @patch("socketio_events_v3.subscribe_handlers.join_room")
    @patch("socketio_events_v3.subscribe_handlers.django_call")
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_subscribe_missing_token_unauthenticated(
        self, mock_connect, mock_sub, mock_join
    ):
        # Defense-in-depth guard: a session whose Authorization header is
        # gone at emit time gets UNAUTHENTICATED before any Django call.
        # The connect handler *requires* a token, so a real connection
        # always carries one — to exercise this branch we temporarily swap
        # the handler module's `request` proxy for a header-less stand-in
        # for the duration of the emit. (mock.patch can't wrap the Werkzeug
        # proxy outside a request context, so we swap the global directly.)
        import socketio_events_v3.subscribe_handlers as sub_mod

        mock_connect.side_effect = connect_dispatch(channels=_CONNECT_CHANNELS)
        client = self.sio.test_client(
            self.app,
            namespace="/v3",
            query_string="userId=u1&teamId=t1",
            headers={"Authorization": "Bearer tok"},
        )
        self.assertTrue(client.is_connected("/v3"))

        class _NoTokenRequest:
            class headers:
                @staticmethod
                def get(_key, default=None):
                    return None  # no Authorization header

            class args:
                @staticmethod
                def get(_key, default=None):
                    return "u1"  # userId still resolves for logging

        original_request = sub_mod.request
        sub_mod.request = _NoTokenRequest
        try:
            ack = client.emit(
                "channel.subscribe",
                {"channel_id": "c-9", "correlation_id": "sub-4"},
                namespace="/v3",
                callback=True,
            )
        finally:
            sub_mod.request = original_request

        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "UNAUTHENTICATED")
        self.assertEqual(ack["correlation_id"], "sub-4")
        # Bailed before the membership check; no room join.
        mock_sub.assert_not_called()
        mock_join.assert_not_called()
        client.disconnect(namespace="/v3")

    # ---- forbidden (BackendError) -----------------------------------------

    @patch("socketio_events_v3.subscribe_handlers.join_room")
    @patch("socketio_events_v3.subscribe_handlers.django_call")
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_subscribe_backend_error_becomes_forbidden(
        self, mock_connect, mock_sub, mock_join
    ):
        # A 404 from Django (the 404-not-403 existence-leak guard) is
        # caught locally and surfaced as FORBIDDEN — NOT BACKEND_ERROR,
        # and NOT a silent success.
        mock_connect.side_effect = connect_dispatch(channels=_CONNECT_CHANNELS)
        mock_sub.side_effect = BackendError("404: not found", api_refusal=True)

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "channel.subscribe",
            {"channel_id": "c-secret", "correlation_id": "sub-5"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "FORBIDDEN")
        self.assertIn("member", ack["message"].lower())
        self.assertEqual(ack["correlation_id"], "sub-5")
        # Membership check happened; room join did not.
        self.assertEqual(mock_sub.call_count, 1)
        mock_join.assert_not_called()
        client.disconnect(namespace="/v3")

    # ---- which failures are a refusal --------------------------------------

    def _ack_for_answer(self, mock_connect, mock_get):
        """Subscribe with the real `django_call`, answered by `mock_get`."""
        mock_connect.side_effect = connect_dispatch(channels=_CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "channel.subscribe",
            {"channel_id": "c-9", "correlation_id": "sub-8"},
            namespace="/v3",
            callback=True,
        )
        client.disconnect(namespace="/v3")
        self.assertEqual(mock_get.call_count, 1)
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["correlation_id"], "sub-8")
        return ack

    @patch("socketio_events_v3.subscribe_handlers.join_room")
    @patch("socketio_events_v3._http._session.get")
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_subscribe_refusal_the_api_wrote_is_forbidden(
        self, mock_connect, mock_get, mock_join
    ):
        for status_code, body in (
            (404, {"detail": "Channel not found."}),
            (403, {"error": "Not allowed."}),
        ):
            with self.subTest(status_code=status_code):
                mock_get.reset_mock()
                mock_get.return_value = _answer(status_code, body)
                ack = self._ack_for_answer(mock_connect, mock_get)
                self.assertEqual(ack["code"], "FORBIDDEN")
                self.assertEqual(ack["message"], "Not a member of this channel.")
                self.assertIs(ack["api_refusal"], True)
        mock_join.assert_not_called()

    @patch("socketio_events_v3.subscribe_handlers.join_room")
    @patch("socketio_events_v3._http._session.get")
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_subscribe_any_other_failure_is_backend_error(
        self, mock_connect, mock_get, mock_join
    ):
        # `status` is what the message starts with: the failing HTTP status, when there is one.
        for label, answer, status, api_refusal in (
            ("network", requests.exceptions.ConnectionError("refused"), "", None),
            ("timeout", requests.exceptions.ReadTimeout("slow"), "", None),
            ("500", _answer(500, {"detail": "Server error."}), "500: ", None),
            ("503 page", _answer(503, None), "503: ", None),
            ("expired token", _answer(401, {"detail": "Token expired."}), "401: ", None),
            ("404 page", _answer(404, None), "404: ", False),
            ("404 of another shape", _answer(404, {"message": "no app"}), "404: ", False),
        ):
            with self.subTest(label):
                mock_get.reset_mock()
                mock_get.side_effect = [answer]
                ack = self._ack_for_answer(mock_connect, mock_get)
                self.assertEqual(ack["code"], "BACKEND_ERROR")
                self.assertEqual(ack["message"], status + "Couldn't check membership; try again.")
                self.assertIs(ack.get("api_refusal"), api_refusal)
        mock_join.assert_not_called()

    # ---- unexpected shape (BACKEND_ERROR) ---------------------------------

    @patch("socketio_events_v3.subscribe_handlers.join_room")
    @patch("socketio_events_v3.subscribe_handlers.django_call")
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_subscribe_missing_channel_key_backend_error(
        self, mock_connect, mock_sub, mock_join
    ):
        # Django returns 200 but a dict without the `channel` key →
        # the handler can't trust the shape → BACKEND_ERROR, no join.
        mock_connect.side_effect = connect_dispatch(channels=_CONNECT_CHANNELS)
        mock_sub.return_value = {"something_else": True}

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "channel.subscribe",
            {"channel_id": "c-9", "correlation_id": "sub-6"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertEqual(ack["correlation_id"], "sub-6")
        mock_join.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.subscribe_handlers.join_room")
    @patch("socketio_events_v3.subscribe_handlers.django_call")
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_subscribe_non_dict_response_backend_error(
        self, mock_connect, mock_sub, mock_join
    ):
        # A non-dict 200 body (e.g. a bare list) also fails the shape
        # guard → BACKEND_ERROR, no join.
        mock_connect.side_effect = connect_dispatch(channels=_CONNECT_CHANNELS)
        mock_sub.return_value = ["not", "a", "dict"]

        client = v3_connect(self.sio, self.app)
        ack = client.emit(
            "channel.subscribe",
            {"channel_id": "c-9", "correlation_id": "sub-7"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        mock_join.assert_not_called()
        client.disconnect(namespace="/v3")


class TestChannelUnsubscribe(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    # ---- happy path: no Django roundtrip, local leave_room ----------------

    @patch("socketio_events_v3.subscribe_handlers.leave_room")
    @patch("socketio_events_v3.subscribe_handlers.django_call")
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_unsubscribe_happy_path_no_django_local_leave(
        self, mock_connect, mock_sub_call, mock_leave
    ):
        mock_connect.side_effect = connect_dispatch(channels=_CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.unsubscribe",
            {"channel_id": "c-9", "kind": 3, "correlation_id": "uns-1"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "uns-1")
        # No Django roundtrip — unsubscribe is purely local bookkeeping.
        mock_sub_call.assert_not_called()
        mock_leave.assert_called_once_with("channel:3:c-9")
        client.disconnect(namespace="/v3")

    # ---- validation --------------------------------------------------------

    @patch("socketio_events_v3.subscribe_handlers.leave_room")
    @patch("socketio_events_v3.subscribe_handlers.django_call")
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_unsubscribe_missing_channel_id_validation_failed(
        self, mock_connect, mock_sub_call, mock_leave
    ):
        mock_connect.side_effect = connect_dispatch(channels=_CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.unsubscribe",
            {"kind": 3, "correlation_id": "uns-2"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_id", ack["message"])
        self.assertEqual(ack["correlation_id"], "uns-2")
        mock_leave.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.subscribe_handlers.leave_room")
    @patch("socketio_events_v3.subscribe_handlers.django_call")
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_unsubscribe_missing_kind_validation_failed(
        self, mock_connect, mock_sub_call, mock_leave
    ):
        mock_connect.side_effect = connect_dispatch(channels=_CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.unsubscribe",
            {"channel_id": "c-9", "correlation_id": "uns-3"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("kind", ack["message"])
        mock_leave.assert_not_called()
        client.disconnect(namespace="/v3")

    # ---- kind == 0 is a valid, present kind -------------------------------

    @patch("socketio_events_v3.subscribe_handlers.leave_room")
    @patch("socketio_events_v3.subscribe_handlers.django_call")
    @patch("socketio_events_v3.connect_handlers.django_call")
    def test_unsubscribe_kind_zero_is_accepted(
        self, mock_connect, mock_sub_call, mock_leave
    ):
        # The handler checks `kind is None`, not truthiness, so kind=0
        # (a falsy-but-present value) is a valid unsubscribe and must NOT
        # be rejected as a validation failure.
        mock_connect.side_effect = connect_dispatch(channels=_CONNECT_CHANNELS)
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "channel.unsubscribe",
            {"channel_id": "c-9", "kind": 0, "correlation_id": "uns-4"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "uns-4")
        mock_leave.assert_called_once_with("channel:0:c-9")
        client.disconnect(namespace="/v3")


if __name__ == "__main__":
    unittest.main()

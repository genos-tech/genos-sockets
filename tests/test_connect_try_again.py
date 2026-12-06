"""A connect while genos-api is slow or failing is refused as "try again", not as a bad token
(MIP-2883). A real refusal of the token is unchanged."""

import unittest
from unittest.mock import patch

from flask import Flask
from flask_socketio import SocketIO

from socketio_events.connect_handlers import register_connect_events
from socketio_events_v3._helpers import BackendError
from tests._v3_harness import create_v3_app, v3_connect
from utils import flood_limits

TRANSIENT_V3 = (
    "Network error contacting Django: Read timed out. (read timeout=10)",
    "500: boom",
    "503: unavailable",
    "429: Request was throttled.",
)
TRANSIENT_LEGACY = (
    "HTTPConnectionPool(host='api', port=1): Read timed out. (read timeout=10)",
    "HTTPConnectionPool(host='api', port=1): Max retries exceeded with url: /x",
    "('Connection aborted.', RemoteDisconnected('closed'))",
    "500 Server Error: Internal Server Error for url: http://api/x",
    "429 Client Error: Too Many Requests for url: http://api/x",
)
NOT_TRANSIENT = (
    "401: Given token not valid",
    "403: Forbidden",
    "404: Not found.",
    "401 Client Error: Unauthorized for url: http://api:5003/x",
    "404 Client Error: Not Found for url: http://api/x",
    "",
    None,
)


class Classification(unittest.TestCase):
    def test_only_a_failure_to_answer_is_transient(self):
        for err in TRANSIENT_V3 + TRANSIENT_LEGACY:
            with self.subTest(err=err):
                self.assertTrue(flood_limits.is_transient_failure(err))
        for err in NOT_TRANSIENT:
            with self.subTest(err=err):
                self.assertFalse(flood_limits.is_transient_failure(err))


class V3Connect(unittest.TestCase):
    def setUp(self):
        flood_limits.reset_for_tests()
        self.app, self.sio = create_v3_app()

    def _connect(self, error):
        with (
            patch("socketio_events_v3.connect_handlers.django_call") as call,
            patch.object(
                flood_limits, "try_again_refusal", wraps=flood_limits.try_again_refusal
            ) as refusal,
        ):
            call.side_effect = BackendError(error)
            client = v3_connect(self.sio, self.app)
        return client, refusal

    def test_a_slow_or_failing_api_answers_try_again(self):
        for err in TRANSIENT_V3:
            with self.subTest(err=err):
                client, refusal = self._connect(err)
                self.assertFalse(client.is_connected("/v3"))
                refusal.assert_called_once_with()
        self.assertEqual(flood_limits._conns, {})
        self.assertFalse(flood_limits.token_recently_refused("Bearer test-token"))

    def test_a_bad_token_is_not_asked_to_try_again(self):
        _client, refusal = self._connect("401: Given token not valid")
        refusal.assert_not_called()

    def test_log_wording_follows_the_cause(self):
        with self.assertLogs(level="WARNING") as logs:
            self._connect("Network error contacting Django: Read timed out.")
        text = "\n".join(logs.output)
        self.assertIn("could not check the token, answering try again", text)
        self.assertNotIn("token validation failed", text)
        with self.assertLogs(level="WARNING") as logs:
            self._connect("401: Given token not valid")
        text = "\n".join(logs.output)
        self.assertIn("token validation failed", text)
        self.assertNotIn("could not check the token", text)


class LegacyConnect(unittest.TestCase):
    def setUp(self):
        flood_limits.reset_for_tests()
        self.app = Flask(__name__)
        self.sio = SocketIO(self.app, async_mode="threading")
        register_connect_events(self.sio)

    def _connect(self, answer):
        with (
            patch("socketio_events.connect_handlers.http_request_with_token") as http,
            patch.object(
                flood_limits, "try_again_refusal", wraps=flood_limits.try_again_refusal
            ) as refusal,
        ):
            http.return_value = answer
            client = self.sio.test_client(
                self.app,
                query_string="userId=u1&teamId=t1",
                headers={"Authorization": "test-token"},
            )
        return client, http, refusal

    def test_a_slow_or_failing_api_answers_try_again(self):
        for err in TRANSIENT_LEGACY:
            with self.subTest(err=err):
                client, http, refusal = self._connect({"error": err})
                self.assertFalse(client.is_connected())
                refusal.assert_called_once_with()
                # one call, no read retry: the client is the one that asks again
                http.assert_called_once()
                self.assertFalse(http.call_args.kwargs["retry_reads"])
        self.assertEqual(flood_limits._conns, {})
        self.assertFalse(flood_limits.token_recently_refused("test-token"))

    def test_a_bad_token_is_not_asked_to_try_again(self):
        client, _http, refusal = self._connect(
            {"error": "401 Client Error: Unauthorized for url: http://api/x"}
        )
        refusal.assert_not_called()
        self.assertTrue(flood_limits.token_recently_refused("test-token"))


if __name__ == "__main__":
    unittest.main()

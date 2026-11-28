"""`message_pin.add` / `message_pin.remove`: a message pinned for everyone (MIP-2487)."""

import unittest
from unittest.mock import patch

from socketio_events_v3._helpers import BackendError
from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect

CHANNEL = "c-server"
ANSWER = {"messageId": "m1", "channelId": CHANNEL, "channelKind": 2}
CASES = (
    ("message_pin.add", "message_pin.added", "POST"),
    ("message_pin.remove", "message_pin.removed", "DELETE"),
)


class MessagePinHandlerTests(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    def connect(self, connect_call, token="Bearer tok"):
        connect_call.side_effect = connect_dispatch(
            channels=[{"id": CHANNEL, "kind": 2}], user_id="u1"
        )
        client = v3_connect(self.sio, self.app, token=token)
        client.get_received("/v3")
        return client

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_pin_handlers.django_call")
    def test_the_room_the_api_names_hears_ids_only(self, api, connect_call):
        for emitted, broadcast, verb in CASES:
            with self.subTest(emitted):
                client = self.connect(connect_call)
                # `removed` and anything else the API says stays out of the room.
                api.return_value = {**ANSWER, "removed": True}
                ack = client.emit(
                    emitted,
                    {"message_id": "m1", "channel_id": "c-other", "correlation_id": "x"},
                    namespace="/v3",
                    callback=True,
                )
                self.assertTrue(ack["ok"])
                self.assertEqual(ack["data"], ANSWER)
                (event,) = [e for e in client.get_received("/v3") if e["name"] == broadcast]
                self.assertEqual(event["args"][0], {**ANSWER, "correlation_id": "x"})
                self.assertEqual(api.call_args.kwargs["method"].value, verb)
                self.assertEqual(api.call_args.kwargs["url"], "api/v3/messages/m1/message_pin/")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_pin_handlers.django_call")
    def test_a_message_id_is_required(self, api, connect_call):
        client = self.connect(connect_call)
        for emitted, _, _ in CASES:
            ack = client.emit(emitted, {}, namespace="/v3", callback=True)
            self.assertEqual(ack["code"], "VALIDATION_FAILED")
        api.assert_not_called()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.message_pin_handlers.django_call")
    def test_a_refusal_reaches_the_caller_and_nobody_else(self, api, connect_call):
        client = self.connect(connect_call)
        api.side_effect = BackendError("409: PIN_LIMIT_REACHED: a chat can hold 50 pinned messages.")
        ack = client.emit("message_pin.add", {"message_id": "m1"}, namespace="/v3", callback=True)
        self.assertEqual(ack["code"], "BACKEND_ERROR")
        self.assertIn("PIN_LIMIT_REACHED", ack["message"])
        self.assertEqual(client.get_received("/v3"), [])


if __name__ == "__main__":
    unittest.main()

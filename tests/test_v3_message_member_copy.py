"""MIP-2821: in a chat that holds a guest, the team members a group mention reached get their own
copy of the message, and the guest's copy never names them. Real socket clients, one per person."""

import unittest
from unittest.mock import patch

from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect

CHANNEL = {"id": "c-1", "kind": 2}
ROOM_MENTIONS = [{"mentionedUserId": "named"}]
FULL_MENTIONS = [{"mentionedUserId": "named"}, {"mentionedUserId": "grouped"}]
BODY = [{"type": "paragraph"}]


def api_response(actor=False):
    return {
        "id": "m-1",
        "channelId": "c-1",
        "channelKind": 2,
        "mentions": ROOM_MENTIONS,
        "_member_mentions": {"userIds": ["grouped"], "mentions": FULL_MENTIONS, "actor": actor},
    }


class MemberCopy(unittest.TestCase):
    def connect(self, user_id):
        with patch(
            "socketio_events_v3.connect_handlers.django_call",
            side_effect=connect_dispatch(channels=[CHANNEL], user_id=user_id),
        ):
            client = v3_connect(self.sio, self.app, query=f"userId={user_id}&teamId=t1")
        return client

    def setUp(self):
        self.app, self.sio = create_v3_app()
        self.sender = self.connect("sender")
        self.guest = self.connect("guest")
        # Two tabs: both must get the member's copy.
        self.grouped = [self.connect("grouped"), self.connect("grouped")]
        for client in (self.sender, self.guest, *self.grouped):
            client.get_received("/v3")

    def received(self, client, event):
        return [e["args"][0] for e in client.get_received("/v3") if e["name"] == event]

    def emit(self, name, payload, response):
        with patch(
            "socketio_events_v3.message_handlers.django_call", return_value=response
        ) as call:
            ack = self.sender.emit(name, payload, namespace="/v3", callback=True)
        self.assertTrue(call.call_args.kwargs["data"]["member_copy"])
        self.assertNotIn("_member_mentions", ack["data"])
        return ack

    def check_who_got_what(self, event):
        for client in (self.guest, self.sender):
            got = self.received(client, event)
            self.assertEqual(len(got), 1)
            self.assertEqual(got[0]["mentions"], ROOM_MENTIONS)
            self.assertNotIn("grouped", str(got))
            self.assertNotIn("_member_mentions", got[0])
        for client in self.grouped:
            got = self.received(client, event)
            self.assertEqual(len(got), 1)
            self.assertEqual(got[0]["mentions"], FULL_MENTIONS)
            self.assertNotIn("_member_mentions", got[0])

    def test_send(self):
        ack = self.emit("message.send", {"channel_id": "c-1", "body": BODY}, api_response())
        self.check_who_got_what("message.created")
        self.assertEqual(ack["data"]["mentions"], ROOM_MENTIONS)

    def test_edit(self):
        self.emit("message.edit", {"message_id": "m-1", "body": BODY}, api_response())
        self.check_who_got_what("message.updated")

    def test_a_tab_that_left_the_chat_gets_nothing(self):
        ack = self.grouped[1].emit(
            "channel.unsubscribe",
            {"channel_id": "c-1", "kind": 2},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.emit("message.send", {"channel_id": "c-1", "body": BODY}, api_response())
        self.assertEqual(len(self.received(self.grouped[0], "message.created")), 1)
        self.assertEqual(self.received(self.grouped[1], "message.created"), [])

    def test_sender_who_was_left_out_is_acked_with_the_full_mentions(self):
        ack = self.emit(
            "message.send", {"channel_id": "c-1", "body": BODY}, api_response(actor=True)
        )
        self.assertEqual(ack["data"]["mentions"], FULL_MENTIONS)


if __name__ == "__main__":
    unittest.main()

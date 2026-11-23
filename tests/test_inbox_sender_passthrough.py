"""The inbox cards genos-sockets pushes keep the sender genos-api names (MIP-2182).

The client stores a pushed payload verbatim, so a handler that rebuilds it by hand must copy
`senderId` / `sender` from the API answer, or the live card shows no face until the next sync.

Run:
    cd genos-sockets && python -m pytest tests/test_inbox_sender_passthrough.py
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO

from socketio_events.members_added_notice_handlers import (
    register_members_added_notice_events,
)
from utils.inbox_sender import sender_fields
from utils.verified_identity import VerifiedUser

SENDER = {"userId": "actor", "userName": "Alice", "avatarImgPath": "avatars/a.png"}
ALICE = VerifiedUser(user_id="actor", name="Alice", email="alice@x.io")


class TestSenderFields(unittest.TestCase):
    def test_copies_both_keys(self):
        self.assertEqual(
            sender_fields({"senderId": "actor", "sender": SENDER}),
            {"senderId": "actor", "sender": SENDER},
        )

    def test_the_put_answer_names_the_person_under_sender_profile(self):
        # `PUT inbox/` answers with the row's own fields: `sender` there is the raw user id.
        answer = {"sender": "actor", "senderId": "actor", "senderProfile": SENDER}
        self.assertEqual(
            sender_fields(answer, person_key="senderProfile"),
            {"senderId": "actor", "sender": SENDER},
        )

    def test_missing_keys_are_none(self):
        self.assertEqual(sender_fields({}), {"senderId": None, "sender": None})

    def test_not_a_dict_is_none(self):
        self.assertEqual(sender_fields(None), {"senderId": None, "sender": None})


class TestMembersAddedNoticeKeepsSender(unittest.TestCase):
    HANDLER = "socketio_events.members_added_notice_handlers"

    def setUp(self):
        self.app = Flask(__name__)
        self.app.config["SECRET_KEY"] = "test-secret"
        self.app.config["TESTING"] = True
        self.sio = SocketIO(self.app, cors_allowed_origins="*")
        register_members_added_notice_events(self.sio)
        patch(f"{self.HANDLER}.resolve_verified_user", return_value=ALICE).start()
        self.addCleanup(patch.stopall)

    @patch("socketio_events.members_added_notice_handlers.send")
    @patch("socketio_events.members_added_notice_handlers.http_request_with_token")
    def test_the_pushed_card_carries_the_sender_the_api_echoed(self, mock_http, mock_send):
        mock_http.return_value = {
            "wsType": "inbox",
            "alreadyExist": False,
            "data": {
                "itemId": 11,
                "itemBody": [{"type": "paragraph"}],
                "itemType": 0,
                "isRead": False,
                "tsSent": "2026-07-15T00:00:00Z",
                "senderId": "actor",
                "sender": SENDER,
            },
            "receiver": "u1",
        }
        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=actor",
            headers={"Authorization": "Bearer tok"},
        )

        client.emit(
            "members_added_notice",
            {"target_kind": "project", "target_name": "Apollo", "receiver_ids": ["u1"]},
        )

        pushed = mock_send.call_args_list[0].args[0]["data"]
        self.assertEqual(pushed["senderId"], "actor")
        self.assertEqual(pushed["sender"], SENDER)
        client.disconnect()


if __name__ == "__main__":
    unittest.main()

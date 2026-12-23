"""genos-api may refuse to answer an Inbox request (MIP-3461).

A request is answered once: a second Approve or Reject, from a card that is out of date, gets a
409, which `http_request_with_token` returns as `{"error": ...}`. The handler must not read
that as the answered item. It tells the sender's client, has the app read its Inbox again, and
sends no card built from the error.

The clients are real Socket.IO test clients, so an exception in a handler fails the test.
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO, join_room

from socketio_events.approve_join_gm_request_handlers import (
    register_approve_join_gm_request_events,
)
from socketio_events.approve_join_project_request_handlers import (
    register_approve_join_project_request_events,
)
from socketio_events.approve_join_team_request_handlers import (
    register_approve_join_team_request_events,
)
from socketio_events.note_access_request_handlers import (
    register_approve_note_access_request_events,
)
from socketio_events.reject_request_handlers import register_reject_request_events
from utils.verified_identity import VerifiedUser

REFUSED = {"error": "409 Client Error: Conflict for url: http://api/inbox/"}
NOTICE = {"data": {"itemBody": [], "itemType": 0, "isRead": False, "tsSent": "t"}}
TEAM = "socketio_events.approve_join_team_request_handlers"

# event, module, registrar, what genos-api answers to the approval call
APPROVALS = (
    (
        "approve_join_team_request",
        TEAM,
        register_approve_join_team_request_events,
        {"attendee": "requester"},
    ),
    (
        "approve_join_project_request",
        "socketio_events.approve_join_project_request_handlers",
        register_approve_join_project_request_events,
        {"attendee": "requester", "project": 5, "projectName": "P"},
    ),
    (
        "approve_join_gm_request",
        "socketio_events.approve_join_gm_request_handlers",
        register_approve_join_gm_request_events,
        {"attendee": "requester", "gmId": "c9", "gmName": "G"},
    ),
    (
        "approve_note_access_request",
        "socketio_events.note_access_request_handlers",
        register_approve_note_access_request_events,
        {"attendee": "requester", "noteTitle": "N"},
    ),
)

REJECTIONS = (
    "reject_join_team_request",
    "reject_join_project_request",
    "reject_join_gm_request",
    "reject_note_access_request",
)


class RefusedAnswerTest(unittest.TestCase):
    def _run(self, event, module, register, answers):
        app = Flask(__name__)
        app.config["SECRET_KEY"] = "test-secret"
        app.config["TESTING"] = True
        sio = SocketIO(app, cors_allowed_origins="*")
        register(sio)

        @sio.on("connect", namespace="/v3")
        def join_user_room(auth=None):
            join_room("user:u1")

        kwargs = {
            "query_string": "userId=u1&teamId=t1",
            "headers": {"Authorization": "Bearer tok"},
        }
        patches = [
            patch(f"{module}.send"),
            patch(f"{module}.http_request_with_token", side_effect=answers),
        ]
        if module == TEAM:
            patches += [
                patch(f"{module}.resolve_verified_user", return_value=VerifiedUser("u1", "n", "e")),
                patch(f"{module}.resolve_team_name", return_value="Team"),
            ]
        mocks = [p.start() for p in patches]
        try:
            client = sio.test_client(app, **kwargs)
            v3 = sio.test_client(app, namespace="/v3", **kwargs)
            client.emit(event, {"item_id": 7})
            received = client.get_received()
            nudged = v3.get_received("/v3")
            client.disconnect()
            v3.disconnect(namespace="/v3")
        finally:
            for p in patches:
                p.stop()
        send, http = mocks[0], mocks[1]
        return send, http, received, nudged

    def _assert_told(self, received, nudged):
        self.assertEqual([m["name"] for m in received], ["request_error"])
        self.assertEqual(received[0]["args"][0]["itemId"], 7)
        self.assertEqual([m["name"] for m in nudged], ["inbox.changed"])
        self.assertEqual(nudged[0]["args"][0], {"teamId": "t1"})

    def test_a_refused_rejection_sends_no_card_and_no_notice(self):
        module = "socketio_events.reject_request_handlers"
        for event in REJECTIONS:
            with self.subTest(event=event):
                send, http, received, nudged = self._run(
                    event, module, register_reject_request_events, [REFUSED]
                )

                self._assert_told(received, nudged)
                send.assert_not_called()
                self.assertEqual(http.call_count, 1)

    def test_a_refused_approval_stops_there(self):
        for event, module, register, _ in APPROVALS:
            with self.subTest(event=event):
                send, http, received, nudged = self._run(event, module, register, [REFUSED])

                self._assert_told(received, nudged)
                send.assert_not_called()
                self.assertEqual(http.call_count, 1)

    def test_a_refused_update_after_an_approval_sends_the_approver_no_card(self):
        for event, module, register, approved in APPROVALS:
            with self.subTest(event=event):
                send, _, received, nudged = self._run(
                    event, module, register, [approved, NOTICE, REFUSED]
                )

                self._assert_told(received, nudged)
                # The requester's notice had already gone out; nothing goes to the approver.
                self.assertEqual([c.kwargs["to"] for c in send.call_args_list], ["requester"])


if __name__ == "__main__":
    unittest.main()

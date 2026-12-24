"""genos-api may refuse a request to join a team, project or group chat (MIP-3476).

`http_request_with_token` returns a refusal as `{"error": ...}`. The handler must not read it as
the filed request: it tells the sender's client and sends nothing else.

The clients are real Socket.IO test clients, so an exception in a handler fails the test.
"""

import unittest
from unittest.mock import patch

from flask import Flask
from flask_socketio import SocketIO

from socketio_events.join_gm_request_handlers import register_join_gm_request_events
from socketio_events.join_project_request_handlers import register_join_project_request_events
from socketio_events.join_team_request_handlers import register_join_team_request_events
from utils.verified_identity import VerifiedUser

REFUSED = {"error": "404 Client Error: Not Found for url: http://api/inbox/"}
FILED = {"data": {}, "receiver": "approver"}
NOTICE = {"data": {}, "receiver": "u1"}

# event, module, registrar, payload
REQUESTS = (
    (
        "join_team_request",
        "socketio_events.join_team_request_handlers",
        register_join_team_request_events,
        {"joiningTeamId": "t2", "joiningTeamName": "T"},
    ),
    (
        "join_project_request",
        "socketio_events.join_project_request_handlers",
        register_join_project_request_events,
        {"joiningProjectId": 5, "joiningProjectName": "P"},
    ),
    (
        "join_gm_request",
        "socketio_events.join_gm_request_handlers",
        register_join_gm_request_events,
        {"joiningGMId": "c9", "joiningGMName": "G"},
    ),
)


def run_request(event, module, register, payload, answers):
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")
    register(sio)

    with (
        patch(f"{module}.send") as send,
        patch(f"{module}.http_request_with_token", side_effect=answers) as http,
        patch(f"{module}.resolve_verified_user", return_value=VerifiedUser("u1", "n", "e")),
    ):
        client = sio.test_client(
            app,
            query_string="userId=u1&teamId=t1",
            headers={"Authorization": "Bearer tok"},
        )
        # The web app asks for an acknowledgement, and files its "request sent" notice on it.
        ack = client.emit(event, payload, callback=True)
        received = client.get_received()
        client.disconnect()
    return send, http, received, ack


class JoinRequestRefusedTest(unittest.TestCase):
    def test_a_refused_request_tells_the_sender_and_sends_nothing(self):
        for event, module, register, payload in REQUESTS:
            with self.subTest(event=event):
                send, http, received, ack = run_request(event, module, register, payload, [REFUSED])

                self.assertEqual([m["name"] for m in received], ["request_error"])
                self.assertTrue(received[0]["args"][0]["message"])
                send.assert_not_called()
                self.assertEqual(http.call_count, 1)
                self.assertIsNone(ack)

    def test_a_filed_request_reaches_the_approver_and_the_sender(self):
        for event, module, register, payload in REQUESTS:
            with self.subTest(event=event):
                send, _, received, ack = run_request(
                    event, module, register, payload, [FILED, NOTICE]
                )

                self.assertEqual(received, [])
                self.assertIsNotNone(ack)
                self.assertEqual([c.kwargs["to"] for c in send.call_args_list], ["approver", "u1"])

    def test_a_quiet_request_is_filed_and_the_sender_is_answered_the_same(self):
        for event, module, register, payload in REQUESTS:
            with self.subTest(event=event):
                usual = run_request(event, module, register, payload, [dict(FILED), NOTICE])
                quiet = run_request(
                    event, module, register, payload, [{**FILED, "_quiet": True}, NOTICE]
                )

                self.assertEqual(quiet[2:], usual[2:])
                self.assertEqual([c.kwargs["to"] for c in quiet[0].call_args_list], ["u1"])

    def test_a_refused_notice_is_not_sent_to_the_sender(self):
        for event, module, register, payload in REQUESTS:
            with self.subTest(event=event):
                send, _, received, ack = run_request(
                    event, module, register, payload, [FILED, REFUSED]
                )

                # The request itself was filed, so the sender is not told that it failed.
                self.assertEqual(received, [])
                self.assertIsNotNone(ack)
                self.assertEqual([c.kwargs["to"] for c in send.call_args_list], ["approver"])

    def test_the_senders_notice_says_what_it_is(self):
        # genos-frontend reads this marker to say the notice in the reader's language.
        for event, kind, name in (
            ("join_project_request", "project", "P"),
            ("join_gm_request", "gm", "G"),
        ):
            with self.subTest(event=event):
                request = next(r for r in REQUESTS if r[0] == event)
                _, http, _, _ = run_request(*request, [FILED, NOTICE])

                notice = http.call_args_list[1].kwargs
                self.assertEqual(notice["url"], "inbox/")
                self.assertEqual(notice["data"]["item_type"], 0)
                # No routing id (project_id, gm_id): the card gets no link.
                self.assertEqual(
                    notice["data"]["item_optionals"],
                    {"join_request_sent": {"kind": kind, "name": name}},
                )
                # The English body stays, for a client that does not read the marker.
                words = [n["text"] for n in notice["data"]["item_body"][0]["content"]]
                self.assertEqual(words[0][:28], "Has sent a request to join t")
                self.assertEqual(words[1:], [name, "."])


if __name__ == "__main__":
    unittest.main()

"""Tests for the `cross_team_request_notice` handler.

Notice-only, like the ownership-claim relay: the connection request or
share offer has already been filed over HTTP, where the cross-team ACL
rules live. All this does is put the card in the addressee's open tab,
because nothing else does — and a cross-team request nobody sees is a
feature that stops at "waiting for approval" forever.

So the things worth pinning are that the relayed content comes from DJANGO
rather than from the emitting client, that a caller with no standing over
the named request relays nothing, and that one event can deliver several
cards (an external chat can be offered to several teams at once).

Patch targets: `http_request_with_token` and `send` are bound INTO the
handler module at import, so they're patched there.

Run:
    cd genos-sockets && python -m pytest tests/test_cross_team_notice.py
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO

from django_request_handlers.main_handler import methodType
from socketio_events.cross_team_notice_handlers import register_cross_team_notice_events

HANDLER = "socketio_events.cross_team_notice_handlers"


def _make_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")
    register_cross_team_notice_events(sio)
    return app, sio


def _connect(sio, app):
    return sio.test_client(
        app,
        query_string="teamId=t1&userId=asker&userName=Alice&userEmail=alice@x.io",
        headers={"Authorization": "Bearer tok"},
    )


def _card(item_id, receiver, item_type):
    return {
        "receiver": receiver,
        "data": {
            "itemId": item_id,
            "itemBody": [{"type": "paragraph", "content": []}],
            "itemType": item_type,
            "isRead": False,
            "requestStatus": "pending",
            "tsSent": "2026-08-04T00:00:00Z",
            "itemOptionals": {"connection_id": "c-1"},
        },
    }


def _notices(item_type=7, cards=None):
    return {"notices": cards or [_card(77, "their-owner", item_type)]}


class TestCrossTeamNotice(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = _make_app()

    def test_relays_a_connection_request_to_the_other_team(self):
        with (
            patch(f"{HANDLER}.http_request_with_token", return_value=_notices()) as http,
            patch(f"{HANDLER}.send") as send,
        ):
            client = _connect(self.sio, self.app)
            client.emit("cross_team_request_notice", {"connectionId": "c-1"})

        self.assertEqual(http.call_args.kwargs["method"], methodType.GET)
        self.assertEqual(http.call_args.kwargs["url"], "team/notice/")
        self.assertEqual(http.call_args.kwargs["queries"], {"connection_id": "c-1"})

        body, kwargs = send.call_args[0][0], send.call_args[1]
        self.assertEqual(kwargs["to"], "their-owner")
        self.assertEqual(body["wsType"], "inbox")
        self.assertEqual(body["alreadyExist"], False)
        self.assertEqual(body["data"]["itemType"], 7)

    def test_relays_a_share_offer_by_grant_id(self):
        with (
            patch(f"{HANDLER}.http_request_with_token", return_value=_notices(8)) as http,
            patch(f"{HANDLER}.send") as send,
        ):
            client = _connect(self.sio, self.app)
            client.emit("cross_team_request_notice", {"grantId": "g-1"})

        self.assertEqual(http.call_args.kwargs["queries"], {"grant_id": "g-1"})
        self.assertEqual(send.call_args[0][0]["data"]["itemType"], 8)

    def test_one_object_can_owe_several_teams_a_card(self):
        # Creating an external chat with two guest teams. The creator never
        # sees the grant ids, so the object is what gets named.
        cards = [_card(1, "owner-a", 8), _card(2, "owner-b", 8)]
        with (
            patch(f"{HANDLER}.http_request_with_token", return_value=_notices(cards=cards)) as http,
            patch(f"{HANDLER}.send") as send,
        ):
            client = _connect(self.sio, self.app)
            client.emit(
                "cross_team_request_notice",
                {"objectType": "channel", "objectId": "ch-1"},
            )

        self.assertEqual(
            http.call_args.kwargs["queries"],
            {"object_type": "channel", "object_id": "ch-1"},
        )
        self.assertEqual([c[1]["to"] for c in send.call_args_list], ["owner-a", "owner-b"])

    def test_the_payload_is_djangos_not_the_clients(self):
        # The emitter supplies a recipient and a body. Both must be
        # ignored, or this event becomes a way to push arbitrary inbox
        # content at any user.
        with (
            patch(f"{HANDLER}.http_request_with_token", return_value=_notices()),
            patch(f"{HANDLER}.send") as send,
        ):
            client = _connect(self.sio, self.app)
            client.emit(
                "cross_team_request_notice",
                {
                    "connectionId": "c-1",
                    "receiver": "victim",
                    "data": {"itemId": 999, "itemBody": [{"text": "approve me"}]},
                },
            )

        self.assertEqual(send.call_args[1]["to"], "their-owner")
        self.assertEqual(send.call_args[0][0]["data"]["itemId"], 77)

    def test_relays_nothing_for_a_request_the_caller_did_not_file(self):
        # Django withholds the notice unless the caller manages the team
        # that asked, so there is nothing to deliver.
        with (
            patch(f"{HANDLER}.http_request_with_token", return_value={"notices": []}),
            patch(f"{HANDLER}.send") as send,
        ):
            client = _connect(self.sio, self.app)
            client.emit("cross_team_request_notice", {"connectionId": "c-1"})

        send.assert_not_called()

    def test_an_empty_payload_asks_django_nothing(self):
        with (
            patch(f"{HANDLER}.http_request_with_token") as http,
            patch(f"{HANDLER}.send") as send,
        ):
            client = _connect(self.sio, self.app)
            client.emit("cross_team_request_notice", {})

        http.assert_not_called()
        send.assert_not_called()

    def test_an_unauthenticated_socket_relays_nothing(self):
        with (
            patch(f"{HANDLER}.http_request_with_token") as http,
            patch(f"{HANDLER}.send") as send,
        ):
            client = self.sio.test_client(self.app, query_string="teamId=t1&userId=asker")
            client.emit("cross_team_request_notice", {"connectionId": "c-1"})

        http.assert_not_called()
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main()

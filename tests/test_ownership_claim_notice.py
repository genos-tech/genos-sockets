"""Tests for the `ownership_claim_notice` handler.

This handler is NOTICE-only: the claim has already been filed over HTTP,
where its guards live in a locked Django transaction. All this does is
deliver the card to the owner's open tab, because — unlike request types
1-4 — nothing else does, and the owner's silence is what later
authorises the takeover.

So the two things worth pinning are that the relayed content comes from
DJANGO rather than from the emitting client, and that a user who did not
file the claim can't make it relay anything.

Patch targets: `http_request_with_token` and `send` are bound INTO the
handler module at import, so they're patched there.

Run:
    cd genos-sockets && python -m pytest tests/test_ownership_claim_notice.py
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO

from django_request_handlers.main_handler import methodType
from socketio_events.ownership_claim_notice_handlers import (
    register_ownership_claim_notice_events,
)

HANDLER = "socketio_events.ownership_claim_notice_handlers"


def _make_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")
    register_ownership_claim_notice_events(sio)
    return app, sio


def _connect(sio, app):
    return sio.test_client(
        app,
        query_string="teamId=t1&userId=claimant&userName=Alice&userEmail=alice@x.io",
        headers={"Authorization": "Bearer tok"},
    )


def _status(with_notice=True):
    claim = {
        "itemId": 42,
        "deadline": "2026-08-29T00:00:00Z",
        "status": "pending",
        "isMine": with_notice,
        "claimantId": "claimant",
        "canFinalize": False,
    }
    if with_notice:
        # Django returns this only to the person who filed the claim.
        claim["notice"] = {
            "receiver": "owner-1",
            "data": {
                "itemId": 42,
                "itemBody": [{"type": "paragraph"}],
                "itemType": 5,
                "isRead": False,
                "requestStatus": "pending",
                "tsSent": "2026-07-30T00:00:00Z",
                "itemOptionals": {"deadline": "2026-08-29T00:00:00Z"},
            },
        }
    return {"claim": claim, "canRequest": False, "retryAfter": None, "responseDays": 30}


class TestOwnershipClaimNotice(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = _make_app()

    def test_relays_the_claim_to_the_owner(self):
        with (
            patch(f"{HANDLER}.http_request_with_token", return_value=_status()) as http,
            patch(f"{HANDLER}.send") as send,
        ):
            client = _connect(self.sio, self.app)
            client.emit("ownership_claim_notice", {"teamId": "t1"})

        # It ASKS Django rather than trusting the emitter.
        self.assertEqual(http.call_args.kwargs["method"], methodType.GET)
        self.assertEqual(http.call_args.kwargs["url"], "team/ownership-claim/")

        body, kwargs = send.call_args[0][0], send.call_args[1]
        self.assertEqual(kwargs["to"], "owner-1")
        self.assertEqual(body["wsType"], "inbox")
        self.assertEqual(body["alreadyExist"], False)
        self.assertEqual(body["data"]["itemId"], 42)
        self.assertEqual(body["data"]["itemType"], 5)

    def test_the_payload_is_djangos_not_the_clients(self):
        # The emitter supplies a recipient and a body. Both must be
        # ignored, or this event becomes a way to push arbitrary inbox
        # content at any user.
        with (
            patch(f"{HANDLER}.http_request_with_token", return_value=_status()),
            patch(f"{HANDLER}.send") as send,
        ):
            client = _connect(self.sio, self.app)
            client.emit(
                "ownership_claim_notice",
                {
                    "teamId": "t1",
                    "receiver": "victim",
                    "data": {"itemId": 999, "itemBody": [{"text": "you are fired"}]},
                },
            )

        self.assertEqual(send.call_args[1]["to"], "owner-1")
        self.assertEqual(send.call_args[0][0]["data"]["itemId"], 42)

    def test_relays_nothing_for_someone_elses_claim(self):
        # Django omits `notice` unless the caller filed the claim, so an
        # ineligible user has nothing to relay.
        with (
            patch(f"{HANDLER}.http_request_with_token", return_value=_status(with_notice=False)),
            patch(f"{HANDLER}.send") as send,
        ):
            client = _connect(self.sio, self.app)
            client.emit("ownership_claim_notice", {"teamId": "t1"})

        send.assert_not_called()

    def test_relays_nothing_when_no_claim_is_open(self):
        no_claim = {"claim": None, "canRequest": True, "retryAfter": None, "responseDays": 30}
        with (
            patch(f"{HANDLER}.http_request_with_token", return_value=no_claim),
            patch(f"{HANDLER}.send") as send,
        ):
            client = _connect(self.sio, self.app)
            client.emit("ownership_claim_notice", {"teamId": "t1"})

        send.assert_not_called()

    def test_a_missing_team_id_asks_django_nothing(self):
        with (
            patch(f"{HANDLER}.http_request_with_token") as http,
            patch(f"{HANDLER}.send") as send,
        ):
            client = _connect(self.sio, self.app)
            client.emit("ownership_claim_notice", {})

        http.assert_not_called()
        send.assert_not_called()

    def test_an_unauthenticated_socket_relays_nothing(self):
        with (
            patch(f"{HANDLER}.http_request_with_token") as http,
            patch(f"{HANDLER}.send") as send,
        ):
            client = self.sio.test_client(
                self.app, query_string="teamId=t1&userId=claimant"
            )  # no Authorization header
            client.emit("ownership_claim_notice", {"teamId": "t1"})

        http.assert_not_called()
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main()

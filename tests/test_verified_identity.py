"""A name or email in the connect URL never reaches another user's card (MIP-732).

The frontend used to send `userName`, `userEmail` and `teamName` in the Socket.IO
query string, and ten handlers copied them into inbox items and join requests
that other people read. A client could write anything there. The handlers now
ask genos-api who the TOKEN belongs to, so these tests connect as someone else
in the URL and assert that the card names the person the token resolves to.

Patch targets: `http_request_with_token` and `send` are bound into each handler
module at import, so they are patched there. The identity lookup is patched at
the handler's own import of it.
"""

import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO

from socketio_events.approve_join_team_request_handlers import (
    register_approve_join_team_request_events,
)
from socketio_events.join_gm_request_handlers import register_join_gm_request_events
from socketio_events.join_project_request_handlers import (
    register_join_project_request_events,
)
from socketio_events.join_team_request_handlers import register_join_team_request_events
from utils import verified_identity
from utils.verified_identity import VerifiedUser

# What the URL CLAIMS, as an attacker would write it.
SPOOF_QS = (
    "teamId=t1&userId=real&userName=Mallory%20Impostor"
    "&userEmail=mallory@evil.test&teamName=Evil%20Corp"
)
REAL = VerifiedUser(user_id="real", name="Real Person", email="real@x.io")


def _app(register):
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")
    register(sio)
    return app, sio


def _client(app, sio, qs=SPOOF_QS):
    return sio.test_client(app, query_string=qs, headers={"Authorization": "Bearer tok"})


def _posted_text(mock_http):
    """Everything the handler posted to genos-api, as one searchable string."""
    return json.dumps([c.kwargs.get("data") for c in mock_http.call_args_list], default=str)


def _inbox_ok():
    return {"receiver": "owner", "data": {"itemId": 1, "itemBody": [], "itemType": 1}}


class JoinRequestsUseTheTokensIdentity(unittest.TestCase):
    CASES = (
        (
            "join_team_request",
            "socketio_events.join_team_request_handlers",
            register_join_team_request_events,
            {"joiningTeamId": "t9", "joiningTeamName": "Target Team"},
        ),
        (
            "join_project_request",
            "socketio_events.join_project_request_handlers",
            register_join_project_request_events,
            {"joiningProjectId": 5, "joiningProjectName": "Target Project"},
        ),
        (
            "join_gm_request",
            "socketio_events.join_gm_request_handlers",
            register_join_gm_request_events,
            {"joiningGMId": "c9", "joiningGMName": "Target Group"},
        ),
    )

    def _run(self, event, module, register, payload, resolved):
        app, sio = _app(register)
        with (
            patch(f"{module}.send"),
            patch(f"{module}.resolve_verified_user", return_value=resolved),
            patch(f"{module}.http_request_with_token", return_value=_inbox_ok()) as http,
        ):
            client = _client(app, sio)
            client.emit(event, payload)
            received = client.get_received()
            client.disconnect()
        return http, received

    def test_a_spoofed_name_and_email_never_reach_the_card(self):
        for event, module, register, payload in self.CASES:
            with self.subTest(event=event):
                http, _ = self._run(event, module, register, payload, REAL)

                posted = _posted_text(http)
                self.assertIn("Real Person", posted)
                self.assertIn("real@x.io", posted)
                self.assertNotIn("Mallory", posted)
                self.assertNotIn("mallory@evil.test", posted)

    def test_when_the_token_cannot_be_resolved_nothing_is_posted(self):
        """Fail closed: no fallback to what the URL says."""
        for event, module, register, payload in self.CASES:
            with self.subTest(event=event):
                http, received = self._run(event, module, register, payload, None)

                self.assertEqual(http.call_count, 0)
                self.assertEqual([m["name"] for m in received], ["auth_error"])


class ApproveUsesTheVerifiedTeamName(unittest.TestCase):
    MODULE = "socketio_events.approve_join_team_request_handlers"

    def _run(self, team_name, user=REAL):
        app, sio = _app(register_approve_join_team_request_events)
        join = {"attendee": "requester"}
        inbox = {"data": {"itemId": 99, "itemBody": [], "itemType": 0, "isRead": False, "tsSent": "t"}}
        handled = {
            "item_body": [],
            "item_type": 1,
            "is_read": True,
            "request_status": "approved",
            "ts_created_at": "t",
        }
        with (
            patch(f"{self.MODULE}.send"),
            patch(f"{self.MODULE}.resolve_verified_user", return_value=user),
            patch(f"{self.MODULE}.resolve_team_name", return_value=team_name),
            patch(
                f"{self.MODULE}.http_request_with_token", side_effect=[join, inbox, handled, handled, handled]
            ) as http,
        ):
            client = _client(app, sio)
            client.emit("approve_join_team_request", {"item_id": 7})
            received = client.get_received()
            client.disconnect()
        return http, received

    def test_the_url_team_name_never_reaches_the_requester(self):
        http, _ = self._run("Real Team")

        posted = _posted_text(http)
        self.assertIn("Real Team", posted)
        self.assertNotIn("Evil Corp", posted)

    def test_a_team_the_approver_is_not_in_is_refused_not_approved_under_a_made_up_name(self):
        http, received = self._run(None)

        self.assertEqual(http.call_count, 0)
        self.assertEqual([m["name"] for m in received], ["auth_error"])


class ResolverTests(unittest.TestCase):
    """`resolve_verified_user` / `resolve_team_name` against a fake genos-api."""

    def _http(self, response):
        return patch.object(verified_identity, "http_request_with_token", return_value=response)

    def test_a_valid_token_gives_its_own_name_and_email(self):
        with self._http({"id": 5, "username": "Ann", "email": "ann@x.io"}):
            self.assertEqual(
                verified_identity.resolve_verified_user("tok"),
                VerifiedUser(user_id="5", name="Ann", email="ann@x.io"),
            )

    def test_every_kind_of_failure_is_none(self):
        for response in (
            {"error": "401 Unauthorized"},
            {"username": "no id"},
            {"id": ""},
            None,
            [],
            "text",
        ):
            with self.subTest(response=response), self._http(response):
                self.assertIsNone(verified_identity.resolve_verified_user("tok"))

    def test_no_token_asks_nobody(self):
        with self._http({"id": 1}) as http:
            self.assertIsNone(verified_identity.resolve_verified_user(None))
            self.assertIsNone(verified_identity.resolve_verified_user(""))
        http.assert_not_called()

    def test_a_missing_name_or_email_is_an_empty_string_not_the_word_none(self):
        with self._http({"id": 5}):
            user = verified_identity.resolve_verified_user("tok")
        self.assertEqual((user.name, user.email), ("", ""))

    def test_it_never_goes_through_the_token_blind_cache(self):
        """`cached_get` leaves the token out of its key, so a cached `user/me/`
        would serve one person's identity to another."""
        import inspect

        source = inspect.getsource(verified_identity)
        self.assertNotIn("cached_get(", source)

    def test_team_name_for_a_team_the_user_belongs_to(self):
        teams = [{"teamId": "t1", "teamName": "One"}, {"teamId": "t2", "teamName": "Two"}]
        with self._http(teams):
            self.assertEqual(verified_identity.resolve_team_name("tok", "5", "t2"), "Two")

    def test_no_team_name_for_a_team_the_user_is_not_in(self):
        with self._http([{"teamId": "t1", "teamName": "One"}]):
            self.assertIsNone(verified_identity.resolve_team_name("tok", "5", "other"))

    def test_team_name_is_asked_for_the_verified_user_not_a_claimed_one(self):
        with self._http([]) as http:
            verified_identity.resolve_team_name("tok", "verified-id", "t1")
        self.assertEqual(http.call_args.kwargs["queries"], {"user_id": "verified-id"})

    def test_team_name_failures_are_none(self):
        for response in ({"error": "x"}, None, "x", [{"teamId": "t1", "teamName": ""}]):
            with self.subTest(response=response), self._http(response):
                self.assertIsNone(verified_identity.resolve_team_name("tok", "5", "t1"))


class NoHandlerReadsIdentityFromTheUrl(unittest.TestCase):
    def test_no_handler_reads_a_name_email_or_team_name_from_request_args(self):
        """The acceptance criterion, held as a test: a new handler that copies
        one of these out of the URL again fails here."""
        import re
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        offenders = []
        for folder in ("socketio_events", "socketio_events_v3"):
            for path in (root / folder).glob("*.py"):
                text = path.read_text()
                for match in re.finditer(
                    r"request\.args\.get\(\s*[\"'](userName|userEmail|teamName)[\"']", text
                ):
                    offenders.append(f"{path.name}: {match.group(1)}")
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()

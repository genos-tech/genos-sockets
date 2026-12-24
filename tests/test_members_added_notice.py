"""Tests for the `members_added_notice` handler.

This handler is NOTICE-only: the client has already performed the add via
the primitive that owns that membership (`POST project/join/` for a
project, the v3 `channel.member.add` event for a GM). All this does is
create the inbox card and deliver it live. So the things worth pinning are
"who gets a card" and "what does the card say" — never membership.

Patch targets: `http_request_with_token` and `send` are bound INTO the
handler module at import, so they're patched there.

Run:
    cd genos-sockets && python -m pytest tests/test_members_added_notice.py
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO

from django_request_handlers.main_handler import methodType
from socketio_events.members_added_notice_handlers import (
    register_members_added_notice_events,
)
from utils.verified_identity import VerifiedUser

HANDLER = "socketio_events.members_added_notice_handlers"


def _make_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")
    register_members_added_notice_events(sio)
    return app, sio


def _connect(sio, app):
    # The URL still carries a name and an email, as an old client sends them. They
    # are ignored (MIP-732): the identity below is what the token says.
    return sio.test_client(
        app,
        query_string="teamId=t1&userId=actor&userName=Alice&userEmail=alice@x.io",
        headers={"Authorization": "Bearer tok"},
    )


ALICE = VerifiedUser(user_id="actor", name="Alice", email="alice@x.io")


def _as_alice():
    """The token resolves to Alice, whatever the URL says."""
    return patch(f"{HANDLER}.resolve_verified_user", return_value=ALICE)


def _inbox_response(item_id, already_exist=False):
    return {
        "wsType": "inbox",
        "alreadyExist": already_exist,
        "data": {
            "itemId": item_id,
            "itemBody": [{"type": "paragraph"}],
            "itemType": 0,
            "isRead": False,
            "tsSent": "2026-07-15T00:00:00Z",
        },
        "receiver": "u1",
    }


def _inbox_posts(mock_http):
    return [c for c in mock_http.call_args_list if c.kwargs.get("url") == "inbox/"]


class TestMembersAddedNotice(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = _make_app()
        self.resolver = _as_alice().start()
        self.addCleanup(patch.stopall)

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_posts_a_type0_notice_and_sends_it_to_each_added_member(self, mock_http, mock_send):
        mock_http.side_effect = [_inbox_response(11), _inbox_response(12)]
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {"target_kind": "project", "target_name": "Apollo", "receiver_ids": ["u1", "u2"]},
        )

        posts = _inbox_posts(mock_http)
        self.assertEqual(len(posts), 2)
        for post in posts:
            self.assertEqual(post.kwargs["method"], methodType.POST)
            # item_type 0 => plain activity card. The FE's ITEM_TYPE_CONFIG
            # has no key 0, so it renders with no approve/reject buttons.
            self.assertEqual(post.kwargs["data"]["item_type"], 0)
            self.assertEqual(post.kwargs["data"]["sender_id"], "actor")
        self.assertEqual([p.kwargs["data"]["receiver_id"] for p in posts], ["u1", "u2"])

        # Live delivery to each added member's room — the whole reason this
        # goes through sockets rather than a direct FE POST to `inbox/`.
        self.assertEqual(mock_send.call_count, 2)
        self.assertEqual([c.kwargs["to"] for c in mock_send.call_args_list], ["u1", "u2"])
        self.assertEqual(mock_send.call_args_list[0].args[0]["wsType"], "inbox")
        self.assertEqual(mock_send.call_args_list[0].args[0]["data"]["itemId"], 11)
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_project_notice_carries_the_routing_ids(self, mock_http, mock_send):
        """So the card can link to the project it names.

        Reuses the exact keys the join-REQUEST handlers store, so the FE
        resolves requests and activities through one path.
        """
        mock_http.side_effect = [_inbox_response(11)]
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {
                "target_kind": "project",
                "target_id": 42,
                "target_name": "Apollo",
                "receiver_ids": ["u1"],
            },
        )

        post = _inbox_posts(mock_http)[0]
        self.assertEqual(
            post.kwargs["data"]["item_optionals"],
            {"project_id": 42, "project_name": "Apollo"},
        )
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_gm_notice_carries_the_channel_uuid(self, mock_http, mock_send):
        """A GM's id is the v3 Channel UUID, NOT a legacy integer."""
        mock_http.side_effect = [_inbox_response(11)]
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {
                "target_kind": "gm",
                "target_id": "gm-channel-uuid",
                "target_name": "Squad",
                "receiver_ids": ["u1"],
            },
        )

        post = _inbox_posts(mock_http)[0]
        self.assertEqual(
            post.kwargs["data"]["item_optionals"],
            {"gm_id": "gm-channel-uuid", "gm_name": "Squad"},
        )
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_live_payload_carries_the_optionals_too(self, mock_http, mock_send):
        """The client stores the `send()` body verbatim.

        Omitting them here would leave the live card unlinked until the next
        full refetch — live and refetched would disagree.
        """
        mock_http.side_effect = [_inbox_response(11)]
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {
                "target_kind": "project",
                "target_id": 42,
                "target_name": "Apollo",
                "receiver_ids": ["u1"],
            },
        )

        sent = mock_send.call_args_list[0].args[0]
        self.assertEqual(
            sent["data"]["itemOptionals"], {"project_id": 42, "project_name": "Apollo"}
        )
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_a_client_that_sends_no_target_id_still_gets_a_notice(self, mock_http, mock_send):
        """`target_id` is new — an older client omits it.

        The notice must still be created and delivered, just unlinked. It must
        never become a requirement.
        """
        mock_http.side_effect = [_inbox_response(11)]
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {"target_kind": "project", "target_name": "Apollo", "receiver_ids": ["u1"]},
        )

        posts = _inbox_posts(mock_http)
        self.assertEqual(len(posts), 1)
        self.assertIsNone(posts[0].kwargs["data"]["item_optionals"])
        self.assertEqual(mock_send.call_count, 1)
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_card_names_the_actor_and_the_target(self, mock_http, mock_send):
        mock_http.side_effect = [_inbox_response(11)]
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {"target_kind": "project", "target_name": "Apollo", "receiver_ids": ["u1"]},
        )

        body = _inbox_posts(mock_http)[0].kwargs["data"]["item_body"]
        content = body[0]["content"]
        # A mention node carries the "who" — the in-app toast's
        # `extractInboxText` reads mention nodes to recover it.
        self.assertEqual(content[0]["type"], "mention")
        self.assertEqual(content[0]["props"]["userId"], "actor")
        self.assertEqual(content[0]["props"]["userName"], "Alice")
        self.assertIn("added you to the project", content[1]["text"])
        self.assertEqual(content[2]["text"], "Apollo")
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_gm_card_says_group(self, mock_http, mock_send):
        mock_http.side_effect = [_inbox_response(11)]
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {"target_kind": "gm", "target_name": "Squad", "receiver_ids": ["u1"]},
        )

        content = _inbox_posts(mock_http)[0].kwargs["data"]["item_body"][0]["content"]
        self.assertIn("added you to the group", content[1]["text"])
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_never_notifies_the_actor_about_their_own_action(self, mock_http, mock_send):
        mock_http.side_effect = [_inbox_response(11)]
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {"target_kind": "gm", "target_name": "Squad", "receiver_ids": ["actor", "u1"]},
        )

        posts = _inbox_posts(mock_http)
        self.assertEqual([p.kwargs["data"]["receiver_id"] for p in posts], ["u1"])
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_skips_the_send_when_the_notice_already_existed(self, mock_http, mock_send):
        # `inbox/` dedupes and SKIPS serializer.save() on a hit, so itemId
        # comes back None. There's nothing new to deliver — sending would
        # push a null-id payload.
        mock_http.side_effect = [_inbox_response(None, already_exist=True)]
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {"target_kind": "gm", "target_name": "Squad", "receiver_ids": ["u1"]},
        )

        self.assertEqual(len(_inbox_posts(mock_http)), 1)
        mock_send.assert_not_called()
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_a_quiet_notice_is_filed_and_not_sent(self, mock_http, mock_send):
        mock_http.side_effect = [{**_inbox_response(11), "_quiet": True}, _inbox_response(12)]
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {"target_kind": "gm", "target_name": "Squad", "receiver_ids": ["u1", "u2"]},
        )

        self.assertEqual([c.kwargs["to"] for c in mock_send.call_args_list], ["u2"])
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_one_failing_receiver_does_not_cost_the_others_their_notice(self, mock_http, mock_send):
        mock_http.side_effect = [RuntimeError("boom"), _inbox_response(12)]
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {"target_kind": "project", "target_name": "Apollo", "receiver_ids": ["u1", "u2"]},
        )

        self.assertEqual(mock_send.call_count, 1)
        self.assertEqual(mock_send.call_args_list[0].kwargs["to"], "u2")
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_survives_the_error_dict_that_a_rejected_POST_actually_returns(
        self, mock_http, mock_send
    ):
        # `http_request_with_token` SWALLOWS HTTP errors and returns
        # `{"error": ...}` instead of raising (main_handler.py) — so the
        # try/except catches nothing and this shape reaches the send-body
        # construction. It used to KeyError there and kill the loop, so u2
        # lost its notice because u1's POST was rejected. Caught by driving
        # the live server with a bad token; the original mock only ever
        # returned the success shape or raised, which the real function
        # never does.
        mock_http.side_effect = [
            {"error": "401 Client Error: Unauthorized"},
            _inbox_response(12),
        ]
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {"target_kind": "project", "target_name": "Apollo", "receiver_ids": ["u1", "u2"]},
        )

        # u1 is skipped, u2 still gets its card.
        self.assertEqual(mock_send.call_count, 1)
        self.assertEqual(mock_send.call_args_list[0].kwargs["to"], "u2")
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_survives_a_non_dict_response(self, mock_http, mock_send):
        mock_http.side_effect = [None]
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {"target_kind": "gm", "target_name": "Squad", "receiver_ids": ["u1"]},
        )

        mock_send.assert_not_called()
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_rejects_an_unknown_target_kind_outright(self, mock_http, mock_send):
        client = _connect(self.sio, self.app)

        client.emit(
            "members_added_notice",
            {"target_kind": "team", "target_name": "X", "receiver_ids": ["u1"]},
        )

        mock_http.assert_not_called()
        mock_send.assert_not_called()
        client.disconnect()

    @patch(f"{HANDLER}.send")
    @patch(f"{HANDLER}.http_request_with_token")
    def test_no_receivers_is_a_no_op(self, mock_http, mock_send):
        client = _connect(self.sio, self.app)
        client.emit(
            "members_added_notice",
            {"target_kind": "gm", "target_name": "Squad", "receiver_ids": []},
        )
        mock_http.assert_not_called()
        mock_send.assert_not_called()
        client.disconnect()


if __name__ == "__main__":
    unittest.main()

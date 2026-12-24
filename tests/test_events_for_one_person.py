"""MIP-3628: an event about something that is on one person's own devices goes to those devices
only, and what genos-api says about it stays between the two services."""

import json
import time
import unittest
from unittest.mock import MagicMock, patch

from config.config import Config
from django_request_handlers import main_handler
from internal_routes import BLOCKS_PATH, OWN_MESSAGE_PATH, register_internal_routes
from socketio_events_v3 import _http
from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect
from utils.inbox_refusal import is_quiet
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, relay_headers, sign, verify

CHANNEL = {"id": "c-1", "kind": 1}
MESSAGE = {"id": "m-1", "channelId": "c-1", "channelKind": 1, "mentions": [], "body": []}
ONLY_BOB = {"_only_to": ["bob"]}
BODY = [{"type": "paragraph"}]
SECRET = "relay-secret"


class Rooms(unittest.TestCase):
    def connect(self, user_id):
        with patch(
            "socketio_events_v3.connect_handlers.django_call",
            side_effect=connect_dispatch(channels=[CHANNEL], user_id=user_id),
        ):
            return v3_connect(self.sio, self.app, query=f"userId={user_id}&teamId=t1")

    def setUp(self):
        self.app, self.sio = create_v3_app()
        register_internal_routes(self.app, self.sio, secret=SECRET)
        self.bob, self.phone, self.anna = (self.connect(u) for u in ("bob", "bob", "anna"))
        for client in (self.bob, self.phone, self.anna):
            client.get_received("/v3")

    def got(self, client):
        return {
            e["name"]: e["args"][0] for e in client.get_received("/v3") if e["name"] != "presence"
        }

    def emit(self, module, name, payload, *answers):
        with patch(f"socketio_events_v3.{module}.django_call", side_effect=list(answers)):
            ack = self.bob.emit(name, payload, namespace="/v3", callback=True)
        self.assertTrue(ack["ok"], ack)
        self.assertNotIn('"_', json.dumps(ack))
        return ack

    def check(self, names, *, everyone):
        bob, phone, anna = (self.got(c) for c in (self.bob, self.phone, self.anna))
        self.assertEqual(set(bob), set(names))
        self.assertEqual(bob, phone)
        self.assertEqual(set(anna), set(names) if everyone else set())
        self.assertNotIn('"_', json.dumps([bob, phone, anna]))
        return bob, anna

    CALLS = (
        ("message_handlers", "message.send", "message.created", {**MESSAGE}),
        ("message_handlers", "message.edit", "message.updated", {**MESSAGE}),
        ("message_handlers", "message.delete", "message.deleted", {}),
        ("reaction_handlers", "reaction.add", "reaction.added", {"emoji": "x"}),
        ("reaction_handlers", "reaction.remove", "reaction.removed", {}),
        (
            "message_pin_handlers",
            "message_pin.add",
            "message_pin.added",
            {"messageId": "m-1", "channelId": "c-1", "channelKind": 1},
        ),
        (
            "message_pin_handlers",
            "message_pin.remove",
            "message_pin.removed",
            {"messageId": "m-1", "channelId": "c-1", "channelKind": 1},
        ),
    )

    def test_fields_that_two_people_read_differently(self):
        mine, theirs = {"attachments": ["a", "b"]}, {"attachments": ["a"]}
        answer = {**MESSAGE, **mine, "_copies": {"all": theirs, "bob": mine}}
        payload = {"channel_id": "c-1", "message_id": "m-1", "body": BODY, "correlation_id": "k"}
        for name, event in (
            ("message.send", "message.created"),
            ("message.edit", "message.updated"),
        ):
            for members in ({}, {"_member_mentions": {"userIds": ["anna"], "mentions": ["g"]}}):
                with self.subTest(name, members=members):
                    ack = self.emit("message_handlers", name, payload, {**answer, **members})
                    self.assertEqual(ack["data"]["attachments"], ["a", "b"])
                    bob, phone, anna = (self.got(c) for c in (self.bob, self.phone, self.anna))
                    self.assertEqual(bob[event]["attachments"], ["a", "b"])
                    self.assertEqual(bob, phone)
                    self.assertEqual(anna[event]["attachments"], ["a"])
                    self.assertEqual(anna[event]["mentions"], ["g"] if members else [])
                    self.assertNotIn('"_', json.dumps([bob, anna]))

    def test_every_event_about_a_message(self):
        payload = {
            "channel_id": "c-1",
            "channel_kind": 1,
            "message_id": "m-1",
            "body": BODY,
            "emoji": "x",
            "correlation_id": "k",
        }
        for module, name, event, answer in self.CALLS:
            with self.subTest(name):
                ack = self.emit(module, name, payload, dict(answer))
                before, _ = self.check([event], everyone=True)
                own = self.emit(module, name, payload, {**answer, **ONLY_BOB})
                during, _ = self.check([event], everyone=False)
                # The sender's devices and the answer: the same as ever.
                self.assertEqual(before, during)
                self.assertEqual(ack, own)

    def test_a_reply_changes_the_number_for_those_who_have_it(self):
        payload = {"channel_id": "c-1", "body": BODY, "parent_id": "root"}
        parent = {**MESSAGE, "id": "root", "replyCount": 2}
        counts = {"_reply_counts": {"all": 1, "bob": 2}}
        names = ["message.created", "message.reply_count_changed"]

        self.emit("message_handlers", "message.send", payload, dict(MESSAGE), dict(parent))
        bob, anna = self.check(names, everyone=True)
        self.assertEqual((bob[names[1]]["replyCount"], anna[names[1]]["replyCount"]), (2, 2))

        answer = {**parent, **counts}
        self.emit("message_handlers", "message.send", payload, {**MESSAGE, **ONLY_BOB}, answer)
        bob, _ = self.check(names, everyone=False)
        self.assertEqual(bob[names[1]]["replyCount"], 2)

        self.emit("message_handlers", "message.send", payload, dict(MESSAGE), answer)
        bob, anna = self.check(names, everyone=True)
        self.assertEqual((bob[names[1]]["replyCount"], anna[names[1]]["replyCount"]), (2, 1))

        gone = {**payload, "message_id": "m-1", "channel_kind": 1}
        self.emit("message_handlers", "message.delete", gone, dict(ONLY_BOB), answer)
        self.check(["message.deleted", names[1]], everyone=False)

    def test_a_new_chat(self):
        detail = {"members": [{"userId": "bob"}, {"userId": "anna"}]}
        for keys, everyone in (({}, True), (ONLY_BOB, False)):
            with patch("socketio_events_v3.channel_handlers._join_own_channel"):
                self.emit(
                    "channel_handlers", "channel.create", {}, {"channel": CHANNEL, **keys}, detail
                )
            self.check(["channel.created"], everyone=everyone)

    def post(self, path, payload, secret=SECRET):
        body = json.dumps(payload).encode()
        now = str(int(time.time()))
        headers = {TIMESTAMP_HEADER: now, SIGNATURE_HEADER: sign(secret, now, body)}
        return self.app.test_client().post(
            path, data=body, headers=headers, content_type="application/json"
        )

    def test_a_message_pushed_for_one_person(self):
        push = {"event": "created", "message": MESSAGE}
        self.assertEqual(self.post(OWN_MESSAGE_PATH, {**push, "userId": "bob"}).status_code, 200)
        self.check(["message.created"], everyone=False)
        for wrong in (push, {**push, "userId": 7}, {"userId": "bob"}, []):
            self.assertEqual(self.post(OWN_MESSAGE_PATH, wrong).status_code, 400)
        refused = self.post(OWN_MESSAGE_PATH, {**push, "userId": "bob"}, secret="other")
        self.assertEqual(refused.status_code, 401)
        self.check([], everyone=False)

    def test_a_changed_block_list_is_told_to_its_owner(self):
        self.assertEqual(self.post(BLOCKS_PATH, {"userId": "bob"}).status_code, 200)
        self.check(["blocks.changed"], everyone=False)


class RelaySignature(unittest.TestCase):
    def test_it_covers_the_token_and_nothing_else(self):
        headers = relay_headers(SECRET, "Bearer tok")
        self.assertEqual(headers, relay_headers(SECRET, "tok"))
        sent = headers[TIMESTAMP_HEADER], headers[SIGNATURE_HEADER]
        self.assertTrue(verify(SECRET, *sent, b"relay:tok"))
        self.assertFalse(verify(SECRET, *sent, b"tok"))
        self.assertEqual(relay_headers("", "tok"), {})
        self.assertEqual(relay_headers(SECRET, None), {})

    def test_both_clients_send_it(self):
        answer = MagicMock(ok=True, status_code=200, content=b"{}")
        answer.json.return_value = {}
        for secret in (SECRET, ""):
            with patch.object(Config, "SOCKETS_INTERNAL_SECRET", secret):
                with patch.object(_http._session, "get", return_value=answer) as v3:
                    _http.django_call("tok", _http.get, "api/v3/x/")
                with patch.object(main_handler._session, "get", return_value=answer) as v2:
                    main_handler.http_request_with_token("tok", main_handler.methodType.GET, "x/")
            for call in (v3, v2):
                headers = call.call_args.kwargs["headers"]
                self.assertEqual(SIGNATURE_HEADER in headers, bool(secret))
                self.assertNotIn(SECRET, str(headers))


class QuietInbox(unittest.TestCase):
    def test_the_mark_is_taken_out(self):
        answer = {"_quiet": True, "receiver": "anna"}
        self.assertTrue(is_quiet(answer))
        self.assertEqual(answer, {"receiver": "anna"})
        self.assertFalse(is_quiet(answer))

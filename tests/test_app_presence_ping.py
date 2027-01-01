"""MIP-3720: the phone app's `presence.ping` is told to the same people as a web heartbeat."""

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from flask import request
from flask_socketio import join_room

from socketio_events_v3._helpers import BackendError
from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect

CARD = {
    "userId": "u2",
    "userName": "Phone User",
    "avatarImgPath": "phone.jpg",
    "role": "Engineer",
    "currentLocation": "",
    "aboutMe": "",
    "tsJoined": "2026-01-01",
}
# What `api/v2/user/me/` answers, private fields included.
ME = {
    "id": "u2",
    "username": "Phone User",
    "email": "phone@example.test",
    "is_offline_forced": False,
    "custom_status": "in a meeting",
    "custom_status_expiry": "2026-12-31T00:00:00Z",
    "role": "Engineer",
    "is_staff": False,
}


class AppPing(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()
        # The web's namespace: a listener joins the team room it names, as connect does.
        self.sio.on("connect")(lambda auth=None: join_room(request.args.get("team")))

        self.me = dict(ME)
        self.audience = {"teamIds": ["t1", "host-team"], "profile": dict(CARD)}
        api = patch(
            "socketio_events_v3.presence_handlers.django_call",
            side_effect=lambda **kw: dict(self.me),
        )
        self.teams_patch = patch(
            "socketio_events.heartbeat_handlers.cached_get",
            side_effect=lambda **kw: self.audience,
        )
        self.api = api.start()
        self.teams = self.teams_patch.start()
        self.addCleanup(patch.stopall)

    def phone(self, user_id, team_id, token="Bearer tok"):
        with patch(
            "socketio_events_v3.connect_handlers.django_call",
            side_effect=connect_dispatch(user_id=user_id, team_ids=(team_id,)),
        ):
            client = v3_connect(
                self.sio, self.app, query=f"userId={user_id}&teamId={team_id}", token=token
            )
        client.get_received("/v3")
        return client

    def web(self, team_id):
        return self.sio.test_client(self.app, query_string=f"team={team_id}")

    def ping(self, client, payload=None):
        client.emit("presence.ping", payload or {}, namespace="/v3")

    def web_users(self, client):
        users = []
        for event in client.get_received():
            args = event["args"]
            message = args[0] if isinstance(args, list) else args
            if message.get("wsType") == "userStatus":
                users.append(message["user"])
        return users

    def phone_heard(self, client):
        return [m["args"][0] for m in client.get_received("/v3") if m["name"] == "presence.changed"]

    def test_the_web_is_told_in_every_team_of_the_audience(self):
        first, host, outside = self.web("t1"), self.web("host-team"), self.web("other")
        before = datetime.now(timezone.utc).replace(microsecond=0)

        self.ping(self.phone("u2", "t1"))

        for listener, team_id in ((first, "t1"), (host, "host-team")):
            (user,) = self.web_users(listener)
            seen = datetime.fromisoformat(user.pop("tsLastSeen").replace("Z", "+00:00"))
            self.assertGreaterEqual(seen, before)
            self.assertEqual(
                user,
                {
                    **CARD,
                    "teamId": team_id,
                    "isOnline": True,
                    "isOfflineForced": "false",
                    "customStatus": "in a meeting",
                    "customStatusExpiry": "2026-12-31T00:00:00Z",
                },
            )
        self.assertEqual(self.web_users(outside), [])

    def test_phones_are_told_in_every_team_of_the_audience(self):
        same = self.phone("u1", "t1")
        host = self.phone("u3", "host-team")
        outside = self.phone("u4", "other")
        sender = self.phone("u2", "t1")

        self.ping(sender)

        for listener in (same, host):
            (told,) = self.phone_heard(listener)
            self.assertEqual(set(told), {"userId", "status", "ts"})
            self.assertEqual((told["userId"], told["status"]), ("u2", "online"))
        self.assertEqual(self.phone_heard(outside), [])
        # The sender too: its app shows its own person as the others see them.
        (own,) = self.phone_heard(sender)
        self.assertEqual((own["userId"], own["status"]), ("u2", "online"))

    def test_appearing_offline_is_told_as_offline_to_web_and_phones(self):
        self.me["is_offline_forced"] = True
        web, listener = self.web("t1"), self.phone("u1", "t1")

        self.ping(self.phone("u2", "t1"))

        self.assertEqual(self.web_users(web)[0]["isOfflineForced"], "true")
        self.assertEqual(self.phone_heard(listener)[0]["status"], "offline")

    def test_the_setting_is_read_again_at_each_ping(self):
        listener = self.phone("u1", "t1")
        sender = self.phone("u2", "t1")

        self.ping(sender)
        self.me["is_offline_forced"] = True
        self.ping(sender)

        self.assertEqual([t["status"] for t in self.phone_heard(listener)], ["online", "offline"])
        self.assertEqual(self.api.call_args.kwargs["url"], "api/v2/user/me/")

    def test_nothing_is_told_while_the_setting_cannot_be_read(self):
        self.api.side_effect = BackendError("503: unavailable")
        web, listener = self.web("t1"), self.phone("u1", "t1")
        sender = self.phone("u2", "t1")

        self.ping(sender)

        self.assertEqual(self.web_users(web), [])
        self.assertEqual(self.phone_heard(listener), [])
        self.assertTrue(sender.is_connected("/v3"))

    def test_nothing_is_told_when_the_token_is_somebody_elses(self):
        self.me["id"] = "u9"
        web = self.web("t1")

        self.ping(self.phone("u2", "t1"))

        self.assertEqual(self.web_users(web), [])

    def test_the_payload_says_nothing_about_the_sender(self):
        self.me["is_offline_forced"] = True
        web = self.web("t1")

        self.ping(
            self.phone("u2", "t1"),
            {"userId": "victim", "userName": "Else", "isOfflineForced": "false", "teamId": "x"},
        )

        (user,) = self.web_users(web)
        self.assertEqual((user["userId"], user["userName"]), ("u2", "Phone User"))
        self.assertEqual((user["isOfflineForced"], user["teamId"]), ("true", "t1"))

    def test_the_audience_is_asked_with_the_bare_token(self):
        self.ping(self.phone("u2", "t1", token="Bearer the-token"))

        self.assertEqual(self.teams.call_args.kwargs["access_token"], "the-token")
        self.assertEqual(self.teams.call_args.kwargs["url"], "user/presence/teams/")
        self.assertEqual(self.teams.call_args.kwargs["queries"], {"user_id": "u2"})

    def test_the_card_is_not_one_kept_from_before(self):
        """An old avatar sent to one's own web tabs would be taken up by them."""
        self.teams_patch.stop()
        web = self.web("t1")
        sender = self.phone("u2", "t1")

        with patch(
            "django_request_handlers.main_handler.http_request_with_token",
            side_effect=lambda **kw: {"teamIds": ["t1"], "profile": dict(CARD)},
        ) as http:
            self.ping(sender)
            http.side_effect = lambda **kw: {
                "teamIds": ["t1"],
                "profile": {**CARD, "avatarImgPath": "new.jpg"},
            }
            self.ping(sender)

        self.assertEqual(
            [u["avatarImgPath"] for u in self.web_users(web)], ["phone.jpg", "new.jpg"]
        )

    def test_pings_over_the_rate_limit_ask_the_api_nothing(self):
        sender = self.phone("u2", "t1")

        for _ in range(10):
            self.ping(sender)

        self.assertEqual(self.api.call_count, 3)


if __name__ == "__main__":
    unittest.main()

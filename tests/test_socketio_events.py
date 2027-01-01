"""Tests for SocketIO event handlers."""

import os
import sys
import unittest
from datetime import datetime
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO, join_room


def _create_test_app():
    """Create a minimal Flask + SocketIO app with handlers registered."""
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")

    from socketio_events.connect_handlers import register_connect_events
    from socketio_events.disconnect_handlers import register_disconnect_events
    from socketio_events.heartbeat_handlers import register_heartbeat_events

    register_connect_events(sio)
    register_disconnect_events(sio)
    register_heartbeat_events(sio)

    return app, sio


def _connect_dispatch(user_id="u1", team_ids=("t1",), projects=None):
    """`http_request_with_token` side_effect keyed on the request URL.

    The legacy connect handler now makes up to three Django calls —
    `user/me/` (token→identity), `team/getMyTeams/` (the team-room gate)
    and `project/projects/` — so dispatching by URL keeps each test
    independent of call count and order. Mirrors `_connect_dispatch` in
    `test_socketio_events_v3.py`.

    Pass `user_id=None` to simulate an invalid token: the real helper
    swallows a 401 into `{"error": ...}` rather than raising.
    """
    projects = [{"projectId": "p1"}] if projects is None else projects

    def _call(access_token=None, method=None, url=None, queries=None, data=None, **kwargs):
        u = url or ""
        if "user/me" in u:
            return {"error": "401 Unauthorized"} if user_id is None else {"id": user_id}
        if "getMyTeams" in u:
            return [{"teamId": t} for t in team_ids]
        return projects

    return _call


class TestConnectHandler(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = _create_test_app()

    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_connect_emits_auth_error_on_missing_token(self, mock_http):
        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
        )
        received = client.get_received()
        auth_errors = [m for m in received if m["name"] == "auth_error"]
        self.assertEqual(len(auth_errors), 1)
        self.assertIn("missing", auth_errors[0]["args"][0]["message"].lower())
        mock_http.assert_not_called()
        client.disconnect()

    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_connect_emits_auth_error_on_empty_token(self, mock_http):
        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": ""},
        )
        received = client.get_received()
        auth_errors = [m for m in received if m["name"] == "auth_error"]
        self.assertEqual(len(auth_errors), 1)
        mock_http.assert_not_called()
        client.disconnect()

    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_connect_does_not_need_a_username_in_the_url(self, mock_http):
        """The name used to be required here, and trusted. It is neither now
        (MIP-732): a client that sends none connects like any other, so the
        frontend can stop putting it in the URL."""
        mock_http.side_effect = _connect_dispatch(user_id="u1")
        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1",
            headers={"Authorization": "Bearer tok"},
        )
        received = client.get_received()
        self.assertEqual([m for m in received if m["name"] == "auth_error"], [])
        self.assertTrue(client.is_connected())
        client.disconnect()

    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_connect_success_joins_rooms(self, mock_http):
        # connect now makes three calls: user/me (identity), getMyTeams
        # (team-room gate) and project/projects/.
        mock_http.side_effect = _connect_dispatch(
            user_id="u1", team_ids=("t1",), projects=[{"projectId": "p1"}, {"projectId": "p2"}]
        )

        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": "Bearer valid-token"},
        )

        self.assertEqual(mock_http.call_count, 3)

        received = client.get_received()
        auth_errors = [m for m in received if m["name"] == "auth_error"]
        self.assertEqual(len(auth_errors), 0)
        client.disconnect()

    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_connect_emits_param_error_when_project_missing_id(self, mock_http):
        mock_http.side_effect = _connect_dispatch(projects=[{"name": "project-without-id"}])

        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": "Bearer valid-token"},
        )

        received = client.get_received()
        param_errors = [m for m in received if m["name"] == "param_error"]
        self.assertEqual(len(param_errors), 1)
        self.assertIn("projectId", param_errors[0]["args"][0]["message"])
        client.disconnect()

    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_error_event_name_is_param_error_not_params_error(self, mock_http):
        """Ensure the error event is 'param_error' (singular), not 'params_error'."""
        mock_http.side_effect = _connect_dispatch(projects=[{"noProjectId": True}])

        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": "Bearer valid-token"},
        )

        received = client.get_received()
        event_names = [m["name"] for m in received]
        self.assertNotIn("params_error", event_names)
        self.assertIn("param_error", event_names)
        client.disconnect()


class TestConnectIdentityBinding(unittest.TestCase):
    """The legacy namespace used to check only that the Authorization
    header was NON-EMPTY, then join `user` and `team` rooms straight from
    the query string. `Authorization: x` was enough to enter any room.

    Every test here fails on the pre-fix handler.
    """

    def setUp(self):
        self.app, self.sio = _create_test_app()

    def _connect(self, query, token="Bearer tok"):
        return self.sio.test_client(self.app, query_string=query, headers={"Authorization": token})

    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_garbage_token_is_refused(self, mock_http):
        """`Authorization: x` used to pass the presence check and join rooms."""
        mock_http.side_effect = _connect_dispatch(user_id=None)
        client = self._connect("teamId=t1&userId=u1&userName=TestUser", token="x")
        self.assertFalse(client.is_connected())

    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_spoofed_user_id_is_refused(self, mock_http):
        """Claiming someone else's userId joined their personal room, which
        receives their inbox traffic — eleven `send(to=<user_id>)` sites
        across the join/approve/reject/note-access/ownership handlers."""
        mock_http.side_effect = _connect_dispatch(user_id="u1")
        client = self._connect("teamId=t1&userId=victim&userName=TestUser")
        self.assertFalse(client.is_connected())

    @patch("socketio_events.connect_handlers.join_room")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_personal_room_uses_the_token_identity(self, mock_http, mock_join):
        """The room is the token's user, never the client's claim."""
        mock_http.side_effect = _connect_dispatch(user_id="u1", team_ids=("t1",))
        client = self._connect("teamId=t1&userId=u1&userName=TestUser")
        self.assertTrue(client.is_connected())
        self.assertIn("u1", [c.args[0] for c in mock_join.call_args_list])
        client.disconnect()

    @patch("socketio_events.connect_handlers.join_room")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_team_room_requires_membership(self, mock_http, mock_join):
        """Sitting in a team room passively harvests every member's
        identity and online status, because `heartbeat` broadcasts each
        member's profile to `teamId`."""
        mock_http.side_effect = _connect_dispatch(user_id="u1", team_ids=("t1",))
        client = self._connect("teamId=not-my-team&userId=u1&userName=TestUser")
        # The connection itself is fine — only the team room is withheld.
        self.assertTrue(client.is_connected())
        joined = [c.args[0] for c in mock_join.call_args_list]
        self.assertNotIn("not-my-team", joined)
        self.assertIn("u1", joined)
        client.disconnect()

    @patch("socketio_events.connect_handlers.join_room")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_team_room_joined_when_a_member(self, mock_http, mock_join):
        mock_http.side_effect = _connect_dispatch(user_id="u1", team_ids=("t1", "t2"))
        client = self._connect("teamId=t2&userId=u1&userName=TestUser")
        self.assertIn("t2", [c.args[0] for c in mock_join.call_args_list])
        client.disconnect()

    @patch("socketio_events.connect_handlers.join_room")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_spoofed_user_joins_no_room_at_all(self, mock_http, mock_join):
        mock_http.side_effect = _connect_dispatch(user_id="u1")
        self._connect("teamId=t1&userId=victim&userName=TestUser")
        mock_join.assert_not_called()


class TestDisconnectHandler(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = _create_test_app()

    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_disconnect_runs_without_error(self, mock_http):
        mock_http.side_effect = _connect_dispatch(projects=[])

        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": "Bearer valid-token"},
        )

        client.disconnect()


class TestHeartbeatHandler(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = _create_test_app()

    def _beat(self, client):
        client.emit(
            "heartbeat",
            {
                "is_online": True,
                "user": {"userId": "u1", "userName": "TestUser"},
            },
        )

    def _connected(self):
        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": "Bearer valid-token"},
        )
        client.get_received()
        return client

    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_heartbeat_asks_who_should_see_the_status(self, mock_connect_http, mock_hb_http):
        """Not "my teams" — that set stops at the team boundary, leaving a
        cross-team collaborator permanently offline to the other side."""
        mock_connect_http.side_effect = _connect_dispatch(projects=[])
        mock_hb_http.return_value = {"teamIds": ["t1"]}

        client = self._connected()
        self._beat(client)

        mock_hb_http.assert_called_once()
        self.assertEqual(mock_hb_http.call_args[1]["url"], "user/presence/teams/")
        # The cache key omits the token, so the caller has to scope it.
        self.assertEqual(mock_hb_http.call_args[1]["queries"], {"user_id": "u1"})
        client.disconnect()

    @patch("socketio_events.heartbeat_handlers.send")
    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_the_status_reaches_the_other_teams_room(
        self, mock_connect_http, mock_hb_http, mock_send
    ):
        mock_connect_http.side_effect = _connect_dispatch(projects=[])
        mock_hb_http.return_value = {"teamIds": ["t1", "host-team"]}

        client = self._connected()
        self._beat(client)

        self.assertEqual(
            [c.kwargs["to"] for c in mock_send.call_args_list], ["t1", "host-team"]
        )
        client.disconnect()

    @patch("socketio_events.heartbeat_handlers.send")
    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_it_falls_back_to_my_teams_when_the_audience_is_unavailable(
        self, mock_connect_http, mock_hb_http, mock_send
    ):
        """Presence inside your own team is the part people notice; a 5xx on
        the wider question must not take it down with it."""
        mock_connect_http.side_effect = _connect_dispatch(projects=[])

        def _dispatch(access_token=None, url=None, queries=None, ttl=None):
            if "presence/teams" in url:
                return {"error": "500 Server Error"}
            return [{"teamId": "t1", "teamMembers": [{"userId": "u1"}]}]

        mock_hb_http.side_effect = _dispatch

        client = self._connected()
        self._beat(client)

        # To the members of the team in its room: here the sender alone.
        sent = [c.args[0]["user"]["teamId"] for c in mock_send.call_args_list]
        self.assertEqual(sent, ["t1"])
        client.disconnect()

    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_heartbeat_skipped_without_token(self, mock_connect_http, mock_hb_http):
        """When auth token is missing on the WS connection, heartbeat should
        skip the HTTP call."""
        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
        )
        client.get_received()

        client.emit(
            "heartbeat",
            {
                "is_online": True,
                "user": {"userId": "u1", "userName": "TestUser"},
            },
        )

        mock_hb_http.assert_not_called()
        client.disconnect()

    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_heartbeat_offline_does_not_broadcast(self, mock_connect_http, mock_hb_http):
        """When is_online is False the user dict condition fails so no
        teams are fetched and no broadcast happens."""
        mock_connect_http.side_effect = _connect_dispatch(projects=[])

        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": "Bearer valid-token"},
        )
        client.get_received()

        client.emit(
            "heartbeat",
            {
                "is_online": False,
                "user": None,
            },
        )

        mock_hb_http.assert_not_called()
        client.disconnect()

    @patch("socketio_events.heartbeat_handlers.logger")
    @patch("socketio_events.heartbeat_handlers.send")
    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_heartbeat_tolerates_an_error_shape_from_either_question(
        self, mock_connect_http, mock_hb_http, mock_send, mock_logger
    ):
        """`cached_get` returns `{"error": ...}` on any request failure. The old
        `for team in my_teams: team["teamId"]` iterated that dict's string keys
        and raised `TypeError: string indices must be integers`. The handler
        must degrade gracefully: log the bad shape and skip the broadcast.

        Asserting the guard *logged* (not just that `send` wasn't called) is
        what makes this a real regression test — flask-socketio swallows the
        old TypeError, so `send`-not-called passed even before the fix; the
        guard log only happens on the fixed path (valid token, so the only
        `logger.error` calls here are the two shape guards: the audience,
        then the team list it falls back to)."""
        mock_connect_http.side_effect = _connect_dispatch(projects=[])
        mock_hb_http.return_value = {"error": "presence/teams timed out"}

        client = self._connected()
        self._beat(client)

        self.assertEqual(mock_hb_http.call_count, 2)
        self.assertEqual(mock_logger.error.call_count, 2)
        mock_send.assert_not_called()
        client.disconnect()

    def _listener(self, team_id):
        """A `/v3` client in one team's room, as the v3 connect puts a member."""
        self.sio.on("connect", namespace="/v3")(lambda auth=None: join_room(f"team:{team_id}"))
        return self.sio.test_client(self.app, namespace="/v3")

    def _presence(self, listener):
        return [m["args"][0] for m in listener.get_received("/v3") if m["name"] == "presence.changed"]

    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_a_beat_is_also_told_to_the_v3_team_room(self, mock_connect_http, mock_hb_http):
        mock_connect_http.side_effect = _connect_dispatch(projects=[])
        mock_hb_http.return_value = {
            "teamIds": ["t1", "host-team"],
            "profile": {"userId": "u1", "userName": "Test User"},
        }
        listener = self._listener("host-team")

        client = self._connected()
        self._beat(client)

        (told,) = self._presence(listener)
        # Who and whether, and nothing about the person.
        self.assertEqual(set(told), {"userId", "status", "ts"})
        self.assertEqual((told["userId"], told["status"]), ("u1", "online"))
        self.assertIsNotNone(datetime.fromisoformat(told["ts"]).tzinfo)
        client.disconnect()
        listener.disconnect("/v3")

    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_a_team_outside_the_audience_is_told_nothing(self, mock_connect_http, mock_hb_http):
        mock_connect_http.side_effect = _connect_dispatch(projects=[])
        mock_hb_http.return_value = {"teamIds": ["t1"]}
        listener = self._listener("other-team")

        client = self._connected()
        self._beat(client)

        self.assertEqual(self._presence(listener), [])
        client.disconnect()
        listener.disconnect("/v3")

    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_appearing_offline_is_told_as_offline_under_the_senders_own_id(
        self, mock_connect_http, mock_hb_http
    ):
        mock_connect_http.side_effect = _connect_dispatch(projects=[])
        mock_hb_http.return_value = {"teamIds": ["t1"]}
        listener = self._listener("t1")

        client = self._connected()
        client.emit(
            "heartbeat",
            {"is_online": True, "user": {"userId": "someone-else", "isOfflineForced": "true"}},
        )

        (told,) = self._presence(listener)
        self.assertEqual((told["userId"], told["status"]), ("u1", "offline"))
        client.disconnect()
        listener.disconnect("/v3")


CARD = {
    "userId": "u1",
    "userName": "Real Name",
    "avatarImgPath": "real.jpg",
    "role": "Engineer",
    "baseCountry": "JP",
    "currentLocation": "",
    "aboutMe": "",
    "tsJoined": "2026-01-01",
}


class TestHeartbeatAnnouncesTheServersCard(unittest.TestCase):
    """Who a beat says it is comes from Django, not from the beat (MIP-715).

    The beat used to be relayed whole: a `userId` / `userName` / avatar of
    the sender's choosing, and their `myself` with its phone number and
    email, into rooms across cross-team shares.
    """

    def setUp(self):
        from socketio_events.heartbeat_handlers import _refreshed

        _refreshed.clear()
        self.addCleanup(_refreshed.clear)
        self.app, self.sio = _create_test_app()

    def _sent_users(self, beat_user, audience, mock_connect_http, mock_hb_http, mock_send):
        mock_connect_http.side_effect = _connect_dispatch(projects=[])
        mock_hb_http.side_effect = audience
        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": "Bearer valid-token"},
        )
        client.get_received()
        client.emit("heartbeat", {"is_online": True, "user": beat_user})
        client.disconnect()
        return [(c.kwargs["to"], c.args[0]["user"]) for c in mock_send.call_args_list]

    def _with_card(self, card=CARD, team_ids=("t1", "host-team")):
        return lambda **kw: {"teamIds": list(team_ids), "profile": dict(card)}

    @patch("socketio_events.heartbeat_handlers.send")
    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_the_card_replaces_who_the_beat_claims_to_be(self, *mocks):
        sent = self._sent_users(
            {
                "userId": "victim",
                "userName": "Somebody Else",
                "avatarImgPath": "real.jpg",
                "phoneNumber": "+81-90-0000-0000",
                "userEmail": "me@example.test",
                "currentLocation": "Asia/Tokyo",
                "teamId": "not-a-room",
            },
            self._with_card(),
            *mocks,
        )
        self.assertEqual([to for to, _ in sent], ["t1", "host-team"])
        for to, user in sent:
            self.assertEqual(user["userId"], "u1")
            self.assertEqual(user["userName"], "Real Name")
            self.assertEqual(user["currentLocation"], "")
            self.assertEqual(user["teamId"], to)
            self.assertNotIn("phoneNumber", user)
            self.assertNotIn("userEmail", user)
            self.assertIs(user["isOnline"], True)

    @patch("socketio_events.heartbeat_handlers.send")
    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_presence_state_still_comes_from_the_beat(self, *mocks):
        """The edit sites beat before their PUT lands, so the server is behind."""
        sent = self._sent_users(
            {
                "avatarImgPath": "real.jpg",
                "isOfflineForced": "true",
                "customStatus": "in a meeting",
                "customStatusExpiry": None,
                "isNotificationsPaused": True,
                "tsLastSeen": "2026-10-19 10:00:00",
            },
            self._with_card(),
            *mocks,
        )
        user = sent[0][1]
        self.assertEqual(user["isOfflineForced"], "true")
        self.assertEqual(user["customStatus"], "in a meeting")
        self.assertIsNone(user["customStatusExpiry"])
        self.assertIs(user["isNotificationsPaused"], True)
        self.assertEqual(user["tsLastSeen"], "2026-10-19 10:00:00")

    @patch("socketio_events.heartbeat_handlers.send")
    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_presence_state_is_typed_and_capped(self, *mocks):
        sent = self._sent_users(
            {
                "avatarImgPath": "real.jpg",
                "customStatus": "x" * 5000,
                "isOfflineForced": {"nested": "object"},
                "isNotificationsPaused": "yes",
                "aboutMe": "planted",
            },
            self._with_card(),
            *mocks,
        )
        user = sent[0][1]
        self.assertEqual(len(user["customStatus"]), 50)
        self.assertNotIn("isOfflineForced", user)
        self.assertNotIn("isNotificationsPaused", user)
        self.assertEqual(user["aboutMe"], "")

    @patch("socketio_events.heartbeat_handlers.send")
    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_a_card_for_someone_else_is_not_used(self, *mocks):
        sent = self._sent_users(
            {"userName": "TestUser"},
            self._with_card(card={**CARD, "userId": "u9"}),
            *mocks,
        )
        self.assertEqual(sent[0][1]["userId"], "u1")
        self.assertNotIn("userName", sent[0][1])

    @patch("socketio_events.heartbeat_handlers.send")
    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_without_a_card_only_the_verified_id_is_announced(self, *mocks):
        """The getMyTeams fallback has no card. Relaying the beat there would
        undo all of this; staying quiet would drop own-team presence."""

        def _dispatch(access_token=None, url=None, queries=None, ttl=None):
            if "presence/teams" in url:
                return {"error": "500 Server Error"}
            return [{"teamId": "t1", "teamMembers": [{"userId": "u1"}]}]

        sent = self._sent_users(
            {
                "userId": "victim",
                "userName": "Somebody",
                "userEmail": "me@example.test",
                "customStatus": "lunch",
            },
            _dispatch,
            *mocks,
        )
        self.assertEqual(
            [user for _to, user in sent],
            [{"userId": "u1", "customStatus": "lunch", "isOnline": True, "teamId": "t1"}],
        )

    @patch("socketio_events.heartbeat_handlers.drop_cached")
    @patch("socketio_events.heartbeat_handlers.send")
    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_a_new_avatar_refetches_the_card_once(
        self, mock_connect_http, mock_hb_http, mock_send, mock_drop
    ):
        """A cached card would answer a fresh upload with the old picture."""
        answers = iter(
            [
                {"teamIds": ["t1"], "profile": dict(CARD)},
                {"teamIds": ["t1"], "profile": {**CARD, "avatarImgPath": "new.jpg"}},
            ]
        )
        sent = self._sent_users(
            {"avatarImgPath": "new.jpg"},
            lambda **kw: next(answers),
            mock_connect_http,
            mock_hb_http,
            mock_send,
        )
        mock_drop.assert_called_once_with("user/presence/teams/", {"user_id": "u1"}, ttl=30)
        self.assertEqual(mock_hb_http.call_count, 2)
        self.assertEqual(sent[0][1]["avatarImgPath"], "new.jpg")

    @patch("socketio_events.heartbeat_handlers.drop_cached")
    @patch("socketio_events.heartbeat_handlers.send")
    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_the_beats_avatar_is_never_the_value(
        self, mock_connect_http, mock_hb_http, mock_send, mock_drop
    ):
        """Any https URL rendered in every teammate's browser would be a beacon."""
        sent = self._sent_users(
            {"avatarImgPath": "https://tracker.example/pixel.gif"},
            self._with_card(team_ids=("t1",)),
            mock_connect_http,
            mock_hb_http,
            mock_send,
        )
        self.assertEqual(mock_hb_http.call_count, 2)
        self.assertEqual(sent[0][1]["avatarImgPath"], "real.jpg")

    @patch("socketio_events.heartbeat_handlers.drop_cached")
    @patch("socketio_events.heartbeat_handlers.send")
    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_a_matching_avatar_is_served_from_the_cache(
        self, mock_connect_http, mock_hb_http, mock_send, mock_drop
    ):
        self._sent_users(
            {"avatarImgPath": "real.jpg"},
            self._with_card(),
            mock_connect_http,
            mock_hb_http,
            mock_send,
        )
        mock_drop.assert_not_called()
        self.assertEqual(mock_hb_http.call_count, 1)

    @patch("socketio_events.heartbeat_handlers.drop_cached")
    @patch("socketio_events.heartbeat_handlers.send")
    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_an_avatar_that_never_matches_refetches_once_per_window(
        self, mock_connect_http, mock_hb_http, mock_send, mock_drop
    ):
        """Otherwise every beat skips the cache, as often as a client cares to beat."""
        mock_connect_http.side_effect = _connect_dispatch(projects=[])
        mock_hb_http.side_effect = self._with_card(team_ids=("t1",))
        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": "Bearer valid-token"},
        )
        client.get_received()
        for _ in range(5):
            client.emit("heartbeat", {"is_online": True, "user": {"avatarImgPath": "nope.jpg"}})
        client.disconnect()

        mock_drop.assert_called_once()
        self.assertEqual(mock_hb_http.call_count, 6)
        self.assertEqual(mock_send.call_count, 5)



class TestProjectRoomsFollowMembership(unittest.TestCase):
    """MIP-1358: a socket sits in the rooms of the projects its user BELONGS to.

    `project/projects/` lists every project in the team (private ones too, so a
    person can find one to ask to join). The connect handler joined a room per
    item, so every team member received every project's task events, comment text
    included, whether or not they could open the project.
    """

    def setUp(self):
        self.app, self.sio = _create_test_app()

    def _rooms_joined(self, projects, mock_http, mock_join):
        mock_http.side_effect = _connect_dispatch(user_id="u1", team_ids=("t1",), projects=projects)
        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1",
            headers={"Authorization": "Bearer tok"},
        )
        self.assertTrue(client.is_connected())
        client.disconnect()
        return [c.args[0] for c in mock_join.call_args_list if str(c.args[0]).startswith("prj-")]

    @patch("socketio_events.connect_handlers.join_room")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_only_joined_projects_get_a_room(self, mock_http, mock_join):
        rooms = self._rooms_joined(
            [
                {"projectId": 1, "isJoined": True, "isPrivate": False},
                {"projectId": 2, "isJoined": True, "isPrivate": True},
                {"projectId": 3, "isJoined": False, "isPrivate": False},
                {"projectId": 4, "isJoined": False, "isPrivate": True},
            ],
            mock_http,
            mock_join,
        )
        self.assertEqual(sorted(rooms), ["prj-1", "prj-2"])

    @patch("socketio_events.connect_handlers.join_room")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_a_private_project_the_user_is_not_in_gets_no_room(self, mock_http, mock_join):
        rooms = self._rooms_joined(
            [{"projectId": 9, "isJoined": False, "isPrivate": True}], mock_http, mock_join
        )
        self.assertEqual(rooms, [])

    @patch("socketio_events.connect_handlers.join_room")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_a_missing_or_loose_isjoined_is_not_membership(self, mock_http, mock_join):
        """An API that predates the field, or a truthy string, must not open a room."""
        rooms = self._rooms_joined(
            [
                {"projectId": 1},
                {"projectId": 2, "isJoined": None},
                {"projectId": 3, "isJoined": "true"},
                {"projectId": 4, "isJoined": 1},
            ],
            mock_http,
            mock_join,
        )
        self.assertEqual(rooms, [])

    @patch("socketio_events.connect_handlers.join_room")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_an_item_without_an_id_still_reports_the_param_error(self, mock_http, mock_join):
        mock_http.side_effect = _connect_dispatch(
            user_id="u1", team_ids=("t1",), projects=[{"isJoined": True}]
        )
        client = self.sio.test_client(
            self.app, query_string="teamId=t1&userId=u1", headers={"Authorization": "Bearer tok"}
        )
        errors = [m for m in client.get_received() if m["name"] == "param_error"]
        self.assertEqual(len(errors), 1)
        client.disconnect()

    @patch("socketio_events.connect_handlers.join_room")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_the_personal_and_team_rooms_are_unaffected(self, mock_http, mock_join):
        self._rooms_joined([{"projectId": 1, "isJoined": False}], mock_http, mock_join)
        joined = [c.args[0] for c in mock_join.call_args_list]
        self.assertIn("u1", joined)
        self.assertIn("t1", joined)


if __name__ == "__main__":
    unittest.main()

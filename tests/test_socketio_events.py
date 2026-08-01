"""Tests for SocketIO event handlers."""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO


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
    def test_connect_emits_auth_error_on_missing_username(self, mock_http):
        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1",
            headers={"Authorization": "Bearer tok"},
        )
        received = client.get_received()
        auth_errors = [m for m in received if m["name"] == "auth_error"]
        self.assertEqual(len(auth_errors), 1)
        self.assertIn("username", auth_errors[0]["args"][0]["message"].lower())
        mock_http.assert_not_called()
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

    @patch("socketio_events.heartbeat_handlers.cached_get")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_heartbeat_with_valid_params(self, mock_connect_http, mock_hb_http):
        mock_connect_http.side_effect = _connect_dispatch(projects=[])
        mock_hb_http.return_value = [{"teamId": "t1"}]

        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": "Bearer valid-token"},
        )
        client.get_received()

        client.emit(
            "heartbeat",
            {
                "is_online": True,
                "user": {"userId": "u1", "userName": "TestUser"},
            },
        )

        mock_hb_http.assert_called_once()
        call_kwargs = mock_hb_http.call_args
        self.assertEqual(call_kwargs[1]["url"], "team/getMyTeams/")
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
    def test_heartbeat_tolerates_getmyteams_error_shape(
        self, mock_connect_http, mock_hb_http, mock_send, mock_logger
    ):
        """`cached_get` returns `{"error": ...}` on any request failure. The old
        `for team in my_teams: team["teamId"]` iterated that dict's string keys
        and raised `TypeError: string indices must be integers`. The handler
        must now degrade gracefully: log the bad shape and skip the broadcast.

        Asserting the guard *logged* (not just that `send` wasn't called) is
        what makes this a real regression test — flask-socketio swallows the
        old TypeError, so `send`-not-called passed even before the fix; the
        guard log only happens on the fixed path (valid token, so the only
        `logger.error` here is the shape guard)."""
        mock_connect_http.side_effect = _connect_dispatch(projects=[])
        mock_hb_http.return_value = {"error": "getMyTeams timed out"}

        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": "Bearer valid-token"},
        )
        client.get_received()

        client.emit(
            "heartbeat",
            {
                "is_online": True,
                "user": {"userId": "u1", "userName": "TestUser"},
            },
        )

        mock_hb_http.assert_called_once()
        # Error shape => guarded (logged) and skipped before the broadcast.
        mock_logger.error.assert_called_once()
        mock_send.assert_not_called()
        client.disconnect()


if __name__ == "__main__":
    unittest.main()

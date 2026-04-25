"""Tests for SocketIO event handlers."""
import unittest
from unittest.mock import patch, MagicMock, call

import sys
import os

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
        mock_http.side_effect = [
            {"dm_ids": [101, 102]},
            {"gm_ids": [201]},
            [{"projectId": "p1"}, {"projectId": "p2"}],
        ]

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
        mock_http.side_effect = [
            {"dm_ids": []},
            {"gm_ids": []},
            [{"name": "project-without-id"}],
        ]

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
        mock_http.side_effect = [
            {"dm_ids": []},
            {"gm_ids": []},
            [{"noProjectId": True}],
        ]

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


class TestDisconnectHandler(unittest.TestCase):

    def setUp(self):
        self.app, self.sio = _create_test_app()

    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_disconnect_runs_without_error(self, mock_http):
        mock_http.side_effect = [
            {"dm_ids": []},
            {"gm_ids": []},
            [],
        ]

        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": "Bearer valid-token"},
        )

        client.disconnect()


class TestHeartbeatHandler(unittest.TestCase):

    def setUp(self):
        self.app, self.sio = _create_test_app()

    @patch("socketio_events.heartbeat_handlers.http_request_with_token")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_heartbeat_with_valid_params(self, mock_connect_http, mock_hb_http):
        mock_connect_http.side_effect = [
            {"dm_ids": []},
            {"gm_ids": []},
            [],
        ]
        mock_hb_http.return_value = [{"teamId": "t1"}]

        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": "Bearer valid-token"},
        )
        client.get_received()

        client.emit("heartbeat", {
            "is_online": True,
            "user": {"userId": "u1", "userName": "TestUser"},
        })

        mock_hb_http.assert_called_once()
        call_kwargs = mock_hb_http.call_args
        self.assertEqual(call_kwargs[1]["url"], "team/getMyTeams/")
        client.disconnect()

    @patch("socketio_events.heartbeat_handlers.http_request_with_token")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_heartbeat_skipped_without_token(self, mock_connect_http, mock_hb_http):
        """When auth token is missing on the WS connection, heartbeat should
        skip the HTTP call."""
        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
        )
        client.get_received()

        client.emit("heartbeat", {
            "is_online": True,
            "user": {"userId": "u1", "userName": "TestUser"},
        })

        mock_hb_http.assert_not_called()
        client.disconnect()

    @patch("socketio_events.heartbeat_handlers.http_request_with_token")
    @patch("socketio_events.connect_handlers.http_request_with_token")
    def test_heartbeat_offline_does_not_broadcast(self, mock_connect_http, mock_hb_http):
        """When is_online is False the user dict condition fails so no
        teams are fetched and no broadcast happens."""
        mock_connect_http.side_effect = [
            {"dm_ids": []},
            {"gm_ids": []},
            [],
        ]

        client = self.sio.test_client(
            self.app,
            query_string="teamId=t1&userId=u1&userName=TestUser",
            headers={"Authorization": "Bearer valid-token"},
        )
        client.get_received()

        client.emit("heartbeat", {
            "is_online": False,
            "user": None,
        })

        mock_hb_http.assert_not_called()
        client.disconnect()


if __name__ == "__main__":
    unittest.main()

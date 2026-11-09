"""A socket's project rooms follow the user's memberships after connecting (MIP-1350).

Rooms were only worked out at connect: a project joined later had none (its live
events never arrived until a reconnect), and one the user was removed from kept
its room (they went on receiving its events). `sync_project_rooms` re-reads the
caller's projects with their own token and brings the rooms in line.

These use real rooms (a connected test client, then who is in which room), not a
mock of `join_room`, so they prove the membership actually changed.
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO

from socketio_events.connect_handlers import register_connect_events
from socketio_events.disconnect_handlers import register_disconnect_events
from socketio_events.project_room_sync_handlers import register_project_room_sync_events

CONNECT = "socketio_events.connect_handlers.http_request_with_token"
SYNC = "socketio_events.project_room_sync_handlers.http_request_with_token"


def _project(pid, joined, private=False):
    return {"projectId": pid, "isJoined": joined, "isPrivate": private}


def _dispatch(projects):
    """Answers connect's three Django calls; `projects` may be changed between calls."""

    def _call(access_token=None, method=None, url=None, queries=None, data=None, **kwargs):
        u = url or ""
        if "user/me" in u:
            return {"id": "u1"}
        if "getMyTeams" in u:
            return [{"teamId": "t1"}]
        return projects["now"]

    return _call


class TestSyncProjectRooms(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config["SECRET_KEY"] = "test"
        self.app.config["TESTING"] = True
        self.sio = SocketIO(self.app, cors_allowed_origins="*")
        register_connect_events(self.sio)
        register_disconnect_events(self.sio)
        register_project_room_sync_events(self.sio)

    def _connect(self, projects, headers=None):
        with patch(CONNECT, side_effect=_dispatch(projects)):
            return self.sio.test_client(
                self.app,
                query_string="teamId=t1&userId=u1",
                headers={"Authorization": "Bearer tok"} if headers is None else headers,
            )

    def _members(self, room):
        return set(self.sio.server.manager.rooms.get("/", {}).get(room, {}))

    def _sync(self, client, projects):
        with patch(SYNC, side_effect=_dispatch(projects)):
            return client.emit("sync_project_rooms", callback=True)

    def test_a_project_joined_after_connecting_gets_a_room(self):
        projects = {"now": [_project(1, True), _project(2, False)]}
        client = self._connect(projects)
        self.assertEqual(len(self._members("prj-1")), 1)
        self.assertEqual(len(self._members("prj-2")), 0)

        # Approved into project 2 while connected.
        projects["now"] = [_project(1, True), _project(2, True)]
        ack = self._sync(client, projects)

        self.assertEqual(ack, {"ok": True, "joined": ["prj-2"], "left": []})
        self.assertEqual(len(self._members("prj-2")), 1)
        client.disconnect()

    def test_a_project_created_after_connecting_gets_a_room(self):
        projects = {"now": [_project(1, True)]}
        client = self._connect(projects)
        projects["now"] = [_project(1, True), _project(7, True, private=True)]
        ack = self._sync(client, projects)
        self.assertEqual(ack["joined"], ["prj-7"])
        self.assertEqual(len(self._members("prj-7")), 1)
        client.disconnect()

    def test_a_project_the_user_was_removed_from_loses_its_room(self):
        projects = {"now": [_project(1, True), _project(2, True)]}
        client = self._connect(projects)
        self.assertEqual(len(self._members("prj-2")), 1)

        # Removed from project 2 (it is still LISTED, as every project is).
        projects["now"] = [_project(1, True), _project(2, False)]
        ack = self._sync(client, projects)

        self.assertEqual(ack, {"ok": True, "joined": [], "left": ["prj-2"]})
        self.assertEqual(len(self._members("prj-2")), 0)
        self.assertEqual(len(self._members("prj-1")), 1)
        client.disconnect()

    def test_nothing_changes_when_nothing_changed(self):
        projects = {"now": [_project(1, True)]}
        client = self._connect(projects)
        ack = self._sync(client, projects)
        self.assertEqual(ack, {"ok": True, "joined": [], "left": []})
        self.assertEqual(len(self._members("prj-1")), 1)
        client.disconnect()

    def test_the_personal_and_team_rooms_are_never_touched(self):
        projects = {"now": [_project(1, True)]}
        client = self._connect(projects)
        projects["now"] = []
        self._sync(client, projects)
        self.assertEqual(len(self._members("u1")), 1)
        self.assertEqual(len(self._members("t1")), 1)
        client.disconnect()

    def test_a_failed_read_leaves_every_room_alone(self):
        """A blip in the API must not silence a working session."""
        projects = {"now": [_project(1, True), _project(2, True)]}
        client = self._connect(projects)
        for bad in ({"error": "502 Bad Gateway"}, None, "oops"):
            with self.subTest(answer=bad):
                projects["now"] = bad
                ack = self._sync(client, projects)
                self.assertEqual(ack, {"ok": False, "error": "unavailable"})
                self.assertEqual(len(self._members("prj-1")), 1)
                self.assertEqual(len(self._members("prj-2")), 1)
        client.disconnect()

    def test_a_missing_or_loose_isjoined_is_not_membership(self):
        projects = {"now": [_project(1, True)]}
        client = self._connect(projects)
        projects["now"] = [
            {"projectId": 1},
            {"projectId": 2, "isJoined": "true"},
            {"projectId": 3, "isJoined": 1},
        ]
        ack = self._sync(client, projects)
        self.assertEqual(ack["left"], ["prj-1"])
        self.assertEqual(ack["joined"], [])
        client.disconnect()

    def test_a_client_cannot_name_a_room(self):
        """The ask carries no project ids; whatever it sends is ignored."""
        projects = {"now": [_project(1, True)]}
        client = self._connect(projects)
        with patch(SYNC, side_effect=_dispatch(projects)):
            ack = client.emit(
                "sync_project_rooms",
                {"projects": [999], "rooms": ["prj-999"], "joined": ["prj-999"]},
                callback=True,
            )
        self.assertEqual(ack, {"ok": True, "joined": [], "left": []})
        self.assertEqual(len(self._members("prj-999")), 0)
        client.disconnect()

    def test_it_asks_the_api_with_the_callers_own_token_and_team(self):
        projects = {"now": [_project(1, True)]}
        client = self._connect(projects)
        with patch(SYNC, side_effect=_dispatch(projects)) as call:
            client.emit("sync_project_rooms", callback=True)
        kwargs = call.call_args.kwargs
        self.assertEqual(kwargs["access_token"], "Bearer tok")
        self.assertEqual(kwargs["url"], "project/projects/")
        self.assertEqual(kwargs["queries"], {"attendee_id": "u1", "team_id": "t1"})
        client.disconnect()

    def test_a_connection_without_a_token_is_refused_and_asks_nothing(self):
        projects = {"now": [_project(1, True)]}
        client = self._connect(projects)
        # A second connection that never carried a token.
        bare = self.sio.test_client(self.app, query_string="teamId=t1&userId=u1")
        with patch(SYNC, side_effect=_dispatch(projects)) as call:
            ack = bare.emit("sync_project_rooms", callback=True)
        self.assertEqual(ack, {"ok": False, "error": "refused"})
        call.assert_not_called()
        client.disconnect()


if __name__ == "__main__":
    unittest.main()

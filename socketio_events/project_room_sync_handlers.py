"""Keep a socket's project rooms in step with the user's memberships (MIP-1350).

`connect_handlers` puts a socket in the room of every project its user belongs to,
but only when it connects. A project the user joins later (approved, added by an
owner, created by them) had no room until the next reconnect, so its live events
never arrived; and one they were removed from stayed in the room, so they kept
receiving a project's events after losing access to it.

The app asks for a sync when its list of joined projects changes. The server does
not take the project list from the client: it asks the API for it with the
caller's own token, the same call and the same rule as at connect, so the client
can only ask "check again", never name a room.
"""

import sys

sys.path.append("..")

from flask import request
from flask_socketio import join_room, leave_room, rooms

from django_request_handlers.main_handler import http_request_with_token, methodType
from socketio_events.connect_handlers import (
    PROJECT_ROOM_PREFIX,
    is_joined_project,
    project_room,
)
from utils.custom_logger import CustomLogger
from utils.room_retry import fetch_current

logger = CustomLogger.setup_logger()

REFUSED = {"ok": False, "error": "refused"}
UNAVAILABLE = {"ok": False, "error": "unavailable"}


def register_project_room_sync_events(socketio):
    @socketio.on("sync_project_rooms")
    def handle_sync_project_rooms(data=None):
        """Join the project rooms the user now belongs to, leave the ones they no
        longer do. Returns `{"ok": True, "joined": [...], "left": [...]}`, or
        `{"ok": False, "error": ...}` and changes nothing."""
        access_token = request.headers.get("Authorization")
        team_id = request.args.get("teamId")
        user_id = request.args.get("userId")
        if access_token in ("", None) or not team_id or not user_id:
            return dict(REFUSED)

        def read_projects():
            answer = http_request_with_token(
                access_token=access_token,
                method=methodType.GET,
                url="project/projects/",
                queries={"attendee_id": user_id, "team_id": team_id},
            )
            return answer if isinstance(answer, list) else None

        response = fetch_current(read_projects)
        # A failed read is "don't know", never "belongs to nothing": leaving every
        # room because the API blinked would silence a working session.
        if response is None:
            logger.warning(f"sync_project_rooms: project list unavailable for user={user_id}")
            return dict(UNAVAILABLE)

        wanted = {
            project_room(p["projectId"])
            for p in response
            if is_joined_project(p) and p.get("projectId") is not None
        }
        current = {room for room in rooms() if str(room).startswith(PROJECT_ROOM_PREFIX)}

        joined = sorted(wanted - current)
        left = sorted(current - wanted)
        for room in joined:
            join_room(room)
        for room in left:
            leave_room(room)
        if joined or left:
            logger.info(f"sync_project_rooms: user={user_id} joined={joined} left={left}")
        return {"ok": True, "joined": joined, "left": left}

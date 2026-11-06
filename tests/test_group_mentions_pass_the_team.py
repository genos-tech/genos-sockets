"""A group mention is resolved for the team it was written in (MIP-1030).

Each of the four mention handlers turns `mentioned_group_ids` into recipients through
the API's `mention-group/resolve/`. That endpoint can only narrow the groups to one team
if it is told which: a caller who belongs to two teams could otherwise name the other
team's group and have its members notified about this team's work. So every handler
passes the connected user's team, and `resolve_groups` puts it in the request.

Run:
    cd genos-sockets && python -m pytest tests/test_group_mentions_pass_the_team.py
"""

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO

from socketio_events import (
    comment_activity_handlers,
    comment_mention_handlers,
    note_mention_handlers,
    task_body_mention_handlers,
)
from utils.mention_handler import resolve_groups


def _surface(module):
    return next(iter(module._VALID_SURFACES))


def _note_type():
    return next(iter(note_mention_handlers.NOTE_TYPE_TO_CHAT_TYPE))


# (module, register function, event name, emitter bound into the module, payload)
CASES = [
    (
        comment_activity_handlers,
        "register_comment_activity_events",
        "comment_activity",
        "emit_comment_activity",
        lambda: {"surface_type": _surface(comment_activity_handlers), "comment_id": "c1"},
    ),
    (
        comment_mention_handlers,
        "register_comment_mention_events",
        "comment_mention",
        "emit_mention_activity",
        lambda: {"surface_type": _surface(comment_mention_handlers), "comment_id": "c1"},
    ),
    (
        note_mention_handlers,
        "register_note_mention_events",
        "note_mention",
        "emit_mention_activity",
        lambda: {"note_type": _note_type(), "note_id": 1},
    ),
    (
        task_body_mention_handlers,
        "register_task_body_mention_events",
        "task_body_mention",
        "emit_mention_activity",
        lambda: {
            "task_id": 1,
            "task_title": "t",
            "project_id": 2,
            "project_name": "p",
            "ts_mentioned_at": "2026-11-06T00:00:00Z",
        },
    ),
]


@pytest.mark.parametrize("module,register,event,emitter,payload", CASES, ids=[c[2] for c in CASES])
def test_each_handler_resolves_the_group_for_the_connected_team(
    module, register, event, emitter, payload
):
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")
    getattr(module, register)(sio)
    client = sio.test_client(
        app,
        query_string="teamId=team-a&userId=actor",
        headers={"Authorization": "Bearer tok"},
    )

    with (
        patch.object(module, "resolve_groups", return_value={}) as resolve,
        patch.object(module, emitter, MagicMock()),
    ):
        client.emit(event, {**payload(), "mentioned_group_ids": ["5"]})

    assert resolve.call_count == 1, "the handler never resolved the group"
    assert resolve.call_args.kwargs.get("team_id") == "team-a"
    assert resolve.call_args.args[1] == {"5"}


def test_resolve_groups_sends_the_team_it_is_given():
    with patch("utils.mention_handler.http_request_with_token") as http:
        http.return_value = {"resolved": {}}
        resolve_groups("tok", {"5"}, team_id="team-a")
    assert http.call_args.kwargs["data"] == {"group_ids": ["5"], "team_id": "team-a"}


def test_resolve_groups_sends_no_team_key_when_none_is_given():
    with patch("utils.mention_handler.http_request_with_token") as http:
        http.return_value = {"resolved": {}}
        resolve_groups("tok", {"5"})
        resolve_groups("tok", {"5"}, team_id="")
    for call in http.call_args_list:
        assert "team_id" not in call.kwargs["data"]

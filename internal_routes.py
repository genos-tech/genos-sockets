"""Routes only genos-api calls (`/internal/*`), authenticated by `utils/internal_auth`.

genos-api writes some task comments without going through this service's
`task_comment` socket handler: the agent's and MCP's `add_comment` /
`update_comment` / `delete_comment`, undo, and any plain REST client. Nothing
announced those, so another person's open task never showed them until it was
reopened. genos-api now tells this service after such a write commits, and this
route re-sends it to the project room in the shape the browser already handles
(`wsType: "task"`, see genos-frontend `websocket-handlers.ts`), so the app needs
no change to start showing them.

The body carries facts only: the project, task and comment ids, what happened,
and for a delete the live count. The event is built here, so the wire format
stays this service's, and no comment text is relayed: the app refetches the
list when it hears of a change.
"""

from __future__ import annotations

from flask import jsonify, request

from config.config import Config
from utils.custom_logger import CustomLogger
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, verify

logger = CustomLogger.setup_logger()

TASK_COMMENT_PATH = "/internal/broadcast/task-comment"
# Ids and a count: a few hundred bytes. Anything bigger is not from genos-api.
MAX_BODY_BYTES = 4096
ACTIONS = ("created", "edited", "deleted")


def _is_id(value) -> bool:
    """A positive integer. `True` is an int in Python and not an id."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def build_task_comment_event(payload) -> dict | None:
    """The `wsType: "task"` event for a request body, or None if it is malformed.

    Same shape the `task_comment` socket handler sends, minus the comment text.
    """
    if not isinstance(payload, dict):
        return None
    project_id = payload.get("projectId")
    task_id = payload.get("taskId")
    comment_id = payload.get("commentId")
    action = payload.get("action")
    if not (_is_id(project_id) and _is_id(task_id) and _is_id(comment_id)):
        return None
    if action not in ACTIONS:
        return None
    is_private = payload.get("isPrivate", False)
    if not isinstance(is_private, bool):
        return None

    event = {
        "wsType": "task",
        "isReactionUpdated": False,
        "projectId": project_id,
        "taskId": task_id,
        "commentId": comment_id,
        "isEdited": action == "edited",
        "isPrivate": is_private,
    }
    if action == "deleted":
        count = payload.get("taskCommentCount")
        # The app SETS its comment chip from this on a delete, so a missing or
        # wrong one would corrupt it; refuse rather than guess.
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            return None
        event["isDeleted"] = True
        event["taskCommentCount"] = count
    return event


def register_internal_routes(app, socketio, secret: str | None = None) -> None:
    """Add `/internal/*` to `app`. `secret` defaults to `SOCKETS_INTERNAL_SECRET`."""
    signing_secret = Config.SOCKETS_INTERNAL_SECRET if secret is None else secret

    @app.post(TASK_COMMENT_PATH)
    def broadcast_task_comment():
        if not signing_secret:
            # Not configured here: refuse everything instead of accepting a
            # call signed with an empty key.
            return jsonify({"error": "internal broadcast is not configured"}), 503

        if (request.content_length or 0) > MAX_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413
        body = request.get_data(cache=True)
        if len(body) > MAX_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413

        if not verify(
            signing_secret,
            request.headers.get(TIMESTAMP_HEADER),
            request.headers.get(SIGNATURE_HEADER),
            body,
        ):
            logger.warning("internal broadcast refused: bad or stale signature")
            return jsonify({"error": "unauthorized"}), 401

        event = build_task_comment_event(request.get_json(silent=True))
        if event is None:
            return jsonify({"error": "invalid body"}), 400

        socketio.send(event, to=f"prj-{event['projectId']}")
        return jsonify({"ok": True}), 200

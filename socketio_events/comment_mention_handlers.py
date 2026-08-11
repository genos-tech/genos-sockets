import sys

sys.path.append("..")

from flask import request

from utils.activity_emitter import emit_mention_activity
from utils.custom_logger import CustomLogger
from utils.mention_handler import resolve_groups

logger = CustomLogger.setup_logger()

# @mentions left inside a BlockNote INLINE COMMENT (the AddCommentButton →
# FloatingComposer → threads feature), across all four collaborative
# editors. NOT the task-comment feature.
#
# A comment mention rides the SAME surface_type as the body it hangs off
# (5=task body, 6=personal note, 7=task note, 8=chat note) so it routes,
# renders and deep-links exactly like a body mention. What differs:
#   - the activity is keyed on the COMMENT (`comment_id`), not the body, so
#     each comment's mention rows dedupe independently; and
#   - it carries `is_comment`, which only changes the web-push wording.
#
# Django never sees comment content (it lives in the collab server's opaque
# Yjs doc), so — unlike the body-mention handlers, where Django computed the
# delta — the frontend extracts the mention set from the committed comment
# body and sends the newly/all/removed lists here directly.

_VALID_SURFACES = (5, 6, 7, 8)

# Human label per surface, for the feed row's first-line fallback.
_SURFACE_LABELS = {
    5: "task",
    6: "personal note",
    7: "task note",
    8: "chat note",
}


def register_comment_mention_events(socketio):
    @socketio.on("comment_mention")
    def handle_comment_mention(data):
        logger.info(f"comment_mention: user={request.args.get('userName')}")

        team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        try:
            surface_type = int(data["surface_type"])
        except (KeyError, TypeError, ValueError):
            logger.warning("comment_mention: missing or invalid surface_type")
            return
        if surface_type not in _VALID_SURFACES:
            logger.warning("comment_mention: unsupported surface_type=%s", surface_type)
            return

        comment_id = data.get("comment_id")
        if not comment_id:
            logger.warning("comment_mention: missing comment_id")
            return
        comment_id = str(comment_id)

        ts_mentioned_at = data.get("ts_mentioned_at") or ""
        host_title = data.get("host_title") or ""

        newly_mentioned_user_ids = list(data.get("newly_mentioned_user_ids") or [])
        all_mentioned_user_ids = list(data.get("all_mentioned_user_ids") or [])

        # Same group-resolution safety net as the body handlers: resolve
        # `@group` ids to member user ids server-side so a stale frontend
        # group cache can't skew who gets the activity.
        mentioned_group_ids = data.get("mentioned_group_ids") or []
        if mentioned_group_ids:
            resolved = resolve_groups(access_token, set(str(g) for g in mentioned_group_ids))
            resolved_user_ids = {str(u) for members in resolved.values() for u in (members or [])}
            newly_set = {str(u) for u in newly_mentioned_user_ids} | resolved_user_ids
            all_set = {str(u) for u in all_mentioned_user_ids} | resolved_user_ids
            newly_mentioned_user_ids = list(newly_set)
            all_mentioned_user_ids = list(all_set)

        # Host coordinates. `chat_id` is the surface's routing id: the
        # project id for a task body (surface 5), else the note id. Task
        # surfaces (5/7) also forward task/project so the feed chip + note
        # deep-link resolve; the task-body editor only knows its task id, so
        # Django backfills the project id + display id from the task FK.
        raw_note_id = data.get("note_id")
        raw_task_id = data.get("task_id")
        raw_project_id = data.get("project_id")

        def _to_int(value):
            try:
                return int(value) if value is not None else None
            except (TypeError, ValueError):
                return None

        note_id = _to_int(raw_note_id)
        task_id = _to_int(raw_task_id)
        project_id = _to_int(raw_project_id)

        if surface_type == 5:
            chat_id = project_id  # may be None — Django backfills
        else:
            chat_id = note_id

        first_line = data.get("first_line_content") or (
            f"Mentioned in a comment on the {_SURFACE_LABELS[surface_type]}: {host_title}".strip()
        )

        # Chat-note (surface 8) parent-chat routing, forwarded for
        # notification deep-linking — parsed exactly as `note_mention` does
        # (chat_id / thread_id are opaque; only chat_type is a real int).
        forwarded_parent_chat_type = None
        forwarded_parent_chat_id = None
        forwarded_parent_thread_id = None
        if surface_type == 8:
            forwarded_parent_chat_id = data.get("chat_id")
            forwarded_parent_thread_id = data.get("thread_id")
            try:
                raw_parent_chat_type = data.get("chat_type")
                forwarded_parent_chat_type = (
                    int(raw_parent_chat_type) if raw_parent_chat_type is not None else None
                )
            except (TypeError, ValueError):
                forwarded_parent_chat_type = None

        emit_mention_activity(
            access_token=access_token,
            team_id=team_id,
            sender_user_id=connected_user_id,
            sender_user_name=connected_user_name,
            chat_type=surface_type,
            chat_id=chat_id,
            chat_name=host_title,
            activity_id=f"1-{surface_type}-comment-{comment_id}",
            message_unique_key=f"comment-{comment_id}",
            first_line_content=first_line,
            ts_mentioned_at=ts_mentioned_at,
            newly_mentioned_user_ids=newly_mentioned_user_ids,
            all_mentioned_user_ids=all_mentioned_user_ids,
            removed_user_ids=list(data.get("removed_user_ids") or []),
            task_id=task_id,
            project_id=project_id,
            display_id=data.get("display_id") or None,
            parent_chat_type=forwarded_parent_chat_type,
            parent_chat_id=forwarded_parent_chat_id,
            parent_thread_id=forwarded_parent_thread_id,
            comment_id=comment_id,
        )

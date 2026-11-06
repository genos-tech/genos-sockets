import sys

sys.path.append("..")

from flask import request

from utils.activity_emitter import emit_comment_activity
from utils.custom_logger import CustomLogger
from utils.mention_handler import resolve_groups

logger = CustomLogger.setup_logger()

# The general-comment fan-out for BlockNote INLINE COMMENTS (the
# AddCommentButton → FloatingComposer → threads feature), across all four
# collaborative editors. NOT the task-comment feature.
#
# Emitted when a NEW comment is created (new thread or added comment) so the
# surface's owner + stakeholders — the note owner / task assignee plus the
# people with access — hear about the comment even when it @-mentions no one,
# the same way they hear about a mention. Edits do NOT emit this (a comment
# already announced its author; re-paging on every edit would be noise).
#
# The event rides the SAME surface_type as the body it hangs off (5=task
# body, 6=personal note, 7=task note, 8=chat note) so the resulting activity
# routes / renders / deep-links to that task or note. Recipients are resolved
# SERVER-SIDE by Django from the surface's authoritative id — Flask forwards
# only the surface coordinates and the `@`-mention set to EXCLUDE (those users
# get the more-specific mention activity via `comment_mention`).

_VALID_SURFACES = (5, 6, 7, 8)

_SURFACE_LABELS = {
    5: "task",
    6: "personal note",
    7: "task note",
    8: "chat note",
}


def register_comment_activity_events(socketio):
    @socketio.on("comment_activity")
    def handle_comment_activity(data):
        logger.info(f"comment_activity: user={request.args.get('userId')}")

        team_id = request.args.get("teamId")
        access_token = request.headers.get("Authorization")

        try:
            surface_type = int(data["surface_type"])
        except (KeyError, TypeError, ValueError):
            logger.warning("comment_activity: missing or invalid surface_type")
            return
        if surface_type not in _VALID_SURFACES:
            logger.warning("comment_activity: unsupported surface_type=%s", surface_type)
            return

        comment_id = data.get("comment_id")
        if not comment_id:
            logger.warning("comment_activity: missing comment_id")
            return
        comment_id = str(comment_id)

        ts_mentioned_at = data.get("ts_mentioned_at") or ""
        host_title = data.get("host_title") or ""

        # The `@`-mention set for THIS comment — forwarded so Django can
        # exclude those users from the participant fan-out (they receive the
        # more-specific mention row). Groups are expanded server-side exactly
        # as the mention handler does, so a stale frontend group cache can't
        # leave a mentioned member in the participant set by mistake.
        mentioned_user_ids = list(data.get("mentioned_user_ids") or [])
        mentioned_group_ids = data.get("mentioned_group_ids") or []
        if mentioned_group_ids:
            resolved = resolve_groups(
                access_token, set(str(g) for g in mentioned_group_ids), team_id=team_id
            )
            resolved_user_ids = {str(u) for members in resolved.values() for u in (members or [])}
            mentioned_user_ids = list({str(u) for u in mentioned_user_ids} | resolved_user_ids)

        # Host coordinates. `chat_id` is the surface's routing id: the project
        # id for a task body (surface 5, may be None → Django backfills from
        # the task FK), else the note id. Task surfaces (5/7) also forward
        # task/project for the feed chip + note deep-link.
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
            f"Commented on the {_SURFACE_LABELS[surface_type]}: {host_title}".strip()
        )

        # Chat-note (surface 8) parent-chat routing for deep-linking — parsed
        # exactly as the mention handler does (chat_id / thread_id opaque;
        # only chat_type is a real int).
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

        emit_comment_activity(
            access_token=access_token,
            team_id=team_id,
            chat_type=surface_type,
            chat_id=chat_id,
            chat_name=host_title,
            comment_id=comment_id,
            first_line_content=first_line,
            ts_mentioned_at=ts_mentioned_at,
            mentioned_user_ids=mentioned_user_ids,
            task_id=task_id,
            project_id=project_id,
            display_id=data.get("display_id") or None,
            parent_chat_type=forwarded_parent_chat_type,
            parent_chat_id=forwarded_parent_chat_id,
            parent_thread_id=forwarded_parent_thread_id,
        )

import sys

sys.path.append("..")

from flask import request

from utils.activity_emitter import emit_mention_activity
from utils.custom_logger import CustomLogger
from utils.mention_handler import resolve_groups

logger = CustomLogger.setup_logger()

# Per-note-type `chat_type` namespaces on `ActivityFact.activity_id`.
# These do NOT appear in any user-facing chat_type column; they exist
# only so personal/task/chat note mentions don't collide with each other
# on the PK string. See activity_views.py docstring for the full map.
NOTE_TYPE_TO_CHAT_TYPE = {
    1: 6,  # Personal note
    2: 7,  # Task note
    3: 8,  # Chat note
}

NOTE_TYPE_LABELS = {
    1: "personal note",
    2: "task note",
    3: "chat note",
}


def register_note_mention_events(socketio):
    @socketio.on("note_mention")
    def handle_note_mention(data):
        logger.info(f"note_mention: user={request.args.get('userName')}")

        team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        try:
            note_type = int(data["note_type"])
            note_id = int(data["note_id"])
        except (KeyError, TypeError, ValueError):
            logger.warning("note_mention: missing or invalid note_type/note_id")
            return

        chat_type = NOTE_TYPE_TO_CHAT_TYPE.get(note_type)
        if chat_type is None:
            logger.warning("note_mention: unknown note_type=%s", note_type)
            return

        note_title = data.get("note_title") or ""
        ts_mentioned_at = data.get("ts_mentioned_at") or ""

        newly_mentioned_user_ids = list(data.get("newly_mentioned_user_ids") or [])
        all_mentioned_user_ids = list(data.get("all_mentioned_user_ids") or [])

        # Same group-resolution safety net as task body — Django has
        # already done the expansion in the note PUT, but we keep the
        # path open so a direct socket call still fans out.
        mentioned_group_ids = data.get("mentioned_group_ids") or []
        if mentioned_group_ids:
            resolved = resolve_groups(access_token, set(str(g) for g in mentioned_group_ids))
            # resolve_groups returns {group_id: [user_id, ...]} — flatten the
            # member lists into the flat set of resolved user ids before
            # unioning with the direct mentions.
            resolved_user_ids = {str(u) for members in resolved.values() for u in (members or [])}
            newly_set = {str(u) for u in newly_mentioned_user_ids} | resolved_user_ids
            all_set = {str(u) for u in all_mentioned_user_ids} | resolved_user_ids
            newly_mentioned_user_ids = list(newly_set)
            all_mentioned_user_ids = list(all_set)

        # note_id is the globally-unique PK per note_type table; the
        # chat_type prefix (6/7/8) is what keeps personal vs task vs
        # chat note rows from colliding with each other.
        activity_id = f"1-{chat_type}-{note_id}-0-0"
        message_unique_key = f"note-{note_type}-{note_id}"
        first_line_content = f"Mentioned in the {NOTE_TYPE_LABELS[note_type]}: {note_title}"

        # Task notes carry their parent project/task FK in the socket
        # payload (the frontend reads them off `TaskNoteProps`). Forward
        # them so the ActivityFact row gets populated — that's what lets
        # `ActivityTypeChips` render the task-id chip on the feed item
        # without an extra round-trip. Personal / chat notes have no
        # such parent so we leave them unset.
        forwarded_project_id = None
        forwarded_task_id = None
        forwarded_display_id = None
        if note_type == 2:
            raw_project_id = data.get("project_id")
            raw_task_id = data.get("task_id")
            try:
                forwarded_project_id = int(raw_project_id) if raw_project_id is not None else None
                forwarded_task_id = int(raw_task_id) if raw_task_id is not None else None
            except (TypeError, ValueError):
                forwarded_project_id = None
                forwarded_task_id = None
            forwarded_display_id = data.get("display_id") or None

        # Chat notes (note_type 3 → surface 8) live inside a chat. Forward
        # the parent chat's routing (chat_type / chat_id / thread_id) so a
        # clicked notification can deep-link to the note. `chat_id` is
        # opaque (legacy numeric id or v3 UUID) — pass it through as-is.
        forwarded_parent_chat_type = None
        forwarded_parent_chat_id = None
        forwarded_parent_thread_id = None
        if note_type == 3:
            raw_parent_chat_type = data.get("chat_type")
            forwarded_parent_chat_id = data.get("chat_id")
            # `thread_id` is opaque (v3 thread-root UUID or legacy int) —
            # pass it through as-is, exactly like `chat_id`. Do NOT int() it:
            # a thread-root UUID raises ValueError, and when that int() lived
            # in the same try as the chat_type parse, the failure also nulled
            # `chat_type` → `_build_meta`'s `parent_chat_type is not None`
            # guard dropped the whole parent-chat block, leaving every
            # thread chat-note activity without its parent-chat avatar.
            # Parse only `chat_type` here (a real 1–4 int).
            forwarded_parent_thread_id = data.get("thread_id")
            try:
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
            chat_type=chat_type,
            chat_id=note_id,
            chat_name=note_title,
            activity_id=activity_id,
            message_unique_key=message_unique_key,
            first_line_content=first_line_content,
            ts_mentioned_at=ts_mentioned_at,
            newly_mentioned_user_ids=newly_mentioned_user_ids,
            all_mentioned_user_ids=all_mentioned_user_ids,
            removed_user_ids=list(data.get("removed_user_ids") or []),
            task_id=forwarded_task_id,
            project_id=forwarded_project_id,
            display_id=forwarded_display_id,
            parent_chat_type=forwarded_parent_chat_type,
            parent_chat_id=forwarded_parent_chat_id,
            parent_thread_id=forwarded_parent_thread_id,
        )

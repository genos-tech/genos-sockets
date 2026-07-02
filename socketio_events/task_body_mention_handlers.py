import sys

sys.path.append("..")

from flask import request

from utils.activity_emitter import emit_mention_activity
from utils.custom_logger import CustomLogger
from utils.mention_handler import resolve_groups

logger = CustomLogger.setup_logger()

# Task-body mentions get their own `chat_type` (5) so the `ActivityFact.activity_id`
# string PK can't collide with task-comment / MDM rows that previously also
# packed themselves under `1-4-...`. See activity_views docstring for the full
# `chat_type` → surface map.
CHAT_TYPE_TASK_BODY = 5


def register_task_body_mention_events(socketio):
    @socketio.on("task_body_mention")
    def handle_task_body_mention(data):
        logger.info(f"task_body_mention: user={request.args.get('userName')}")

        team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        task_id = data["task_id"]
        task_title = data["task_title"]
        project_id = data["project_id"]
        project_name = data["project_name"]
        # Optional — the client already has the task's displayId in
        # scope; forwarding it spares the live activity broadcast from
        # falling back to "#<taskId>" until the next REST refetch.
        display_id = data.get("display_id")
        ts_mentioned_at = data["ts_mentioned_at"]

        # New contract (post-1A/1B): the frontend sends three lists.
        # `newly_*` is the delta driving real-time per-user toasts;
        # `all_*` is written to the ActivityFact row so prior recipients
        # keep their feed entry across edits; `removed_*` flips the
        # write into a DELETE when the body has zero mentions left.
        #
        # Legacy clients only send `mentioned_user_ids` (single list);
        # treat it as both newly and all so behavior matches today.
        if "all_mentioned_user_ids" in data or "newly_mentioned_user_ids" in data:
            newly_mentioned_user_ids = list(data.get("newly_mentioned_user_ids") or [])
            all_mentioned_user_ids = list(data.get("all_mentioned_user_ids") or [])
        else:
            legacy = list(data.get("mentioned_user_ids") or [])
            newly_mentioned_user_ids = legacy
            all_mentioned_user_ids = legacy

        # `mentioned_group_ids` is optional — older clients omit it.
        # Resolve to member user_ids server-side so the group→user
        # membership stays canonical on the backend (the frontend's
        # local cache might be stale). In practice the Django task
        # PUT/POST has already done this expansion before returning
        # newly/all, but we keep the path so a direct socket call
        # bypassing Django still fans out correctly.
        mentioned_group_ids = data.get("mentioned_group_ids") or []
        if mentioned_group_ids:
            resolved = resolve_groups(
                access_token, set(str(g) for g in mentioned_group_ids)
            )
            # resolve_groups returns {group_id: [user_id, ...]} — flatten the
            # member lists into the flat set of resolved user ids before
            # unioning with the direct mentions.
            resolved_user_ids = {
                str(u) for members in resolved.values() for u in (members or [])
            }
            newly_set = {str(u) for u in newly_mentioned_user_ids} | resolved_user_ids
            all_set = {str(u) for u in all_mentioned_user_ids} | resolved_user_ids
            newly_mentioned_user_ids = list(newly_set)
            all_mentioned_user_ids = list(all_set)

        activity_id = f"1-{CHAT_TYPE_TASK_BODY}-{project_id}-0-{int(task_id)}"

        emit_mention_activity(
            access_token=access_token,
            team_id=team_id,
            sender_user_id=connected_user_id,
            sender_user_name=connected_user_name,
            chat_type=CHAT_TYPE_TASK_BODY,
            chat_id=project_id,
            chat_name=project_name,
            activity_id=activity_id,
            message_unique_key=f"{project_id}-{task_id}",
            first_line_content=f"Mentioned in the task body: {task_title}",
            ts_mentioned_at=ts_mentioned_at,
            newly_mentioned_user_ids=newly_mentioned_user_ids,
            all_mentioned_user_ids=all_mentioned_user_ids,
            removed_user_ids=list(data.get("removed_user_ids") or []),
            task_id=task_id,
            project_id=project_id,
            project_name=project_name,
            display_id=display_id,
        )

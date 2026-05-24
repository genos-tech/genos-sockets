"""Shared activity-emit helper for `@mention` notifications.

Two surfaces converge on the same upsert-or-delete-an-ActivityFact flow:
- Task body mentions (`task_body_mention_handlers.py`, chat_type=5)
- Note mentions (`note_mention_handlers.py`, chat_type=6/7/8)

Both broadcast a real-time activity to NEWLY-mentioned users and persist
the FULL current mention set into `ActivityFact.mentioned_user_ids` so
prior recipients keep their feed entry on reload. When the full set is
empty (every mention removed from the body) the row is deleted.

This module captures the upsert/delete dance in one place so the two
handlers stay aligned. Tweaks to the activity shape (new fields, fan-out
rules) live here, not in each surface handler.
"""

from flask_socketio import send

from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import methodType, http_request_with_token

logger = CustomLogger.setup_logger()


def emit_mention_activity(
    *,
    access_token,
    team_id,
    sender_user_id,
    sender_user_name,
    chat_type,
    chat_id,
    chat_name,
    activity_id,
    message_unique_key,
    first_line_content,
    ts_mentioned_at,
    newly_mentioned_user_ids,
    all_mentioned_user_ids,
    # Optional, only set for task-body activities. Notes leave these unset.
    task_id=None,
    project_id=None,
    project_name=None,
    # Optional human-readable task id ("<project.code>-<n>") supplied by the
    # caller (frontend already has it in scope). The REST history endpoint
    # computes the same value at read time; surfacing it on the live
    # broadcast lets the activity chip render the friendly id without
    # waiting for a refetch. Null/empty falls back to "#<taskId>" via the
    # frontend `formatTaskDisplayId` util.
    display_id=None,
):
    """Upsert an ActivityFact row and broadcast to newly-mentioned users.

    `newly_mentioned_user_ids` drives the per-user real-time toast loop;
    `all_mentioned_user_ids` is what the persisted row stores so prior
    recipients keep their feed entry on next reload. An empty `all_*`
    triggers a DELETE on the activity row instead of an upsert — this is
    how "remove every @mention from the body" cleans up.
    """
    ACTIVITY_TYPE = 1

    # When the user cleared every mention, the row must go away —
    # otherwise previously-mentioned users would keep seeing the stale
    # feed entry. DELETE already exists in activity_views.py and scopes
    # by (team, activity_id) via JSON body.
    if not all_mentioned_user_ids:
        logger.info("emit_mention_activity: clearing %s (all mentions removed)", activity_id)
        http_request_with_token(
            access_token=access_token,
            method=methodType.DELETE,
            url="chat/activity/",
            data={"team_id": team_id, "activity_id": activity_id},
        )
        return

    activity = {
        "wsType": "activity",
        "activityId": activity_id,
        "activityType": ACTIVITY_TYPE,
        "chatType": chat_type,
        "chatId": int(chat_id),
        "chatName": chat_name,
        "dmPartnerUserId": "",
        "dmPartnerUserName": "",
        "dmPartnerUserEmail": "",
        "isThread": False,
        "threadId": 0,
        "messageId": 0,
        "messageUniqueKey": message_unique_key,
        "threadMessageUniqueKey": "",
        "taskId": int(task_id) if task_id is not None else 0,
        "displayId": display_id or None,
        "projectId": int(project_id) if project_id is not None else 0,
        "projectName": project_name or "",
        "firstLineContent": first_line_content,
        "latestReaction": {
            "emoji": "",
            "sender": {
                "userName": "",
                "userId": "",
                "avatarImgPath": "",
                "tsLastSeen": "",
                "tsJoined": "",
                "customStatus": "",
            },
            "tsSent": "",
        },
        "senderId": sender_user_id,
        "senderName": sender_user_name,
        "reactions": [],
        "tsSent": ts_mentioned_at,
        # Payload carries the FULL set so the activity feed shows every
        # recipient (chat-type-agnostic mention routing in
        # activity-handlers.ts filters by `myself ∈ mentionedUserIds`).
        "mentionedUserIds": list(all_mentioned_user_ids),
        "isRead": False,
    }

    # Real-time toast goes only to NEWLY-mentioned users; users already
    # in the set saw their toast on an earlier edit. They keep their
    # feed entry through the `all_*` write below.
    for send_to in list(newly_mentioned_user_ids):
        logger.debug(f"`{sender_user_id}` sent to `{send_to}`")
        send(activity, to=send_to, callback=acknowledge)

    activity_to_db = {
        "team": team_id,
        "activity_id": activity_id,
        "activity_type": ACTIVITY_TYPE,
        "chat_type": chat_type,
        "chat_id": int(chat_id),
        "chat_name": chat_name,
        "dm_partner_user": None,
        "is_thread": False,
        "thread_id": 0,
        "message_id": 0,
        "message_unique_key": message_unique_key,
        "thread_message_unique_key": None,
        "task": int(task_id) if task_id is not None else None,
        "project": int(project_id) if project_id is not None else None,
        "first_line_content": first_line_content,
        "latest_reaction": {
            "emoji": "",
            "sender": {
                "userName": "",
                "userId": "",
                "avatarImgPath": "",
                "tsLastSeen": "",
                "tsJoined": "",
                "customStatus": "",
            },
            "tsSent": "",
        },
        "latest_reaction_user": None,
        "sender": sender_user_id,
        "receiver": None,
        "reactions": [],
        # Persist the FULL set so loadActivityHistory returns the row
        # to every prior recipient, not just the latest delta.
        "mentioned_user_ids": list(all_mentioned_user_ids),
    }

    http_request_with_token(
        access_token=access_token,
        method=methodType.PUT,
        url="chat/activity/",
        data=activity_to_db,
    )

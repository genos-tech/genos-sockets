import sys

sys.path.append("..")

from flask_socketio import send
from flask import request

from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from utils.mention_handler import resolve_groups
from django_request_handlers.main_handler import methodType, http_request_with_token

logger = CustomLogger.setup_logger()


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
        ts_mentioned_at = data["ts_mentioned_at"]
        mentioned_user_ids = data["mentioned_user_ids"]
        # `mentioned_group_ids` is optional — older clients omit it.
        # Resolve to member user_ids server-side so the group→user
        # membership stays canonical on the backend (the frontend's
        # local cache might be stale).
        mentioned_group_ids = data.get("mentioned_group_ids") or []
        if mentioned_group_ids:
            resolved_user_ids = resolve_groups(
                access_token, set(str(g) for g in mentioned_group_ids)
            )
            # Dedupe: a user mentioned both directly AND via group still
            # only receives one notification.
            mentioned_user_ids = list({str(u) for u in mentioned_user_ids} | resolved_user_ids)

        # Set to '1', but if the comment includes mentions, the activityId and activityType
        # will be updated in the react/frontend side by using mentionedUserIds.
        ACTIVITY_TYPE = 1
        CHAT_TYPE = 4
        activity = {
            "wsType": "activity",
            "activityId": "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
                activity_type=ACTIVITY_TYPE,
                chat_type=CHAT_TYPE,
                chat_id=project_id,
                thread_id=0,
                message_id=int(task_id),  # Use task_id for the task body mentioning
            ),
            "activityType": ACTIVITY_TYPE,
            "chatType": CHAT_TYPE,
            "chatId": int(project_id),
            "chatName": project_name,
            "dmPartnerUserId": "",
            "dmPartnerUserName": "",
            "dmPartnerUserEmail": "",
            "isThread": False,
            "threadId": 0,
            "messageId": 0,  # Use '0' for the task body mentioning
            "messageUniqueKey": f"{project_id}-{task_id}",
            "threadMessageUniqueKey": "",
            "taskId": int(task_id),
            "projectId": int(project_id),
            "projectName": project_name,
            "firstLineContent": f"Mentioned in the task body: {task_title}",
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
            "senderId": connected_user_id,
            "senderName": connected_user_name,
            "reactions": [],
            "tsSent": ts_mentioned_at,
            "mentionedUserIds": list(mentioned_user_ids),
            "isRead": False,
        }

        for send_to in list(mentioned_user_ids):
            logger.debug(f"`{connected_user_id}` sent to `{send_to}`")
            send(activity, to=send_to, callback=acknowledge)

        activity_to_db = {
            "team": team_id,
            "activity_id": "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
                activity_type=ACTIVITY_TYPE,
                chat_type=CHAT_TYPE,
                chat_id=project_id,
                thread_id=0,
                message_id=int(task_id),  # Use task_id for the task body mentioning
            ),
            "activity_type": ACTIVITY_TYPE,
            "chat_type": CHAT_TYPE,
            "chat_id": int(project_id),
            "chat_name": project_name,
            "dm_partner_user": None,
            "is_thread": False,
            "thread_id": 0,
            "message_id": 0,  # Use '0' for the task body mentioning
            "message_unique_key": f"{project_id}-{task_id}",
            "thread_message_unique_key": None,
            "task": int(task_id),
            "project": int(project_id),
            "first_line_content": f"Mentioned in the task body: {task_title}",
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
            "sender": connected_user_id,
            "receiver": None,
            "reactions": [],
            "mentioned_user_ids": list(mentioned_user_ids),
        }

        http_request_with_token(
            access_token=access_token,
            method=methodType.PUT,
            url="chat/activity/",
            data=activity_to_db,
        )

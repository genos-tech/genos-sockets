import sys

sys.path.append("..")

from flask_socketio import send
from flask import request

from utils.common import generate_first_line
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import methodType, http_request_with_token
from utils.mention_handler import new_task_comment_mentions, update_task_comment_mentions


logger = CustomLogger.setup_logger()


def register_task_comment_events(socketio):
    @socketio.on("task_comment")
    def handle_task_comment(data):
        logger.info(f"task_comment: user={request.args.get('userName')}")

        team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        method_type = data["method_type"]
        task_id = -1
        project_name = data["project_name"]
        is_private = data["is_private"]
        mentioned_user_ids = []

        if method_type == methodType.POST.value:
            # Insert a task comment
            task_id = data["task_id"]
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.POST,
                url="task/comment/",
                data={
                    "task_id": task_id,
                    "sender_id": connected_user_id,
                    "comment_body": data["comment_body"],
                },
            )

            mentioned_user_ids = new_task_comment_mentions(
                access_token=access_token,
                comment_body=data["comment_body"],
                post_data={
                    "team_id": team_id,
                    "task_id": task_id,
                    "is_thread_binary": 0,
                    "comment_id": response["comment_id"],
                },
            )

            response_data = {
                "wsType": "task",
                "isReactionUpdated": False,
                "projectId": data["project_id"],
                "taskId": task_id,
                "commentId": response["comment_id"],
                "commentBody": response["comment_body"],
                "tsSent": response["ts_sent_at"],
                "tsUpdated": response["ts_updated_at"],
                "senderId": response["sender"],
                "isEdited": False,
                "isPrivate": is_private,
            }

        elif method_type == methodType.PUT.value:
            # Insert a task comment
            task_id = data["task_id"]
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.PUT,
                url="task/comment/",
                data={
                    "task_id": task_id,
                    "comment_id": data["comment_id"],
                    "comment_body": data["comment_body"],
                },
            )

            deleted_user_ids, mentioned_user_ids = update_task_comment_mentions(
                access_token=access_token,
                comment_body=data["comment_body"],
                queries={
                    "team_id": team_id,
                    "task_id": task_id,
                    "is_thread_binary": 0,
                    "comment_id": data["comment_id"],
                },
            )

            response_data = {
                "wsType": "task",
                "projectId": data["project_id"],
                "taskId": task_id,
                "commentId": response["comment_id"],
                "commentBody": response["comment_body"],
                "tsSent": response["ts_sent_at"],
                "tsUpdated": response["ts_updated_at"],
                "senderId": response["sender"],
                "isEdited": True,
                "isPrivate": is_private,
            }

        # Set to '1', but if the comment includes mentions, the activityId and activityType
        # will be updated in the react/frontend side by using mentionedUserIds.
        ACTIVITY_TYPE = 1
        IS_THREAD = 0
        CHAT_TYPE = 4
        activity = {
            "wsType": "activity",
            "activityId": "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
                activity_type=ACTIVITY_TYPE,
                chat_type=CHAT_TYPE,
                chat_id=data["project_id"],
                thread_id=0,
                message_id=int(
                    str(task_id) + str(response["comment_id"])
                ),  # NOTE: concat to make it unique
            ),
            "activityType": ACTIVITY_TYPE,
            "chatType": CHAT_TYPE,
            "chatId": int(data["project_id"]),
            "chatName": project_name,
            "dmPartnerUserId": "",
            "dmPartnerUserName": "",
            "dmPartnerUserEmail": "",
            "isThread": IS_THREAD == 1,
            "threadId": 0,
            "messageId": int(response["comment_id"]),
            "messageUniqueKey": f"{data["project_id"]}-{task_id}",
            "threadMessageUniqueKey": "",
            "taskId": int(task_id) if task_id else None,
            # Human-readable task id forwarded from the client; see
            # message_handlers.py for the rationale.
            "displayId": data.get("display_id") or None,
            "projectId": int(data["project_id"]),
            "projectName": project_name,
            "firstLineContent": generate_first_line(data["comment_body"][0]),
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
            "tsSent": response["ts_sent_at"],
            "mentionedUserIds": mentioned_user_ids,
            "isRead": False,
        }

        send_to = f"prj-{data["project_id"]}"
        logger.debug(f"`{connected_user_id}` sent to `{send_to}`")
        send(response_data, to=send_to, callback=acknowledge)
        send(activity, to=send_to, callback=acknowledge)

        activity_to_db = {
            "team": team_id,
            "activity_id": "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
                activity_type=ACTIVITY_TYPE,
                chat_type=CHAT_TYPE,
                chat_id=data["project_id"],
                thread_id=0,
                message_id=int(
                    str(task_id) + str(response["comment_id"])
                ),  # NOTE: concat to make it unique
            ),
            "activity_type": ACTIVITY_TYPE,
            "chat_type": CHAT_TYPE,
            "chat_id": int(data["project_id"]),
            "chat_name": project_name,
            "dm_partner_user": None,
            "is_thread": False,
            "thread_id": 0,
            "message_id": int(response["comment_id"]),
            "message_unique_key": f"{data["project_id"]}-{task_id}",
            "thread_message_unique_key": None,
            "task": int(task_id),
            "project": int(data["project_id"]),
            "first_line_content": generate_first_line(data["comment_body"][0]),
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
            "mentioned_user_ids": mentioned_user_ids,
        }

        http_request_with_token(
            access_token=access_token,
            method=methodType.PUT,
            url="chat/activity/",
            data=activity_to_db,
        )

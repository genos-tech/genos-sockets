import sys

sys.path.append("..")

from flask_socketio import send
from flask import request
from pprint import pprint

from utils.common import generate_first_line
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import methodType, http_request_with_token
from utils.mention_handler import new_task_comment_mentions, update_task_comment_mentions


logger = CustomLogger.setup_logger()


def register_task_comment_events(socketio):
    @socketio.on("task_comment")
    def handle_task_comment(data):
        logger.info("================ Receive Task Comment ================")
        logger.debug("request.args:")
        pprint(request.args)
        logger.debug("data:")
        pprint(data)

        team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        method_type = data["method_type"]
        task_id = -1
        project_name = data["project_name"]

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
            }

        # Set to '1', but if the comment includes mentions, the activityId and activityType
        # will be updated in the react/frontend side by using mentionedUserIds.
        ACTIVITY_TYPE = 1
        IS_THREAD = 0
        CHAT_TYPE = 4
        activity = {
            "wsType": "activity",
            "activityId": "{activity_type}-{chat_type}-{chat_id}-{message_id}".format(
                activity_type=ACTIVITY_TYPE,
                chat_type=CHAT_TYPE,
                chat_id=data["project_id"],
                message_id=response["comment_id"],
            ),
            "activityType": ACTIVITY_TYPE,
            "chatType": CHAT_TYPE,
            "chatId": int(data["project_id"]),
            "chatName": project_name,
            "dmPartnerUser": {
                "userName": "",
                "userId": "",
                "avatarImgPath": "",
                "tsLastSeen": "",
                "tsJoined": "",
                "customStatus": "",
            },
            "isThread": IS_THREAD == 1,
            "threadId": -1,
            "messageId": int(response["comment_id"]),
            "messageUniqueKey": f"{data["project_id"]}-{task_id}",
            "threadMessageUniqueKey": "",
            "taskId": int(task_id) if task_id else None,
            "project": {
                "projectId": int(data["project_id"]),
                "projectName": project_name,
                "isJoined": True,
                "systemUserId": None,
            },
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
            "sender": {
                "userName": connected_user_name,
                "userId": connected_user_id,
                "avatarImgPath": "",
            },
            "reactions": {"myReactions": [], "allReactions": []},
            "tsSent": response["ts_sent_at"],
            "mentionedUserIds": mentioned_user_ids,
        }

        send_to = f"prj-{data["project_id"]}"
        logger.debug(f"`{connected_user_id}` sent to `{send_to}`")
        send(response_data, to=send_to, callback=acknowledge)
        send(activity, to=send_to, callback=acknowledge)

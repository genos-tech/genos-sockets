import sys

sys.path.append("..")

from flask_socketio import send
from flask import request

from utils.common import get_utc_now_millisec_str, generate_first_line
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import methodType, http_request_with_token


logger = CustomLogger.setup_logger()

ACTIVITY_TYPE = 2
CHAT_TYPE = 4


def register_task_comment_reaction_events(socketio):
    @socketio.on("task_comment_reaction")
    def handle_reaction(data):
        logger.info(f"task_comment_reaction: user={request.args.get('userName')}")

        connected_user_team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        method_type = data["method_type"]
        project_name = data["project_name"]

        # Insert a new reaction
        if method_type == methodType.POST.value:
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.POST,
                url="task/comment/reaction/",
                data={
                    "team_id": data["team_id"],
                    "sender_id": connected_user_id,
                    "task_id": data["task_id"],
                    "comment_id": data["comment_id"],
                    "reaction_emoji": data["reaction_emoji"],
                },
            )

        # Delete the existing reaction
        elif method_type == methodType.DELETE.value:
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.DELETE,
                url="task/comment/reaction/",
                queries={
                    "team_id": data["team_id"],
                    "sender_id": connected_user_id,
                    "task_id": data["task_id"],
                    "comment_id": data["comment_id"],
                    "reaction_emoji": data["reaction_emoji"],
                },
            )

        tsNow = get_utc_now_millisec_str()
        reaction = {
            "id": int(response["reaction_id"]),
            "emoji": data["reaction_emoji"],
            "sender": {
                "userName": connected_user_name,
                "userId": connected_user_id,
                "avatarImgPath": "",
                "tsLastSeen": "",
                "tsJoined": "",
                "customStatus": "",
            },
            "tsSent": tsNow,
        }
        activity = {
            "wsType": "activity",
            "activityId": "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
                activity_type=ACTIVITY_TYPE,
                chat_type=CHAT_TYPE,
                chat_id=data["project_id"],
                thread_id=0,
                message_id=int(
                    str(data["task_id"]) + str(response["comment_id"])
                ),  # NOTE: concat to make it unique
            ),
            "activityType": ACTIVITY_TYPE,
            "chatType": CHAT_TYPE,
            "chatId": int(data["project_id"]),
            "chatName": project_name,
            "dmPartnerUserId": "",
            "dmPartnerUserName": "",
            "dmPartnerUserEmail": "",
            "isThread": False,
            "threadId": 0,
            "messageId": int(response["comment_id"]),
            "messageUniqueKey": f"{data['project_id']}-{data['task_id']}",
            "threadMessageUniqueKey": "",
            "taskId": int(data["task_id"]) if data["task_id"] else None,
            # Human-readable task id forwarded from the client; see
            # message_handlers.py for the rationale.
            "displayId": data.get("display_id") or None,
            "projectId": int(data["project_id"]),
            "projectName": project_name,
            "firstLineContent": generate_first_line(data["comment_body"][0]),
            "latestReaction": {
                "emoji": data["reaction_emoji"],
                "sender": {
                    "userName": connected_user_name,
                    "userId": connected_user_id,
                    "avatarImgPath": "",
                    "tsLastSeen": "",
                    "tsJoined": "",
                    "customStatus": "",
                },
                "tsSent": tsNow,
            },
            "latest_reaction_user": connected_user_id,
            "senderId": data["comment_sender_id"],
            "senderName": connected_user_name,
            "reactions": [reaction],
            "tsSent": tsNow,
            "isRead": False,
        }

        send_to = f"prj-{data['project_id']}"
        logger.debug(f"`{connected_user_id}` sent to `{send_to}`")
        send(activity, to=send_to, callback=acknowledge)

        # Send a message to the attendees in the project so they can
        # update their comments in the task.
        send(
            {
                "wsType": "task",
                "msg": "Task comment updated.",
                "NOTE": "This should be the same as the common message sync approach.",
            },
            to=send_to,
            callback=acknowledge,
        )

        # Save the reaction only when `sender != reaction_user`
        if str(data["comment_sender_id"]) != str(connected_user_id):
            activity_to_db = {
                "team": connected_user_team_id,
                "activity_id": "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
                    activity_type=ACTIVITY_TYPE,
                    chat_type=CHAT_TYPE,
                    chat_id=data["project_id"],
                    thread_id=0,
                    message_id=int(
                        str(data["task_id"]) + str(response["comment_id"])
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
                "message_unique_key": f"{data['project_id']}-{data['task_id']}",
                "thread_message_unique_key": None,
                "task": int(data["task_id"]),
                "project": int(data["project_id"]),
                "first_line_content": generate_first_line(data["comment_body"][0]),
                "latest_reaction": {
                    "emoji": data["reaction_emoji"],
                    "sender": {
                        "userName": connected_user_name,
                        "userId": connected_user_id,
                        "avatarImgPath": "",
                        "tsLastSeen": "",
                        "tsJoined": "",
                        "customStatus": "",
                    },
                    "tsSent": tsNow,
                },
                "sender": data["comment_sender_id"],
                "receiver": None,
                "reactions": [reaction],
                "mentioned_user_ids": [],
            }

            http_request_with_token(
                access_token=access_token,
                method=methodType.PUT,
                url="chat/activity/",
                data=activity_to_db,
            )

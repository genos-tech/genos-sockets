import sys

sys.path.append("..")

from flask_socketio import send
from flask import request
from pprint import pprint

from utils.common import get_utc_now_millisec_str, generate_first_line
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import methodType, http_request_with_token


logger = CustomLogger.setup_logger()


def register_task_comment_reaction_events(socketio):
    @socketio.on("task_comment_reaction")
    def handle_reaction(data):
        logger.info("================ Receive Task Comment Reaction ================")
        logger.debug("request.args:")
        pprint(request.args)
        logger.debug("data:")
        pprint(data)

        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        method_type = data["method_type"]
        project_name = data["project_name"]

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

        ACTIVITY_TYPE = 2
        IS_THREAD = 0
        CHAT_TYPE = 4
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
            "messageUniqueKey": f"{data["project_id"]}-{data["task_id"]}",
            "threadMessageUniqueKey": "",
            "taskId": int(data["task_id"]) if data["task_id"] else None,
            "project": {
                "projectId": int(data["project_id"]),
                "projectName": project_name,
                "isJoined": True,
                "systemUserId": None,
            },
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
            "sender": {
                "userName": data["comment_sender_name"],
                "userId": data["comment_sender_id"],
                "avatarImgPath": "",
            },
            "reactions": {"myReactions": [reaction], "allReactions": [reaction]},
            "tsSent": tsNow,
        }

        send_to = f"prj-{data["project_id"]}"
        logger.debug(f"`{connected_user_id}` sent to `{send_to}`")
        send(activity, to=send_to, callback=acknowledge)

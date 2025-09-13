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


def register_message_reaction_events(socketio):
    @socketio.on("message_reaction")
    def handle_reaction(data):
        logger.info("================ Receive Message Reaction ================")
        logger.debug("request.args:")
        pprint(request.args)
        logger.debug("data:")
        pprint(data)

        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        method_type = data["method_type"]
        current_emojis = list(data["current_emojis"])
        is_reaction_deleted = False
        send_activity = data.get("send_activity", True)

        if method_type == methodType.POST.value:
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.POST,
                url="chat/reaction/",
                data={
                    "team_id": data["team_id"],
                    "sender_id": connected_user_id,
                    "chat_type": data["chat_type"],
                    "chat_id": data["chat_id"],
                    "thread_id": data["thread_id"],
                    "message_id": data["message_id"],
                    "is_thread_binary": data["is_thread_binary"],
                    "reaction_emoji": data["reaction_emoji"],
                },
            )

        elif method_type == methodType.DELETE.value:
            is_reaction_deleted = True
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.DELETE,
                url="chat/reaction/",
                queries={
                    "team_id": data["team_id"],
                    "sender_id": connected_user_id,
                    "chat_type": data["chat_type"],
                    "chat_id": data["chat_id"],
                    "thread_id": data["thread_id"],
                    "message_id": data["message_id"],
                    "is_thread_binary": data["is_thread_binary"],
                    "reaction_emoji": data["reaction_emoji"],
                },
            )

        updated_message = {}
        if int(data["is_thread_binary"]) == 0:
            if int(data["chat_type"]) == 1:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="dm/message/",
                    queries={
                        "user_id": connected_user_id,
                        "dm_id": data["chat_id"],
                        "message_id": data["message_id"],
                    },
                )
            elif int(data["chat_type"]) == 2:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="gm/message/",
                    queries={
                        "user_id": connected_user_id,
                        "gm_id": data["chat_id"],
                        "message_id": data["message_id"],
                    },
                )
            elif int(data["chat_type"]) in [3, 4]:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="pm/message/",
                    queries={
                        "user_id": connected_user_id,
                        "project_id": data["chat_id"],
                        "message_id": data["message_id"],
                    },
                )

            updated_message["isThread"] = False
        else:
            if int(data["chat_type"]) == 1:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="dm/threadMessage/",
                    queries={
                        "user_id": connected_user_id,
                        "dm_id": data["chat_id"],
                        "thread_id": data["thread_id"],
                        "message_id": data["message_id"],
                    },
                )
            elif int(data["chat_type"]) == 2:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="gm/threadMessage/",
                    queries={
                        "user_id": connected_user_id,
                        "gm_id": data["chat_id"],
                        "thread_id": data["thread_id"],
                        "message_id": data["message_id"],
                    },
                )
            elif int(data["chat_type"]) in [3, 4]:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="pm/threadMessage/",
                    queries={
                        "user_id": connected_user_id,
                        "project_id": data["chat_id"],
                        "thread_id": data["thread_id"],
                        "message_id": data["message_id"],
                    },
                )

            updated_message["isThread"] = True

        if int(data["chat_type"]) == 1:
            dm_partner_user = http_request_with_token(
                access_token=access_token,
                method=methodType.GET,
                url="team/getTeamMemberInfo/",
                queries={"team_id": data["team_id"], "user_id": data["dm_partner_user_id"]},
            )
        else:
            dm_partner_user = {
                "userName": "",
                "userId": "",
                "avatarImgPath": "",
                "tsLastSeen": "",
                "tsJoined": "",
                "customStatus": "",
            }

        if int(data["chat_type"]) == 1:
            chat_name = dm_partner_user["userName"]
        else:
            chat_name = data["chat_name"]

        updated_message["wsType"] = "chat"
        updated_message["isReactionUpdated"] = True
        updated_message["chatType"] = data["chat_type"]
        updated_message["chatName"] = chat_name
        updated_message["dmPartnerUser"] = dm_partner_user
        updated_message["isEdited"] = True

        if is_reaction_deleted == False:
            ACTIVITY_TYPE = 2
            tsNow = get_utc_now_millisec_str()
            is_thread = int(data["is_thread_binary"])
            current_emojis.append(
                {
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
            )

            thread_id = data["thread_id"] if is_thread == 1 else -1

            if int(data["chat_type"]) == 3:
                message_unique_key = f"{data["chat_id"]}-{updated_message.get("taskId", -1)}"
                if is_thread == 1:
                    thread_message_unique_key = f"{data["chat_id"]}-{updated_message.get("taskId", -1)}-{data["message_id"]}"
                else:
                    thread_message_unique_key = ""
            else:
                if is_thread == 1:
                    message_unique_key = f"{data["chat_id"]}-{thread_id}"
                    thread_message_unique_key = (
                        f"{data["chat_id"]}-{thread_id}-{data["message_id"]}"
                    )
                else:
                    message_unique_key = f"{data["chat_id"]}-{data["message_id"]}"
                    thread_message_unique_key = ""

            if is_thread == 1:
                activity_id = (
                    "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
                        activity_type=ACTIVITY_TYPE,
                        chat_type=data["chat_type"],
                        chat_id=data["chat_id"],
                        thread_id=thread_id,
                        message_id=data["message_id"],
                    )
                )
            else:
                activity_id = "{activity_type}-{chat_type}-{chat_id}-{message_id}".format(
                    activity_type=ACTIVITY_TYPE,
                    chat_type=data["chat_type"],
                    chat_id=data["chat_id"],
                    message_id=data["message_id"],
                )

            activity = {
                "wsType": "activity",
                "activityId": activity_id,
                "activityType": ACTIVITY_TYPE,
                "chatType": data["chat_type"],
                "chatId": int(data["chat_id"]),
                "chatName": chat_name,
                "dmPartnerUser": dm_partner_user,
                "isThread": is_thread == 1,
                "threadId": thread_id,
                "messageId": int(data["message_id"]),
                "messageUniqueKey": message_unique_key,
                "threadMessageUniqueKey": thread_message_unique_key,
                "taskId": updated_message.get("taskId", -1),
                "firstLineContent": generate_first_line(data["message_body"][0]),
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
                "sender": updated_message["sender"],
                "receiver": updated_message["receiver"],
                "reactions": {"myReactions": current_emojis, "allReactions": current_emojis},
                "tsSent": tsNow,
            }

        send_to = None
        match int(data["chat_type"]):
            case 1:
                send_to = f"dm-{data["chat_id"]}"
            case 2:
                send_to = f"gm-{data["chat_id"]}"
            case 3:
                send_to = f"prj-{data["chat_id"]}"
            case 4:
                send_to = f"prj-{data["chat_id"]}"

        if send_to:
            logger.info(f"Broadcasting the following message to everyone in `{send_to}`")
            send(updated_message, to=send_to, callback=acknowledge)
            pprint(updated_message)

            if is_reaction_deleted == False and send_activity == True:
                send(activity, to=send_to, callback=acknowledge)
                pprint(activity)
        else:
            logger.info(
                f"Failed to set `send_to` variable due to unexpected `chat_type`: {data["chat_type"]}"
            )

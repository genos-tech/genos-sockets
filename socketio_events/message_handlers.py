import sys

sys.path.append("..")

from flask_socketio import emit
from flask_socketio import send, emit
from flask import request
from pprint import pprint

from utils.common import (
    get_jst_now_millisec_str,
    extract_ts_without_msec,
)
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import methodType, http_request_with_token


logger = CustomLogger.setup_logger()


def register_message_events(socketio):
    @socketio.on("message")
    def handle_message(data):
        logger.info("================ Receive Message ================")
        logger.debug("request.args:")
        pprint(request.args)
        logger.debug("data:")
        pprint(data)

        team_id = request.args.get("teamId")
        sender_user_name = request.args.get("userName")
        sender_user_id = request.args.get("userId")
        access_token = request.headers.get("Authorization")

        method_type = data["methodType"]
        message_body = data["message"]
        dest_cg_name = data["destCGName"]
        dest_cg_id = int(data["destCGId"])
        is_dm = data["isDm"]
        chat_type = int(data["chatType"])
        dm_partner_user_id = data["dmPartnerUserId"]
        task_id = data["taskId"]
        task_status = data["taskStatus"]
        system_user_id = data["systemUserId"]

        message_id_for_put_method = data["messageIdForPut"]

        if access_token in ["", None]:
            logger.error(f"Something wrong in access_token: {access_token}")
            emit(
                "auth_error",
                {"message": "Authorization token is missing or invalid"},
                to=dest_cg_id,
            )
        elif is_dm == True and (dm_partner_user_id == None or dm_partner_user_id == ""):
            logger.error(
                f"dm_partner_user_id is required to send dm message: {dm_partner_user_id}"
            )
            emit(
                "params_error",
                {"message": "dm_partner_user_id is required to send dm message"},
                to=dest_cg_id,
            )
        else:
            sent_at = get_jst_now_millisec_str()
            message_id = None
            if is_dm:
                if dest_cg_id == -1:
                    # Check DM existence
                    response = http_request_with_token(
                        access_token=access_token,
                        method=methodType.GET,
                        url="dm/checkExistence/",
                        queries={
                            "team_id": team_id,
                            "user_1_id": sender_user_id,
                            "user_2_id": dm_partner_user_id,
                        },
                    )

                    if response.get("dm_exists", None) == None:
                        emit(
                            "param_error",
                            {"message": "Can't find dm_exists from the response body."},
                        )
                        logger.error(response)
                        dest_cg_id = None
                    else:
                        # Create a new DM
                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.POST,
                            url="dm/create/",
                            data={
                                "team": team_id,
                                "user_1_id": sender_user_id,
                                "user_2_id": dm_partner_user_id,
                            },
                        )
                        dest_cg_id = int(response["dm_id"])

                if dest_cg_id:
                    if method_type == methodType.POST.value:
                        # insert a dm message
                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.POST,
                            url="dm/addMessage/",
                            data={
                                "dm_id": dest_cg_id,
                                "sender_id": sender_user_id,
                                "receiver_id": dm_partner_user_id,
                                "message_body": message_body,
                            },
                        )
                        message_id = int(response["message_id"])
                        chat_id = dest_cg_id

            else:
                if dest_cg_id == -1:
                    error_msg = f"Destination GM Id is wrong: {dest_cg_id}"
                    emit("param_error", {"message": error_msg})
                    logger.error(error_msg)
                elif chat_type == 2:
                    if method_type == methodType.POST.value:
                        # insert a gm message
                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.POST,
                            url="gm/addMessage/",
                            data={
                                "gm_id": dest_cg_id,
                                "sender_id": sender_user_id,
                                "message_body": message_body,
                            },
                        )
                        message_id = int(response["message_id"])
                        chat_id = dest_cg_id
                elif chat_type == 3:
                    # If `system_user_id` is passed from frontend, a message is coming from system.
                    # Not from actual users.
                    if system_user_id:
                        sender_user_id = system_user_id

                    if task_id == None:
                        error_msg = f"task_id not found: {task_id}"
                        emit("param_error", {"message": error_msg})
                        logger.error(error_msg)

                    chat_id = dest_cg_id

                    if method_type == methodType.POST.value:
                        # insert a pm message
                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.POST,
                            url="pm/singleMessage/",
                            data={
                                "project_id": dest_cg_id,
                                "sender_id": sender_user_id,
                                "message_body": message_body,
                                "task_id": task_id,
                            },
                        )
                        message_id = int(response["message_id"])

                    elif method_type == methodType.PUT.value:
                        # Update a pm message
                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.PUT,
                            url="pm/singleMessage/",
                            data={
                                "project_id": dest_cg_id,
                                "task_id": task_id,
                                "message_id": message_id_for_put_method,
                                "message_body": message_body,
                            },
                        )
                        print("response:", response)
                        message_id = int(response["message_id"])

            if message_id not in [None, -1]:
                try:
                    content_text = " ".join([c["text"] for c in message_body[0]["content"]])
                except:
                    logger.error("Message Body not found: {}".format(message_body))
                    content_text = "Failed to get text..."

                # Get user info
                sender = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="team/getTeamMemberInfo/",
                    queries={"team_id": team_id, "user_id": sender_user_id},
                )

                if is_dm:
                    receiver = http_request_with_token(
                        access_token=access_token,
                        method=methodType.GET,
                        url="team/getTeamMemberInfo/",
                        queries={"team_id": team_id, "user_id": dm_partner_user_id},
                    )
                else:
                    receiver = None

                content = {
                    "wsType": "chat",
                    "chatId": chat_id,
                    "systemUserId": system_user_id,
                    "messageId": int(message_id),
                    "chatName": dest_cg_name,
                    "isDm": is_dm,
                    "chatType": chat_type,
                    "dmPartnerUser": receiver,
                    "isThread": False,
                    "content": message_body,
                    "contentText": content_text,
                    "sender": sender,
                    "taskId": int(task_id) if task_id else None,
                    "taskStatus": task_status if task_status else None,
                    "tsSent": extract_ts_without_msec(sent_at),
                }

                if chat_type in [1, 2]:
                    send_to = f"dm-{dest_cg_id}" if is_dm else f"gm-{dest_cg_id}"
                else:
                    send_to = f"prj-{dest_cg_id}"

                logger.info(f"Broadcasting the following message to everyone in `{send_to}`")
                send(content, to=send_to, callback=acknowledge)
                pprint(content)

            else:
                logger.warning("No message broadcasted")

        logger.info("=================================================")

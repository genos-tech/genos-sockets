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


def register_thread_message_events(socketio):
    @socketio.on("thread_message")
    def handle_thread_message(data):
        logger.info("================ Receive Thread Message ================")
        logger.debug("request.args:")
        pprint(request.args)
        logger.debug("data:")
        pprint(data)

        team_id = request.args.get("teamId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        method_type = data["methodType"]
        is_init = bool(data["isInit"])
        root_message_ts_sent = data["rootMessageTSSent"]
        root_message_sender_id = (
            data["rootMessageSenderId"] if data["rootMessageSenderId"] else None
        )
        root_message_receiver_id = (
            data["rootMessageReceiverId"] if data["rootMessageReceiverId"] else None
        )
        thread_id = int(data["threadId"]) if data["threadId"] else None
        is_dm = bool(data["isDm"])
        chat_type = int(data["chatType"])
        dm_partner_user_id = data["dmPartnerUserId"]
        thread_message_body = data["threadMessage"]
        sender_user_id = data["senderId"]
        sender_user_name = data["senderName"]
        dest_cg_name = data["destCGName"]
        dest_cg_id = int(data["destCGId"])
        task_id = data["taskId"]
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
        elif dest_cg_id == -1:
            """
            DM must exist cause this is thread message handler.
            Thead can't exist without DM.
            """
            logger.error("Unexpected dest_cg_id: -1")
            emit(
                "params_error",
                {"message": "Unexpected dest_cg_id: -1"},
                to=dest_cg_id,
            )
        else:
            # Even "isInit" is true, if there is messages
            # in the thread already, do nothing in to latter steps.
            do_nothing = False

            if is_init:
                sent_at = root_message_ts_sent
                sender_user_id = root_message_sender_id
                receiver_user_id = root_message_receiver_id
                if chat_type == 1:
                    # Check DM thread existence
                    response = http_request_with_token(
                        access_token=access_token,
                        method=methodType.GET,
                        url="dm/checkThreadExistence/",
                        queries={"dm_id": dest_cg_id, "thread_id": thread_id},
                    )
                    res = response["dm_thread_exists"]
                elif chat_type == 2:
                    # Check GM thread existence
                    response = http_request_with_token(
                        access_token=access_token,
                        method=methodType.GET,
                        url="gm/checkThreadExistence/",
                        queries={"gm_id": dest_cg_id, "thread_id": thread_id},
                    )
                    res = response["gm_thread_exists"]
                elif chat_type == 3:
                    # Check PM thread existence
                    response = http_request_with_token(
                        access_token=access_token,
                        method=methodType.GET,
                        url="pm/checkThreadExistence/",
                        queries={"project_id": dest_cg_id, "thread_id": thread_id},
                    )
                    res = response["pm_thread_exists"]

                # If a thead exists already, do nothing.
                if res:
                    do_nothing = True

            else:
                sent_at = get_jst_now_millisec_str()
                receiver_user_id = dm_partner_user_id

            if is_dm:
                chat_group_name = (
                    dest_cg_name if connected_user_name == sender_user_name else sender_user_name
                )
            else:
                chat_group_name = dest_cg_name

            if do_nothing:
                logger.debug("Do Nothing")
                content = {"chatId": None}
            else:
                if chat_type == 1:
                    if method_type == methodType.POST.value:
                        # insert a dm thread message
                        data = {
                            "dm_id": dest_cg_id,
                            "thread_id": thread_id,
                            "parent_message_id": thread_id,
                            "sender_id": sender_user_id,
                            "receiver_id": receiver_user_id,
                            "message_body": thread_message_body,
                            "task": int(task_id) if task_id else None,
                        }

                        if is_init:
                            data["ts_sent"] = root_message_ts_sent

                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.POST,
                            url="dm/addThreadMessage/",
                            data=data,
                        )

                        message_id = int(response["thread_message_id"])

                elif chat_type == 2:
                    if method_type == methodType.POST.value:
                        # insert a gm thread message
                        data = {
                            "gm_id": dest_cg_id,
                            "thread_id": thread_id,
                            "parent_message_id": thread_id,
                            "sender_id": sender_user_id,
                            "message_body": thread_message_body,
                            "task": int(task_id) if task_id else None,
                        }

                        if is_init:
                            data["ts_sent"] = root_message_ts_sent

                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.POST,
                            url="gm/addThreadMessage/",
                            data=data,
                        )

                        message_id = int(response["thread_message_id"])

                elif chat_type == 3:
                    if system_user_id:
                        sender_user_id = system_user_id

                    if method_type == methodType.POST.value:
                        # insert a pm thread message
                        data = {
                            "project_id": dest_cg_id,
                            "thread_id": thread_id,
                            "parent_message_id": thread_id,
                            "sender_id": sender_user_id,
                            "message_body": thread_message_body,
                            "task_id": int(task_id) if task_id else None,
                        }

                        if is_init:
                            data["ts_sent"] = root_message_ts_sent

                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.POST,
                            url="pm/singleThreadMessage/",
                            data=data,
                        )

                        message_id = int(response["thread_message_id"])
                        thread_id = int(response["thread_id"])

                if message_id not in [None, -1]:
                    try:
                        content_text = " ".join(
                            [c["text"] for c in thread_message_body[0]["content"]]
                        )
                    except:
                        logger.error(
                            "Thread message body not found: {}".format(thread_message_body)
                        )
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
                        "chatId": dest_cg_id,
                        "systemUserId": system_user_id,
                        "threadId": int(thread_id),
                        "messageId": message_id,
                        "chatName": chat_group_name,
                        "isDm": is_dm,
                        "chatType": chat_type,
                        "dmPartnerUser": receiver,
                        "isThread": True,
                        "content": thread_message_body,
                        "contentText": content_text,
                        "sender": sender,
                        "taskId": int(task_id) if task_id else None,
                        "taskStatus": None,
                        "tsSent": extract_ts_without_msec(sent_at),
                    }
                else:
                    content = {"chatId": None}

            logger.info("Broadcasting the following thread message to everyone")

            if chat_type in [1, 2]:
                send_to = f"dm-{dest_cg_id}" if is_dm else f"gm-{dest_cg_id}"
            else:
                send_to = f"prj-{dest_cg_id}"

            logger.info(f"Broadcasting the following message to everyone in `{send_to}`")
            send(content, to=send_to, callback=acknowledge)
            pprint(content)

        logger.info("=================================================")

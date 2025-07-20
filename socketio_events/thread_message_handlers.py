import sys

sys.path.append("..")

from flask_socketio import emit
from flask_socketio import send, emit
from flask import request

from utils.common import (
    get_jst_now_millisec_str,
    extract_ts_without_msec,
)
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from utils.djnago_backend_api import BASEURL, http_request_with_token

logger = CustomLogger.setup_logger()


def register_thread_message_events(socketio):
    @socketio.on("thread_message")
    def handle_thread_message(data):
        logger.info("================ Receive Thread Message ================")

        team_id = request.args.get("teamId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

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

        logger.info("Received message from client via socket")
        logger.info(f"Thread Id: {thread_id}")
        logger.info(f"Thread message: {thread_message_body}")
        logger.info(f"Sender name: {sender_user_name}")
        logger.info(f"Sender Id: {sender_user_id}")
        logger.info(f"Receiver name: {dest_cg_name}")
        logger.info(f"Receiver Id: {dm_partner_user_id}")
        logger.info(f"is_dm: {is_dm}")
        logger.info(f"root_message_ts_sent: {root_message_ts_sent}")
        logger.info(f"root_message_sender_id: {root_message_sender_id}")
        logger.info(f"root_message_receiver_id: {root_message_receiver_id}")
        logger.info(f"Is Init message: {is_init}")
        logger.info(
            f"{sender_user_name} said: {thread_message_body} (sent to {dm_partner_user_id})"
        )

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
                if is_dm:
                    # API V2 request
                    method = "GET"
                    url = f"{BASEURL}/dm/checkThreadExistence/"
                    queries = {
                        "dm_id": dest_cg_id,
                        "thread_id": thread_id,
                    }
                    q = []
                    for k, v in queries.items():
                        q.append(f"{k}={v}")
                    if q != []:
                        url += "?{}".format("&".join(q))
                    data = {}
                    print(url)
                    response = http_request_with_token(method, url, data, access_token)
                    res = response["dm_thread_exists"]
                else:
                    # API V2 request
                    method = "GET"
                    url = f"{BASEURL}/gm/checkThreadExistence/"
                    queries = {
                        "gm_id": dest_cg_id,
                        "thread_id": thread_id,
                    }
                    q = []
                    for k, v in queries.items():
                        q.append(f"{k}={v}")

                    if q != []:
                        url += "?{}".format("&".join(q))
                    data = {}
                    print(url)
                    response = http_request_with_token(method, url, data, access_token)
                    res = response["gm_thread_exists"]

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
                    # API V2 request
                    # insert the message
                    method = "POST"
                    url = f"{BASEURL}/dm/addThreadMessage/"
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

                    print("url:", url)
                    response = http_request_with_token(method, url, data, access_token)
                    print("DM thread added")
                    print(response)
                    message_id = int(response["thread_message_id"])
                elif chat_type == 2:
                    # API V2 request
                    # insert the message
                    method = "POST"
                    url = f"{BASEURL}/gm/addThreadMessage/"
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

                    print("url:", url)
                    response = http_request_with_token(method, url, data, access_token)
                    print(response)
                    message_id = int(response["thread_message_id"])
                elif chat_type == 3:
                    if system_user_id:
                        sender_user_id = system_user_id
                    # insert the pm thread message
                    method = "POST"
                    url = f"{BASEURL}/pm/singleThreadMessage/"
                    data = {
                        "project_id": dest_cg_id,
                        "thread_id": thread_id,
                        "parent_message_id": thread_id,
                        "sender_id": sender_user_id,
                        "message_body": thread_message_body,
                        "task": int(task_id) if task_id else None,
                    }
                    if is_init:
                        data["ts_sent"] = root_message_ts_sent

                    print("url:", url)
                    response = http_request_with_token(method, url, data, access_token)
                    print(response)
                    message_id = int(response["thread_message_id"])

                if message_id not in [None, -1]:
                    try:
                        # TODO: Need to consider the case that the first line
                        # (i.e., message_body[0]) is empty but later exists.
                        content_text = thread_message_body[0]["content"][-1]["text"]
                    except:
                        print("In thread message WS:", thread_message_body)
                        content_text = "Failed to get text..."

                    # Get user info
                    method = "GET"
                    url = f"{BASEURL}/team/getTeamMemberInfo/"
                    queries = {"team_id": team_id, "user_id": sender_user_id}
                    q = []
                    for k, v in queries.items():
                        q.append(f"{k}={v}")

                    if q != []:
                        url += "?{}".format("&".join(q))
                    data = {}
                    print(url)
                    sender = http_request_with_token(method, url, data, access_token)

                    if is_dm:
                        method = "GET"
                        url = f"{BASEURL}/team/getTeamMemberInfo/"
                        queries = {"team_id": team_id, "user_id": dm_partner_user_id}
                        q = []
                        for k, v in queries.items():
                            q.append(f"{k}={v}")

                        if q != []:
                            url += "?{}".format("&".join(q))
                        data = {}
                        print(url)
                        receiver = http_request_with_token(method, url, data, access_token)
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
            logger.info(content)

        logger.info("=================================================")

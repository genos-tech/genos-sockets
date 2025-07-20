import sys

sys.path.append("..")

from flask_socketio import emit
from flask_socketio import join_room, send, emit
from flask import request

from utils.common import get_jst_now_without_millisec_str
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from utils.djnago_backend_api import BASEURL, http_request_with_token

logger = CustomLogger.setup_logger()


def register_join_events(socketio):
    @socketio.on("join")
    def handle_join(data):
        logger.info("============== Joining DM/GM ==============")

        connected_users_team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")

        joining_chat_id = data["joiningCGId"]
        joining_chat_name = data["joiningCGName"]
        dm_partner_user_id = data["dmPartnerUserId"]  # use only if id_dm == True
        is_dm = bool(data["isDm"])
        chat_type = int(data["chatType"])

        access_token = request.headers.get("Authorization")
        if access_token == "":
            emit(
                "auth_error",
                {"message": "Authorization token is missing or invalid"},
            )
            logger.error("Authorization token is missing or invalid")
        else:
            logger.info(f"Team Id: {connected_users_team_id}")
            logger.info(f"Joining to (Id): {joining_chat_id}")
            logger.info(f"Joining to (name): {joining_chat_name}")
            logger.info(f"Attendee Id: {connected_user_id}")
            logger.info(f"is_dm: {is_dm}")

            # Join DM
            if is_dm:
                # if dm doesn't exist, create it.
                if int(joining_chat_id) == -1:
                    if dm_partner_user_id == "" or dm_partner_user_id == None:
                        emit(
                            "param_error",
                            {"message": "dmPartnerUserId is wrong"},
                        )
                        logger.error("Authorization token is missing or invalid")
                    else:
                        # Check DM existence
                        method = "GET"
                        url = f"{BASEURL}/dm/checkExistence/"
                        queries = {
                            "team_id": connected_users_team_id,
                            "user_1_id": connected_user_id,
                            "user_2_id": dm_partner_user_id,
                        }
                        q = []
                        for k, v in queries.items():
                            q.append(f"{k}={v}")
                        if q != []:
                            url += "?{}".format("&".join(q))
                        data = {}
                        print(url)
                        response = http_request_with_token(method, url, data, access_token)
                        print(response)

                        if response.get("dm_exists", None) == None:
                            print("[ERROR]:", response)
                        else:
                            # Create DM
                            method = "POST"
                            url = f"{BASEURL}/dm/create/"
                            data = {
                                "team": connected_users_team_id,
                                "user_1_id": connected_user_id,
                                "user_2_id": dm_partner_user_id,
                            }
                            print("url:", url)
                            response = http_request_with_token(method, url, data, access_token)
                            print(response)
                            joining_chat_id = response["dm_id"]

                            message_body = [
                                {
                                    "type": "paragraph",
                                    "content": [{"type": "text", "text": "Joined", "styles": {}}],
                                },
                                {
                                    "type": "paragraph",
                                    "content": [{"type": "text", "text": "", "styles": {}}],
                                },
                            ]

                            # Get user info
                            method = "GET"
                            url = f"{BASEURL}/team/getTeamMemberInfo/"
                            queries = {
                                "team_id": connected_users_team_id,
                                "user_id": connected_user_id,
                            }
                            q = []
                            for k, v in queries.items():
                                q.append(f"{k}={v}")

                            if q != []:
                                url += "?{}".format("&".join(q))
                            data = {}
                            print(url)
                            sender = http_request_with_token(method, url, data, access_token)

                            method = "GET"
                            url = f"{BASEURL}/team/getTeamMemberInfo/"
                            queries = {
                                "team_id": connected_users_team_id,
                                "user_id": dm_partner_user_id,
                            }
                            q = []
                            for k, v in queries.items():
                                q.append(f"{k}={v}")

                            if q != []:
                                url += "?{}".format("&".join(q))
                            data = {}
                            print(url)
                            receiver = http_request_with_token(method, url, data, access_token)

                            # Add initial message
                            method = "POST"
                            url = f"{BASEURL}/dm/addMessage/"
                            data = {
                                "dm_id": joining_chat_id,
                                "sender_id": connected_user_id,
                                "receiver_id": dm_partner_user_id,
                                "message_body": message_body,
                            }
                            print("url:", url)
                            response = http_request_with_token(method, url, data, access_token)
                            print(response)

                            try:
                                # TODO: Need to consider the case that the first line
                                # (i.e., message_body[0]) is empty but later exists.
                                content_text = message_body[0]["content"][-1]["text"]
                            except:
                                print("In join WS", message_body)
                                content_text = "Failed to get text..."

                            content = {
                                "wsType": "chat",
                                "chatId": joining_chat_id,
                                "messageId": 1,
                                "chatName": joining_chat_name,
                                "isDm": is_dm,
                                "chatType": chat_type,
                                "dmPartnerUser": receiver,
                                "isThread": False,
                                "content": message_body,
                                "contentText": content_text,
                                "sender": sender,
                                "taskId": None,
                                "taskStatus": None,
                                "tsSent": get_jst_now_without_millisec_str(),
                            }

                            join_room(f"dm-{joining_chat_id}")
                            send_to = f"dm-{joining_chat_id}"
                            logger.info(
                                f"Broadcasting the following message to everyone in `{send_to}`"
                            )
                            send(content, to=send_to, callback=acknowledge)

                        logger.info(
                            f"{connected_user_name} has joined the group `dm-{joining_chat_id}`"
                        )
                        join_room(f"dm-{joining_chat_id}")
            else:
                # Join GM
                if chat_type == 2:
                    # API V2 request
                    method = "POST"
                    url = f"{BASEURL}/gm/join/"
                    data = {"gm_id": joining_chat_id, "attendee_id": connected_user_id}
                    print("url:", url)
                    response = http_request_with_token(method, url, data, access_token)
                    print(response)

                    logger.info(
                        f"{connected_user_name} has joined the group `gm-{joining_chat_id}`"
                    )
                    join_room(f"gm-{joining_chat_id}")
                # Join PM(Project)
                elif chat_type == 3:
                    # API V2 request
                    method = "POST"
                    url = f"{BASEURL}/project/join/"
                    data = {
                        "team_id": connected_users_team_id,
                        "project_id": joining_chat_id,
                        "attendee_id": connected_user_id,
                    }
                    print("url:", url)
                    response = http_request_with_token(method, url, data, access_token)
                    print(response)

                    logger.info(
                        f"{connected_user_name} has joined the group `gm-{joining_chat_id}`"
                    )
                    join_room(f"gm-{joining_chat_id}")
                else:
                    print("Unexpected chatType:", chat_type)

        logger.info("=================================================")

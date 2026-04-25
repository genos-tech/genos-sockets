import sys

sys.path.append("..")

from flask_socketio import join_room, send, emit
from flask import request
from pprint import pprint

from utils.common import get_jst_now_without_millisec_str
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import methodType, http_request_with_token


logger = CustomLogger.setup_logger()


def register_join_events(socketio):
    @socketio.on("join")
    def handle_join(data):
        logger.info("============== Joining DM/GM ==============")
        # logger.debug("request.args:")
        # pprint(request.args)
        # logger.debug("data:")
        # pprint(data)

        connected_users_team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")

        joining_chat_id = data["joiningCGId"]
        joining_chat_name = data["joiningCGName"]
        chat_type = int(data["chatType"])

        access_token = request.headers.get("Authorization")
        if access_token in ["", None]:
            error_msg = "Authorization token is missing or invalid"
            emit("auth_error", {"message": error_msg})
            logger.error(error_msg)
        else:
            # Join DM
            if chat_type == 1:
                dm_partner_user_id = data["dmPartnerUserId"]  # use only if id_dm == True

                # if dm doesn't exist, create it.
                if int(joining_chat_id) == -1:
                    if dm_partner_user_id == "" or dm_partner_user_id == None:
                        error_msg = "dmPartnerUserId is wrong"
                        emit("param_error", {"message": error_msg})
                        logger.error(error_msg)
                    else:
                        # Check DM existence
                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.GET,
                            url="dm/checkExistence/",
                            queries={
                                "team_id": connected_users_team_id,
                                "user_1_id": connected_user_id,
                                "user_2_id": dm_partner_user_id,
                            },
                        )

                        dm_exists = response.get("dm_exists", None)

                        if dm_exists == None:
                            emit(
                                "param_error",
                                {"message": "Can't find dm_exists from the response body."},
                            )
                            logger.error(response)
                        elif bool(dm_exists) == False:
                            # Create a new DM
                            response = http_request_with_token(
                                access_token=access_token,
                                method=methodType.POST,
                                url="dm/create/",
                                data={
                                    "team": connected_users_team_id,
                                    "user_1_id": connected_user_id,
                                    "user_2_id": dm_partner_user_id,
                                },
                            )
                            joining_chat_id = response["dm_id"]
                            send_to = f"dm-{joining_chat_id}"
                            message_body = [
                                {
                                    "type": "paragraph",
                                    "content": [
                                        {"type": "text", "text": "Has joined", "styles": {}}
                                    ],
                                },
                                {
                                    "type": "paragraph",
                                    "content": [{"type": "text", "text": "", "styles": {}}],
                                },
                            ]

                            # Get connected user info
                            sender = http_request_with_token(
                                access_token=access_token,
                                method=methodType.GET,
                                url="team/getTeamMemberInfo/",
                                queries={
                                    "team_id": connected_users_team_id,
                                    "user_id": connected_user_id,
                                },
                            )

                            # Get dm-partner user info
                            receiver = http_request_with_token(
                                access_token=access_token,
                                method=methodType.GET,
                                url="team/getTeamMemberInfo/",
                                queries={
                                    "team_id": connected_users_team_id,
                                    "user_id": dm_partner_user_id,
                                },
                            )

                            # Add initial message
                            response = http_request_with_token(
                                access_token=access_token,
                                method=methodType.POST,
                                url="dm/message/",
                                data={
                                    "dm_id": joining_chat_id,
                                    "sender_id": connected_user_id,
                                    "receiver_id": dm_partner_user_id,
                                    "message_body": message_body,
                                },
                            )

                            try:
                                # TODO: Need to consider the case that the first line
                                # (i.e., message_body[0]) is empty but later exists.
                                content_text = " ".join(
                                    [c["text"] for c in message_body[0]["content"]]
                                )
                            except:
                                logger.error(
                                    "Join message Body not found: {}".format(message_body)
                                )
                                content_text = "Failed to get text..."

                            content = {
                                "wsType": "chat",
                                "isReactionUpdated": False,
                                "chatId": joining_chat_id,
                                "messageId": 1,
                                "chatName": joining_chat_name,
                                "chatType": chat_type,
                                "dmPartnerUser": receiver,
                                "isThread": False,
                                "content": message_body,
                                "contentText": content_text,
                                "sender": sender,
                                "receiver": receiver,
                                "taskId": None,
                                "taskStatus": None,
                                "tsSent": get_jst_now_without_millisec_str(),
                                "tsUpdated": get_jst_now_without_millisec_str(),
                            }

                            join_room(send_to)
                            # logger.info(
                            #     f"Broadcasting the following message to everyone in `{send_to}`"
                            # )
                            send(content, to=send_to, callback=acknowledge)

                            # Send the content to the dm partner directly.
                            # If we don't do this, the partner can't get the newly created DM.
                            send(content, to=dm_partner_user_id, callback=acknowledge)

                        send_to = f"dm-{joining_chat_id}"
                        logger.info(f"{connected_user_name} has joined the group `{send_to}`")
                        join_room(send_to)
                else:
                    # If the target DM already exists, just join.
                    join_room(f"dm-{joining_chat_id}")
            else:
                # Join the GM
                if chat_type == 2:
                    response = http_request_with_token(
                        access_token=access_token,
                        method=methodType.POST,
                        url="gm/join/",
                        data={"gm_id": joining_chat_id, "attendee_id": connected_user_id},
                    )
                    join_to = f"gm-{joining_chat_id}"
                    logger.info(f"{connected_user_name} has joined the group `{join_to}`")
                    join_room(join_to)

                # Join the PM(Project)
                elif chat_type == 3:
                    response = http_request_with_token(
                        access_token=access_token,
                        method=methodType.POST,
                        url="project/join/",
                        data={
                            "team_id": connected_users_team_id,
                            "project_id": joining_chat_id,
                            "attendee_id": connected_user_id,
                        },
                    )

                    join_to = f"prj-{joining_chat_id}"
                    logger.info(f"{connected_user_name} has joined the group `{join_to}`")
                    join_room(join_to)

                # Join the MDM (Multi-user DM)
                elif chat_type == 4:
                    join_to = f"mdm-{joining_chat_id}"
                    logger.info(f"{connected_user_name} has joined the MDM `{join_to}`")
                    join_room(join_to)

                else:
                    logger.error(f"Unexpected chatType: {chat_type}")

        logger.info("=================================================")

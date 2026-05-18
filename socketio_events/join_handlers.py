import sys

sys.path.append("..")

from flask_socketio import join_room, send, emit
from flask import request

from utils.common import get_jst_now_without_millisec_str
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import (
    methodType,
    http_request_with_token,
    cached_get,
    fanout_executor,
)

logger = CustomLogger.setup_logger()


def register_join_events(socketio):
    @socketio.on("join")
    def handle_join(data):
        connected_users_team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")

        joining_chat_id = data["joiningCGId"]
        joining_chat_name = data["joiningCGName"]
        chat_type = int(data["chatType"])
        logger.info(f"join: user={connected_user_name} chat={joining_chat_name}")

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

                            # Fetch sender + receiver user info in parallel via
                            # the shared fanout executor; both are cache-warm
                            # (60s TTL) thanks to the message-handler hot path.
                            sender_future = fanout_executor.submit(
                                cached_get,
                                access_token=access_token,
                                url="team/getTeamMemberInfo/",
                                queries={
                                    "team_id": connected_users_team_id,
                                    "user_id": connected_user_id,
                                },
                                ttl=60,
                            )
                            receiver_future = fanout_executor.submit(
                                cached_get,
                                access_token=access_token,
                                url="team/getTeamMemberInfo/",
                                queries={
                                    "team_id": connected_users_team_id,
                                    "user_id": dm_partner_user_id,
                                },
                                ttl=60,
                            )
                            sender = sender_future.result()
                            receiver = receiver_future.result()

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

    @socketio.on("mdm_member_joined")
    def handle_mdm_member_joined(data):
        logger.info(f"mdm_member_joined: mdm={data.get('mdmId')}")
        access_token = request.headers.get("Authorization")
        if access_token in ["", None]:
            emit("auth_error", {"message": "Authorization token is missing or invalid"})
            return

        mdm_id = data.get("mdmId")
        join_message = data.get("joinMessage")
        if not mdm_id or not join_message:
            logger.error("mdm_member_joined: missing mdmId or joinMessage")
            return

        content = {
            "wsType": "chat",
            "isReactionUpdated": False,
            "chatId": int(mdm_id),
            "messageId": int(join_message.get("messageId", 0)),
            "chatName": join_message.get("chatName", ""),
            "chatType": 4,
            "dmPartnerUser": {
                "userName": "",
                "userId": "",
                "avatarImgPath": "",
                "tsLastSeen": "",
                "tsJoined": "",
                "customStatus": "",
            },
            "isThread": False,
            "content": join_message.get("content", []),
            "contentText": join_message.get("contentText", "Has joined"),
            "sender": join_message.get("sender", {}),
            "receiver": {
                "userName": "",
                "userId": "",
                "avatarImgPath": "",
                "tsLastSeen": "",
                "tsJoined": "",
                "customStatus": "",
            },
            "reactions": [],
            "taskId": None,
            "taskStatus": None,
            "tsSent": join_message.get("tsSent", ""),
            "tsUpdated": join_message.get("tsUpdated", ""),
            "isEdited": False,
            "lastReadMessageId": -1,
            "isPrivate": False,
        }

        send_to = f"mdm-{mdm_id}"
        send(content, to=send_to, callback=acknowledge)

        try:
            mdm_members = http_request_with_token(
                access_token=access_token,
                method=methodType.GET,
                url="mdm/members/",
                queries={"mdm_id": mdm_id},
            )
            sender_id = join_message.get("sender", {}).get("userId", "")
            for member in mdm_members.get("members", []):
                member_id = member.get("attendee_id") or member.get("attendee")
                if member_id and str(member_id) != str(sender_id):
                    send(content, to=str(member_id), callback=acknowledge)
        except Exception as e:
            logger.error(f"Failed to broadcast MDM join message: {e}")

    # Mirrors `mdm_member_joined` for the GM (chatType=2) flow. Fires when the
    # GM creator has just POSTed `gm/join/` for each initially-selected member
    # — those members are in the DB now but their live sockets aren't in the
    # `gm-{id}` room yet, so without this their clients would (a) not see the
    # new GM in the sidebar and (b) miss every real-time message until they
    # next reconnect. We broadcast the initial "Has created this group"
    # message to each member's user-id room; the client side detects the
    # unknown GM in `handleGMMessage` and emits "join" to put its own socket
    # in the gm room.
    @socketio.on("gm_members_added")
    def handle_gm_members_added(data):
        logger.info(f"gm_members_added: gm={data.get('gmId')}")
        access_token = request.headers.get("Authorization")
        if access_token in ["", None]:
            emit("auth_error", {"message": "Authorization token is missing or invalid"})
            return

        gm_id = data.get("gmId")
        gm_name = data.get("gmName")
        is_private = bool(data.get("isPrivate", False))
        member_ids = data.get("memberIds", [])
        sender = data.get("sender", {})
        join_message = data.get("joinMessage") or {}
        if not gm_id or not member_ids:
            logger.error("gm_members_added: missing gmId or memberIds")
            return

        ts_now = get_jst_now_without_millisec_str()
        content = {
            "wsType": "chat",
            "isReactionUpdated": False,
            "chatId": int(gm_id),
            "messageId": int(join_message.get("messageId", 1)),
            "chatName": gm_name,
            "chatType": 2,
            "dmPartnerUser": {
                "userName": "",
                "userId": "",
                "avatarImgPath": "",
                "tsLastSeen": "",
                "tsJoined": "",
                "customStatus": "",
            },
            "isThread": False,
            "content": join_message.get("content", []),
            "contentText": join_message.get("contentText", "Has created this group"),
            "sender": sender,
            "receiver": {
                "userName": "",
                "userId": "",
                "avatarImgPath": "",
                "tsLastSeen": "",
                "tsJoined": "",
                "customStatus": "",
            },
            "reactions": [],
            "taskId": None,
            "taskStatus": None,
            "tsSent": join_message.get("tsSent", ts_now),
            "tsUpdated": join_message.get("tsUpdated", ts_now),
            "isEdited": False,
            "lastReadMessageId": -1,
            "isPrivate": is_private,
        }

        sender_id = sender.get("userId", "")
        for member_id in member_ids:
            if member_id and str(member_id) != str(sender_id):
                send(content, to=str(member_id), callback=acknowledge)

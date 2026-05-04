import sys

sys.path.append("..")

from flask_socketio import send, emit
from flask import request

from utils.common import get_jst_now_millisec_str, generate_first_line
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from utils.mention_handler import new_mentions, update_mentions
from django_request_handlers.main_handler import methodType, http_request_with_token


logger = CustomLogger.setup_logger()


def register_message_events(socketio):
    @socketio.on("message")
    def handle_message(data):
        logger.info("================ Receive Message ================")
        # logger.debug("request.args:")
        # pprint(request.args)
        # logger.debug("data:")
        # pprint(data)

        team_id = request.args.get("teamId")
        sender_user_id = request.args.get("userId")
        sender_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        method_type = data.get("methodType")
        message_body = data.get("message")
        dest_cg_name = data.get("destCGName")
        dest_cg_id = int(data.get("destCGId"))
        chat_type = int(data.get("chatType"))
        dm_partner_user_id = data.get("dmPartnerUserId")
        task_id = data.get("taskId")
        task_status = data.get("taskStatus")
        system_user_id = data.get("systemUserId")
        is_private = data.get("isPrivate")
        message_id_for_put_method = data.get("messageIdForPut")
        message_id_for_delete_method = data.get("messageIdForDelete")

        if access_token in ["", None]:
            logger.error(f"Something wrong in access_token: {access_token}")
            emit(
                "auth_error",
                {"message": "Authorization token is missing or invalid"},
                to=dest_cg_id,
            )
        elif method_type == methodType.DELETE.value:
            send_to = None
            match chat_type:
                case 1:
                    send_to = f"dm-{dest_cg_id}"
                case 2:
                    send_to = f"gm-{dest_cg_id}"
                case 3:
                    send_to = f"prj-{dest_cg_id}"
                case 4:
                    send_to = f"mdm-{dest_cg_id}"

            if send_to:
                send(
                    {
                        "wsType": "chat",
                        "isThread": False,
                        "isDeleted": True,
                        "chatType": chat_type,
                        "chatId": dest_cg_id,
                        "messageId": message_id_for_delete_method,
                    },
                    to=send_to,
                    callback=acknowledge,
                )
        elif chat_type == 1 and (dm_partner_user_id == None or dm_partner_user_id == ""):
            logger.error(
                f"dm_partner_user_id is required to send dm message: {dm_partner_user_id}"
            )
            emit(
                "param_error",
                {"message": "dm_partner_user_id is required to send dm message"},
                to=dest_cg_id,
            )
        else:
            is_edited = False
            ts_created = get_jst_now_millisec_str()
            ts_updated = get_jst_now_millisec_str()
            message_id = None

            mentioned_user_ids = []
            last_read_message_id = -1

            if chat_type == 1:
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

                    dm_exists = response.get("dm_exists", None)
                    dm_id = response.get("dm_id", None)

                    if dm_exists == None:
                        emit(
                            "param_error",
                            {"message": "Can't find dm_exists from the response body."},
                        )
                        logger.error(response)
                        dest_cg_id = None
                    elif bool(dm_exists) == False:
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
                    else:
                        dest_cg_id = int(dm_id)

                if dest_cg_id:
                    if method_type == methodType.POST.value:
                        # insert a dm message
                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.POST,
                            url="dm/message/",
                            data={
                                "dm_id": dest_cg_id,
                                "sender_id": sender_user_id,
                                "receiver_id": dm_partner_user_id,
                                "message_body": message_body,
                            },
                        )

                        ts_created = response["ts_sent_at"]
                        ts_updated = response["ts_updated_at"]
                        message_id = int(response["message_id"])
                        last_read_message_id = int(response["last_read_message_id"])
                        chat_id = dest_cg_id

                        mentioned_user_ids = new_mentions(
                            access_token=access_token,
                            message_body=message_body,
                            post_data={
                                "team_id": team_id,
                                "chat_type": chat_type,
                                "chat_id": chat_id,
                                "is_thread_binary": 0,
                                "thread_id": 0,
                                "message_id": message_id,
                            },
                        )

                    elif method_type == methodType.PUT.value:
                        # update a dm message
                        if message_id_for_put_method:
                            response = http_request_with_token(
                                access_token=access_token,
                                method=methodType.PUT,
                                url="dm/message/",
                                data={
                                    "dm_id": dest_cg_id,
                                    "message_id": message_id_for_put_method,
                                    "message_body": message_body,
                                    "task_id": task_id,
                                },
                            )

                            ts_created = response["ts_sent_at"]
                            ts_updated = response["ts_updated_at"]
                            message_id = int(response["message_id"])
                            last_read_message_id = int(response["last_read_message_id"])
                            chat_id = dest_cg_id
                            is_edited = True

                            deleted_user_ids, mentioned_user_ids = update_mentions(
                                access_token=access_token,
                                message_body=message_body,
                                queries={
                                    "team_id": team_id,
                                    "chat_type": chat_type,
                                    "chat_id": chat_id,
                                    "is_thread_binary": 0,
                                    "thread_id": 0,
                                    "message_id": message_id,
                                },
                            )

                        else:
                            logger.error("messageIdForPut is required.")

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
                            url="gm/message/",
                            data={
                                "gm_id": dest_cg_id,
                                "sender_id": sender_user_id,
                                "message_body": message_body,
                            },
                        )

                        ts_created = response["ts_sent_at"]
                        ts_updated = response["ts_updated_at"]
                        message_id = int(response["message_id"])
                        last_read_message_id = int(response["last_read_message_id"])
                        chat_id = dest_cg_id

                        mentioned_user_ids = new_mentions(
                            access_token=access_token,
                            message_body=message_body,
                            post_data={
                                "team_id": team_id,
                                "chat_type": chat_type,
                                "chat_id": chat_id,
                                "is_thread_binary": 0,
                                "thread_id": 0,
                                "message_id": message_id,
                            },
                        )

                    elif method_type == methodType.PUT.value:
                        # update a gm message
                        if message_id_for_put_method:
                            response = http_request_with_token(
                                access_token=access_token,
                                method=methodType.PUT,
                                url="gm/message/",
                                data={
                                    "gm_id": dest_cg_id,
                                    "message_id": message_id_for_put_method,
                                    "message_body": message_body,
                                    "task_id": task_id,
                                },
                            )

                            ts_created = response["ts_sent_at"]
                            ts_updated = response["ts_updated_at"]
                            message_id = int(response["message_id"])
                            last_read_message_id = int(response["last_read_message_id"])
                            chat_id = dest_cg_id
                            is_edited = True

                            deleted_user_ids, mentioned_user_ids = update_mentions(
                                access_token=access_token,
                                message_body=message_body,
                                queries={
                                    "team_id": team_id,
                                    "chat_type": chat_type,
                                    "chat_id": chat_id,
                                    "is_thread_binary": 0,
                                    "thread_id": 0,
                                    "message_id": message_id,
                                },
                            )

                        else:
                            logger.error("messageIdForPut is required.")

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
                            url="pm/message/",
                            data={
                                "project_id": dest_cg_id,
                                "sender_id": sender_user_id,
                                "message_body": message_body,
                                "task_id": task_id,
                            },
                        )

                        ts_created = response["ts_sent_at"]
                        ts_updated = response["ts_updated_at"]
                        message_id = int(response["message_id"])
                        last_read_message_id = int(response["last_read_message_id"])
                        chat_id = dest_cg_id

                        mentioned_user_ids = new_mentions(
                            access_token=access_token,
                            message_body=message_body,
                            post_data={
                                "team_id": team_id,
                                "chat_type": chat_type,
                                "chat_id": chat_id,
                                "is_thread_binary": 0,
                                "thread_id": 0,
                                "message_id": message_id,
                            },
                        )

                    elif method_type == methodType.PUT.value:
                        # Update a pm message
                        if message_id_for_put_method or task_id:
                            response = http_request_with_token(
                                access_token=access_token,
                                method=methodType.PUT,
                                url="pm/message/",
                                data={
                                    "project_id": dest_cg_id,
                                    "task_id": task_id,
                                    "message_id": message_id_for_put_method,
                                    "message_body": message_body,
                                },
                            )

                            ts_created = response["ts_sent_at"]
                            ts_updated = response["ts_updated_at"]
                            message_id = int(response["message_id"])
                            last_read_message_id = int(response["last_read_message_id"])
                            chat_id = dest_cg_id
                            is_edited = True

                            deleted_user_ids, mentioned_user_ids = update_mentions(
                                access_token=access_token,
                                message_body=message_body,
                                queries={
                                    "team_id": team_id,
                                    "chat_type": chat_type,
                                    "chat_id": chat_id,
                                    "is_thread_binary": 0,
                                    "thread_id": 0,
                                    "message_id": message_id,
                                },
                            )

                        else:
                            logger.error("Either task_id or messageIdForPut is required at least.")

                elif chat_type == 4:
                    chat_id = dest_cg_id

                    if method_type == methodType.POST.value:
                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.POST,
                            url="mdm/message/",
                            data={
                                "mdm_id": dest_cg_id,
                                "sender_id": sender_user_id,
                                "message_body": message_body,
                            },
                        )

                        ts_created = response["ts_sent_at"]
                        ts_updated = response["ts_updated_at"]
                        message_id = int(response["message_id"])
                        last_read_message_id = int(response.get("last_read_message_id", -1))
                        chat_id = dest_cg_id

                        mentioned_user_ids = new_mentions(
                            access_token=access_token,
                            message_body=message_body,
                            post_data={
                                "team_id": team_id,
                                "chat_type": chat_type,
                                "chat_id": chat_id,
                                "is_thread_binary": 0,
                                "thread_id": 0,
                                "message_id": message_id,
                            },
                        )

                    elif method_type == methodType.PUT.value:
                        if message_id_for_put_method:
                            response = http_request_with_token(
                                access_token=access_token,
                                method=methodType.PUT,
                                url="mdm/message/",
                                data={
                                    "mdm_id": dest_cg_id,
                                    "message_id": message_id_for_put_method,
                                    "message_body": message_body,
                                    "task_id": task_id,
                                },
                            )

                            ts_created = response["ts_sent_at"]
                            ts_updated = response["ts_updated_at"]
                            message_id = int(response["message_id"])
                            last_read_message_id = int(response.get("last_read_message_id", -1))
                            chat_id = dest_cg_id
                            is_edited = True

                            deleted_user_ids, mentioned_user_ids = update_mentions(
                                access_token=access_token,
                                message_body=message_body,
                                queries={
                                    "team_id": team_id,
                                    "chat_type": chat_type,
                                    "chat_id": chat_id,
                                    "is_thread_binary": 0,
                                    "thread_id": 0,
                                    "message_id": message_id,
                                },
                            )

                        else:
                            logger.error("messageIdForPut is required.")

            if message_id not in [None, -1]:
                content_text = generate_first_line(message_body[0])

                # Get user info
                sender = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="team/getTeamMemberInfo/",
                    queries={"team_id": team_id, "user_id": sender_user_id},
                )

                # For DM
                if chat_type == 1:
                    chat_group_name = dest_cg_name
                    receiver = http_request_with_token(
                        access_token=access_token,
                        method=methodType.GET,
                        url="team/getTeamMemberInfo/",
                        queries={"team_id": team_id, "user_id": dm_partner_user_id},
                    )
                    dm_partner_user = sender
                else:
                    chat_group_name = dest_cg_name
                    receiver = {
                        "userName": "",
                        "userId": "",
                        "avatarImgPath": "",
                        "tsLastSeen": "",
                        "tsJoined": "",
                        "customStatus": "",
                    }
                    dm_partner_user = {
                        "userName": "",
                        "userId": "",
                        "avatarImgPath": "",
                        "tsLastSeen": "",
                        "tsJoined": "",
                        "customStatus": "",
                    }

                content = {
                    "wsType": "chat",
                    "isReactionUpdated": False,
                    "chatId": chat_id,
                    "systemUserId": system_user_id,
                    "messageId": int(message_id),
                    "chatName": chat_group_name,
                    "chatType": chat_type,
                    "dmPartnerUser": dm_partner_user,
                    "isThread": False,
                    "content": message_body,
                    "contentText": content_text,
                    "sender": sender,
                    "receiver": receiver,
                    "reactions": [],
                    "taskId": int(task_id) if task_id else None,
                    "taskStatus": task_status if task_status else None,
                    "tsSent": ts_created,
                    "tsUpdated": ts_updated,
                    "isEdited": is_edited,
                    "lastReadMessageId": last_read_message_id,
                    "isPrivate": is_private,
                }

                # Set to '1', but if the message includes mentions, the activityId and activityType
                # will be updated in the react/frontend side by using mentionedUserIds.
                ACTIVITY_TYPE = 1
                if chat_type == 3:
                    message_unique_key = f"{chat_id}-{int(task_id) if task_id else -1}"
                else:
                    message_unique_key = f"{chat_id}-{message_id}"

                dm_partner_user_id = dm_partner_user.get("userId", "")
                dm_partner_user_name = dm_partner_user.get("userName", "")
                dm_partner_user_email = dm_partner_user.get("userEmail", "")
                sender_id = sender.get("userId", "")
                sender_name = sender.get("userName", "")

                activity = {
                    "wsType": "activity",
                    "activityId": "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
                        activity_type=ACTIVITY_TYPE,
                        chat_type=chat_type,
                        chat_id=chat_id,
                        thread_id=0,
                        message_id=message_id,
                    ),
                    "activityType": ACTIVITY_TYPE,
                    "chatType": chat_type,
                    "chatId": int(chat_id),
                    "chatName": dest_cg_name,
                    "dmPartnerUserId": dm_partner_user_id,
                    "dmPartnerUserName": dm_partner_user_name,
                    "dmPartnerUserEmail": dm_partner_user_email,
                    "isThread": False,
                    "threadId": 0,
                    "messageId": int(message_id),
                    "messageUniqueKey": message_unique_key,
                    "threadMessageUniqueKey": "",
                    "taskId": int(task_id) if task_id else None,
                    "firstLineContent": content_text,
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
                    "senderId": sender_id,
                    "senderName": sender_name,
                    "receiver": receiver,
                    "reactions": [],
                    "tsSent": ts_created,
                    "mentionedUserIds": mentioned_user_ids,
                    "isRead": False,
                }

                send_to = None
                match chat_type:
                    case 1:
                        send_to = f"dm-{dest_cg_id}"
                    case 2:
                        send_to = f"gm-{dest_cg_id}"
                    case 3:
                        send_to = f"prj-{dest_cg_id}"
                    case 4:
                        send_to = f"mdm-{dest_cg_id}"

                if send_to:
                    send(content, to=send_to, callback=acknowledge)

                    if chat_type == 4:
                        try:
                            mdm_members = http_request_with_token(
                                access_token=access_token,
                                method=methodType.GET,
                                url="mdm/members/",
                                queries={"mdm_id": dest_cg_id},
                            )
                            for member in mdm_members.get("members", []):
                                member_id = member.get("attendee_id") or member.get("attendee")
                                if member_id and str(member_id) != str(sender_user_id):
                                    send(content, to=str(member_id), callback=acknowledge)
                        except Exception as e:
                            logger.error(f"Failed to send MDM message to members: {e}")

                    if mentioned_user_ids or chat_type == 2:
                        send(activity, to=send_to, callback=acknowledge)
                else:
                    logger.info(
                        f"Failed to set `send_to` variable due to unexpected `chat_type`: {chat_type}"
                    )

                dm_partner_user_id = dm_partner_user.get("userId", None)
                task_id = int(task_id) if task_id else None
                if task_id:
                    project = dest_cg_id if chat_type == 3 else None
                else:
                    project = None

                # Recap: This is not Thread nor Reaction activity.
                # Insert the activity to the database only when the message contains mention(s) or a GM message.
                if mentioned_user_ids or chat_type == 2:
                    activity_to_db = {
                        "team": team_id,
                        "activity_id": "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
                            activity_type=ACTIVITY_TYPE,
                            chat_type=chat_type,
                            chat_id=chat_id,
                            thread_id=0,
                            message_id=message_id,
                        ),
                        "activity_type": ACTIVITY_TYPE,
                        "chat_type": chat_type,
                        "chat_id": int(chat_id),
                        "chat_name": dest_cg_name,
                        "dm_partner_user": dm_partner_user_id,
                        "is_thread": False,
                        "thread_id": 0,
                        "message_id": int(message_id),
                        "message_unique_key": message_unique_key,
                        "thread_message_unique_key": None,
                        "task": task_id,
                        "project": project,
                        "first_line_content": content_text,
                        "latest_reaction": {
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
                        "latest_reaction_user": None,
                        "sender": sender["userId"],
                        "receiver": receiver["userId"],
                        "reactions": [],
                        "mentioned_user_ids": mentioned_user_ids,
                    }

                    http_request_with_token(
                        access_token=access_token,
                        method=methodType.PUT,
                        url="chat/activity/",
                        data=activity_to_db,
                    )

            else:
                logger.warning("No message broadcasted")

        logger.info("=================================================")

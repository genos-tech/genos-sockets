import sys

sys.path.append("..")

from flask_socketio import send, emit
from flask import request

from utils.common import get_jst_now_millisec_str, generate_first_line
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from utils.legacy_chat_ws_traffic import record_legacy_chat_event
from utils.mention_handler import new_mentions, update_mentions
from django_request_handlers.main_handler import (
    methodType,
    http_request_with_token,
    cached_get,
    fanout_executor,
)

logger = CustomLogger.setup_logger()


# 1=DM, 2=GM, 3=PM (project), 4=MDM (matches reference/chat_type_codes memory).
# `url` is the Django POST/PUT endpoint, `id_field` is the JSON key Django
# expects for the chat-group id, `room` is the Flask-SocketIO room prefix.
CHAT_TYPE_CONFIG = {
    1: {"url": "dm/message/", "id_field": "dm_id", "room": "dm"},
    2: {"url": "gm/message/", "id_field": "gm_id", "room": "gm"},
    3: {"url": "pm/message/", "id_field": "project_id", "room": "prj"},
    4: {"url": "mdm/message/", "id_field": "mdm_id", "room": "mdm"},
}


def _room_for(chat_type, chat_id):
    cfg = CHAT_TYPE_CONFIG.get(chat_type)
    return f"{cfg['room']}-{chat_id}" if cfg else None


def register_message_events(socketio):
    @socketio.on("message")
    def handle_message(data):
        team_id = request.args.get("teamId")
        sender_user_id = request.args.get("userId")
        sender_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        method_type = data.get("methodType")
        # Phase 1 of the legacy-chat-WS retirement. WARN-level so the
        # deletion gate can grep for hits independently of the INFO
        # log directly below.
        record_legacy_chat_event(
            "message",
            user_name=sender_user_name,
            user_id=sender_user_id,
        )
        logger.info(
            f"message: user={sender_user_name} method={method_type} chat={data.get('destCGId')}"
        )
        message_body = data.get("message")
        dest_cg_name = data.get("destCGName")
        dest_cg_id = int(data.get("destCGId"))
        chat_type = int(data.get("chatType"))
        dm_partner_user_id = data.get("dmPartnerUserId")
        task_id = data.get("taskId")
        # Human-readable task id ("<project.code>-<n>") forwarded from the
        # client when the message is task-linked. Lets the activity chip
        # render the friendly id on the live broadcast without a refetch;
        # the REST history endpoint computes the same value DB-side.
        display_id = data.get("displayId")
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
            send_to = _room_for(chat_type, dest_cg_id)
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
            mentioned_via_groups = {}
            last_read_message_id = -1

            cfg = CHAT_TYPE_CONFIG.get(chat_type)

            # DM-specific pre-flight: when destCGId is -1, the client hasn't
            # created the DM yet — check existence and create on demand. For
            # non-DM, -1 is an invalid destination.
            if chat_type == 1 and dest_cg_id == -1:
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
                dm_id_from_resp = response.get("dm_id", None)
                if dm_exists is None:
                    emit(
                        "param_error",
                        {"message": "Can't find dm_exists from the response body."},
                    )
                    logger.error(response)
                    dest_cg_id = None
                elif not bool(dm_exists):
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
                    dest_cg_id = int(dm_id_from_resp)
            elif chat_type != 1 and dest_cg_id == -1:
                error_msg = f"Destination GM Id is wrong: {dest_cg_id}"
                emit("param_error", {"message": error_msg})
                logger.error(error_msg)

            # PM-specific: system-user substitution + task_id requirement.
            # Matches the original behavior of emitting the error but still
            # proceeding to POST (Django will reject task_id=None).
            if chat_type == 3:
                if system_user_id:
                    sender_user_id = system_user_id
                if task_id is None:
                    error_msg = f"task_id not found: {task_id}"
                    emit("param_error", {"message": error_msg})
                    logger.error(error_msg)

            # Common POST/PUT path. Skipped if dest_cg_id became None (DM
            # creation failed) or stayed -1 (non-DM with invalid destination).
            if cfg and dest_cg_id and dest_cg_id != -1:
                base_data = {
                    cfg["id_field"]: dest_cg_id,
                    "message_body": message_body,
                }

                if method_type == methodType.POST.value:
                    post_data = {
                        **base_data,
                        "sender_id": sender_user_id,
                    }
                    if chat_type == 1:
                        post_data["receiver_id"] = dm_partner_user_id
                    if chat_type == 3:
                        post_data["task_id"] = task_id

                    response = http_request_with_token(
                        access_token=access_token,
                        method=methodType.POST,
                        url=cfg["url"],
                        data=post_data,
                    )
                    ts_created = response["ts_sent_at"]
                    ts_updated = response["ts_updated_at"]
                    message_id = int(response["message_id"])
                    last_read_message_id = int(response.get("last_read_message_id", -1))
                    chat_id = dest_cg_id

                    mentioned_user_ids, mentioned_via_groups = new_mentions(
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
                    # PM uniquely allows a PUT with task_id alone.
                    if chat_type == 3:
                        put_ok = bool(message_id_for_put_method or task_id)
                        missing_err = "Either task_id or messageIdForPut is required at least."
                    else:
                        put_ok = bool(message_id_for_put_method)
                        missing_err = "messageIdForPut is required."

                    if put_ok:
                        put_data = {
                            **base_data,
                            "message_id": message_id_for_put_method,
                            "task_id": task_id,
                        }
                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.PUT,
                            url=cfg["url"],
                            data=put_data,
                        )
                        ts_created = response["ts_sent_at"]
                        ts_updated = response["ts_updated_at"]
                        message_id = int(response["message_id"])
                        last_read_message_id = int(response.get("last_read_message_id", -1))
                        chat_id = dest_cg_id
                        is_edited = True

                        deleted_user_ids, mentioned_user_ids, mentioned_via_groups = (
                            update_mentions(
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
                        )
                    else:
                        logger.error(missing_err)

            if message_id not in [None, -1]:
                content_text = generate_first_line(message_body[0])

                chat_group_name = dest_cg_name

                # For DM: fetch sender + receiver in parallel (the only useful
                # parallel path here; non-DM only fetches sender). Cache hits
                # complete instantly so this only adds wall-clock savings when
                # one of the user-info entries is cold.
                if chat_type == 1:
                    sender_future = fanout_executor.submit(
                        cached_get,
                        access_token=access_token,
                        url="team/getTeamMemberInfo/",
                        queries={"team_id": team_id, "user_id": sender_user_id},
                        ttl=60,
                    )
                    receiver_future = fanout_executor.submit(
                        cached_get,
                        access_token=access_token,
                        url="team/getTeamMemberInfo/",
                        queries={"team_id": team_id, "user_id": dm_partner_user_id},
                        ttl=60,
                    )
                    sender = sender_future.result()
                    receiver = receiver_future.result()
                    dm_partner_user = sender
                else:
                    sender = cached_get(
                        access_token=access_token,
                        url="team/getTeamMemberInfo/",
                        queries={"team_id": team_id, "user_id": sender_user_id},
                        ttl=60,
                    )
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
                    "displayId": display_id or None,
                    "taskStatus": task_status if task_status else None,
                    "tsSent": ts_created,
                    "tsUpdated": ts_updated,
                    "isEdited": is_edited,
                    "lastReadMessageId": last_read_message_id,
                    "isPrivate": is_private,
                    # Mirror the activity broadcast's mention list onto the
                    # chat payload so the notification router can suppress
                    # the "chats" intent for recipients who will already get
                    # the more-specific "mentions" intent on the parallel
                    # activity push. The activity is only sent when
                    # `mentioned_user_ids or chat_type == 2`, so the chat
                    # payload's list is always either the truthful mention
                    # set or an empty list (no false positives).
                    "mentionedUserIds": mentioned_user_ids,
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
                    "displayId": display_id or None,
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
                    # Per-user "by group" filter source. Empty `{}` when
                    # the message had no group mentions. See
                    # mention_handler._invert_resolved for the shape.
                    "mentionedViaGroups": mentioned_via_groups,
                    "isRead": False,
                    # Surfaced so the notification router can detect a
                    # PM activity sent by the project's system user
                    # (every PM message goes out as the system user) and
                    # drop the redundant "{projectName} mentioned you in
                    # Project • {projectName}" from the toast title.
                    "systemUserId": system_user_id,
                    # PM activities now carry the project pair so the
                    # frontend's project-image lookup and "Project •
                    # <name>" subject label work without falling back to
                    # the bot's (unset) avatar. For DM/GM/MDM these stay
                    # None — those surfaces don't have a project.
                    "projectId": int(chat_id) if chat_type == 3 else None,
                    "projectName": dest_cg_name if chat_type == 3 else None,
                }

                send_to = _room_for(chat_type, dest_cg_id)

                if send_to:
                    send(content, to=send_to, callback=acknowledge)

                    if chat_type == 4:
                        try:
                            mdm_members = cached_get(
                                access_token=access_token,
                                url="mdm/members/",
                                queries={"mdm_id": dest_cg_id},
                                ttl=30,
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
                        "mentioned_via_groups": mentioned_via_groups,
                    }

                    http_request_with_token(
                        access_token=access_token,
                        method=methodType.PUT,
                        url="chat/activity/",
                        data=activity_to_db,
                    )

            else:
                logger.warning("No message broadcasted")

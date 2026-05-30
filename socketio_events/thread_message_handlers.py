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


def register_thread_message_events(socketio):
    @socketio.on("thread_message")
    def handle_thread_message(data):
        team_id = request.args.get("teamId")
        connected_user_name = request.args.get("userName")
        connected_user_id = request.args.get("userId")
        # Phase 1 of the legacy-chat-WS retirement.
        record_legacy_chat_event(
            "thread_message",
            user_name=connected_user_name,
            user_id=connected_user_id,
        )
        logger.info(f"thread_message: user={connected_user_name} method={data.get('methodType')}")
        access_token = request.headers.get("Authorization")

        method_type = data.get("methodType")
        is_init = bool(data.get("isInit"))
        root_message_ts_sent = data.get("rootMessageTSSent")
        root_message_sender_id = (
            data.get("rootMessageSenderId") if data.get("rootMessageSenderId") else None
        )
        root_message_receiver_id = (
            data.get("rootMessageReceiverId") if data.get("rootMessageReceiverId") else None
        )
        thread_id = int(data.get("threadId")) if data.get("threadId") else None
        chat_type = int(data.get("chatType"))
        dm_partner_user_id = data.get("dmPartnerUserId")
        thread_message_body = data.get("threadMessage")
        sender_user_id = data.get("senderId")
        sender_user_name = data.get("senderName")
        dest_cg_name = data.get("destCGName")
        dest_cg_id = int(data.get("destCGId"))
        task_id = data.get("taskId")
        # Human-readable task id ("<project.code>-<n>") forwarded from
        # the client. See message_handlers for rationale.
        display_id = data.get("displayId")
        system_user_id = data.get("systemUserId")
        is_private = data.get("isPrivate")
        send_activity = data.get("sendActivity", True)

        message_id_for_put_method = data.get("messageIdForPut")
        message_id_for_delete_method = data.get("messageIdForDelete")

        activity = None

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
                    parent_message = http_request_with_token(
                        access_token=access_token,
                        method=methodType.GET,
                        url="dm/message/",
                        queries={
                            "team_id": team_id,
                            "user_id": connected_user_id,
                            "dm_id": dest_cg_id,
                            "message_id": thread_id,
                        },
                    )
                case 2:
                    send_to = f"gm-{dest_cg_id}"
                    parent_message = http_request_with_token(
                        access_token=access_token,
                        method=methodType.GET,
                        url="gm/message/",
                        queries={
                            "team_id": team_id,
                            "user_id": connected_user_id,
                            "gm_id": dest_cg_id,
                            "message_id": thread_id,
                        },
                    )
                case 3:
                    send_to = f"prj-{dest_cg_id}"
                    parent_message = http_request_with_token(
                        access_token=access_token,
                        method=methodType.GET,
                        url="pm/message/",
                        queries={
                            "team_id": team_id,
                            "user_id": connected_user_id,
                            "project_id": dest_cg_id,
                            "message_id": thread_id,
                        },
                    )
                case 4:
                    send_to = f"mdm-{dest_cg_id}"
                    parent_message = http_request_with_token(
                        access_token=access_token,
                        method=methodType.GET,
                        url="mdm/message/",
                        queries={
                            "team_id": team_id,
                            "user_id": connected_user_id,
                            "mdm_id": dest_cg_id,
                            "message_id": thread_id,
                        },
                    )

            updated_parent_message = {
                "wsType": "chat",
                "isReactionUpdated": False,
                "chatType": chat_type,
                "chatId": parent_message["chatId"],
                "systemUserId": system_user_id,
                "messageId": parent_message["messageId"],
                "chatName": dest_cg_name,
                "dmPartnerUser": parent_message.get(
                    "receiver",
                    {
                        "userName": "",
                        "userId": "",
                        "avatarImgPath": "",
                        "tsLastSeen": "",
                        "tsJoined": "",
                        "customStatus": "",
                    },
                ),
                "isThread": False,
                "content": parent_message["content"],
                "contentText": generate_first_line(parent_message["content"][0]),
                "receiver": parent_message["receiver"],
                "sender": parent_message["sender"],
                "tsSent": parent_message["tsSent"],
                "tsUpdated": parent_message["tsUpdated"],
                "numReplies": parent_message["numReplies"],
                # Carry the task-comment count through so the PM bubble's
                # under-bar chip survives this broadcast. Without it the
                # frontend's IDB write (keyed by `${chatId}-${taskId}`)
                # clobbers the chip back to undefined and it disappears.
                # Non-PM endpoints don't return this field, so default to
                # 0 — harmless because non-PM bubbles never read it.
                "taskCommentCount": parent_message.get("taskCommentCount", 0),
                "taskId": parent_message["taskId"],
                # Pass through if the PM message endpoint surfaced it;
                # absent for non-PM endpoints (harmless — chip falls back
                # to "#<taskId>" via `formatTaskDisplayId`).
                "displayId": parent_message.get("displayId"),
                "taskStatus": parent_message["taskStatus"],
                "project": parent_message["project"],
                "reactions": parent_message["reactions"],
                "isEdited": True,
            }

            if send_to:
                # Send a message to delete the thread message.
                send(
                    {
                        "wsType": "chat",
                        "isThread": True,
                        "isDeleted": True,
                        "chatType": chat_type,
                        "chatId": dest_cg_id,
                        "threadId": thread_id,
                        "messageId": message_id_for_delete_method,
                    },
                    to=send_to,
                    callback=acknowledge,
                )

                # Send an update parent message for num of replies.
                send(updated_parent_message, to=send_to, callback=acknowledge)

        elif chat_type == 1 and (dm_partner_user_id == None or dm_partner_user_id == ""):
            logger.error(
                f"dm_partner_user_id is required to send dm message: {dm_partner_user_id}"
            )
            emit(
                "param_error",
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
                "param_error",
                {"message": "Unexpected dest_cg_id: -1"},
                to=dest_cg_id,
            )
        else:
            # Even "isInit" is true, if there is messages
            # in the thread already, do nothing in to latter steps.
            do_nothing = False

            is_edited = False
            ts_created = get_jst_now_millisec_str()
            ts_updated = get_jst_now_millisec_str()

            mentioned_user_ids = []
            mentioned_via_groups = {}

            # Predeclared so PUT branches (which don't fetch a parent)
            # can still safely reference it when building broadcasts —
            # mainly for the PM `taskCommentCount` carry-through.
            parent_message = None

            if is_init:
                ts_created = root_message_ts_sent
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
                    response = http_request_with_token(
                        access_token=access_token,
                        method=methodType.GET,
                        url="pm/checkThreadExistence/",
                        queries={"project_id": dest_cg_id, "thread_id": thread_id},
                    )
                    res = response["pm_thread_exists"]
                elif chat_type == 4:
                    response = http_request_with_token(
                        access_token=access_token,
                        method=methodType.GET,
                        url="mdm/checkThreadExistence/",
                        queries={"mdm_id": dest_cg_id, "thread_id": thread_id},
                    )
                    res = response["mdm_thread_exists"]

                # If a thead exists already, do nothing.
                if res:
                    do_nothing = True

            else:
                receiver_user_id = dm_partner_user_id

            if not do_nothing:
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
                            url="dm/threadMessage/",
                            data=data,
                        )

                        ts_created = response["ts_sent_at"]
                        ts_updated = response["ts_updated_at"]
                        message_id = int(response["thread_message_id"])

                        mentioned_user_ids, mentioned_via_groups = new_mentions(
                            access_token=access_token,
                            message_body=thread_message_body,
                            post_data={
                                "team_id": team_id,
                                "chat_type": chat_type,
                                "chat_id": dest_cg_id,
                                "is_thread_binary": 1,
                                "thread_id": thread_id,
                                "message_id": message_id,
                            },
                        )

                        parent_message = http_request_with_token(
                            access_token=access_token,
                            method=methodType.GET,
                            url="dm/message/",
                            queries={
                                "team_id": team_id,
                                "user_id": connected_user_id,
                                "dm_id": dest_cg_id,
                                "message_id": thread_id,
                            },
                        )

                    elif method_type == methodType.PUT.value:
                        # update a dm thread message
                        data = {
                            "dm_id": dest_cg_id,
                            "thread_id": thread_id,
                            "message_id": message_id_for_put_method,
                            "message_body": thread_message_body,
                        }

                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.PUT,
                            url="dm/threadMessage/",
                            data=data,
                        )

                        ts_created = response["ts_sent_at"]
                        ts_updated = response["ts_updated_at"]
                        message_id = int(response["thread_message_id"])
                        is_edited = True

                        deleted_user_ids, mentioned_user_ids, mentioned_via_groups = (
                            update_mentions(
                                access_token=access_token,
                                message_body=thread_message_body,
                                queries={
                                    "team_id": team_id,
                                    "chat_type": chat_type,
                                    "chat_id": dest_cg_id,
                                    "is_thread_binary": 1,
                                    "thread_id": thread_id,
                                    "message_id": message_id,
                                },
                            )
                        )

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
                            url="gm/threadMessage/",
                            data=data,
                        )

                        ts_created = response["ts_sent_at"]
                        ts_updated = response["ts_updated_at"]
                        message_id = int(response["thread_message_id"])

                        mentioned_user_ids, mentioned_via_groups = new_mentions(
                            access_token=access_token,
                            message_body=thread_message_body,
                            post_data={
                                "team_id": team_id,
                                "chat_type": chat_type,
                                "chat_id": dest_cg_id,
                                "is_thread_binary": 1,
                                "thread_id": thread_id,
                                "message_id": message_id,
                            },
                        )

                        parent_message = http_request_with_token(
                            access_token=access_token,
                            method=methodType.GET,
                            url="gm/message/",
                            queries={
                                "team_id": team_id,
                                "user_id": connected_user_id,
                                "gm_id": dest_cg_id,
                                "message_id": thread_id,
                            },
                        )

                    elif method_type == methodType.PUT.value:
                        # update a gm thread message
                        data = {
                            "gm_id": dest_cg_id,
                            "thread_id": thread_id,
                            "message_id": message_id_for_put_method,
                            "message_body": thread_message_body,
                        }

                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.PUT,
                            url="gm/threadMessage/",
                            data=data,
                        )

                        ts_created = response["ts_sent_at"]
                        ts_updated = response["ts_updated_at"]
                        message_id = int(response["thread_message_id"])
                        is_edited = True

                        deleted_user_ids, mentioned_user_ids, mentioned_via_groups = (
                            update_mentions(
                                access_token=access_token,
                                message_body=thread_message_body,
                                queries={
                                    "team_id": team_id,
                                    "chat_type": chat_type,
                                    "chat_id": dest_cg_id,
                                    "is_thread_binary": 1,
                                    "thread_id": thread_id,
                                    "message_id": message_id,
                                },
                            )
                        )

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
                            url="pm/threadMessage/",
                            data=data,
                        )

                        ts_created = response["ts_sent_at"]
                        ts_updated = response["ts_updated_at"]
                        message_id = int(response["thread_message_id"])
                        thread_id = int(response["thread_id"])

                        mentioned_user_ids, mentioned_via_groups = new_mentions(
                            access_token=access_token,
                            message_body=thread_message_body,
                            post_data={
                                "team_id": team_id,
                                "chat_type": chat_type,
                                "chat_id": dest_cg_id,
                                "is_thread_binary": 1,
                                "thread_id": thread_id,
                                "message_id": message_id,
                            },
                        )

                        parent_message = http_request_with_token(
                            access_token=access_token,
                            method=methodType.GET,
                            url="pm/message/",
                            queries={
                                "team_id": team_id,
                                "user_id": connected_user_id,
                                "project_id": dest_cg_id,
                                "message_id": thread_id,
                            },
                        )

                    elif method_type == methodType.PUT.value:
                        # update a pm thread message
                        data = {
                            "project_id": dest_cg_id,
                            "thread_id": thread_id,
                            "message_id": message_id_for_put_method,
                            "message_body": thread_message_body,
                        }

                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.PUT,
                            url="pm/threadMessage/",
                            data=data,
                        )

                        ts_created = response["ts_sent_at"]
                        ts_updated = response["ts_updated_at"]
                        message_id = int(response["thread_message_id"])
                        is_edited = True

                        deleted_user_ids, mentioned_user_ids, mentioned_via_groups = (
                            update_mentions(
                                access_token=access_token,
                                message_body=thread_message_body,
                                queries={
                                    "team_id": team_id,
                                    "chat_type": chat_type,
                                    "chat_id": dest_cg_id,
                                    "is_thread_binary": 1,
                                    "thread_id": thread_id,
                                    "message_id": message_id,
                                },
                            )
                        )

                elif chat_type == 4:
                    if method_type == methodType.POST.value:
                        data = {
                            "mdm_id": dest_cg_id,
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
                            url="mdm/threadMessage/",
                            data=data,
                        )

                        ts_created = response["ts_sent_at"]
                        ts_updated = response["ts_updated_at"]
                        message_id = int(response["thread_message_id"])
                        thread_id = int(response["thread_id"])

                        mentioned_user_ids, mentioned_via_groups = new_mentions(
                            access_token=access_token,
                            message_body=thread_message_body,
                            post_data={
                                "team_id": team_id,
                                "chat_type": chat_type,
                                "chat_id": dest_cg_id,
                                "is_thread_binary": 1,
                                "thread_id": thread_id,
                                "message_id": message_id,
                            },
                        )

                        parent_message = http_request_with_token(
                            access_token=access_token,
                            method=methodType.GET,
                            url="mdm/message/",
                            queries={
                                "team_id": team_id,
                                "user_id": connected_user_id,
                                "mdm_id": dest_cg_id,
                                "message_id": thread_id,
                            },
                        )

                    elif method_type == methodType.PUT.value:
                        data = {
                            "mdm_id": dest_cg_id,
                            "thread_id": thread_id,
                            "message_id": message_id_for_put_method,
                            "message_body": thread_message_body,
                        }

                        response = http_request_with_token(
                            access_token=access_token,
                            method=methodType.PUT,
                            url="mdm/threadMessage/",
                            data=data,
                        )

                        ts_created = response["ts_sent_at"]
                        ts_updated = response["ts_updated_at"]
                        message_id = int(response["thread_message_id"])
                        is_edited = True

                        deleted_user_ids, mentioned_user_ids, mentioned_via_groups = (
                            update_mentions(
                                access_token=access_token,
                                message_body=thread_message_body,
                                queries={
                                    "team_id": team_id,
                                    "chat_type": chat_type,
                                    "chat_id": dest_cg_id,
                                    "is_thread_binary": 1,
                                    "thread_id": thread_id,
                                    "message_id": message_id,
                                },
                            )
                        )

                content_text = ""
                if message_id not in [None, -1]:
                    content_text = generate_first_line(thread_message_body[0])

                    # For DM: fetch sender + receiver in parallel. Non-DM only
                    # needs sender; cache hits make both paths near-instant.
                    if chat_type == 1:
                        chat_group_name = sender_user_name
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
                        chat_group_name = dest_cg_name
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
                        "chatId": dest_cg_id,
                        "systemUserId": system_user_id,
                        "threadId": int(thread_id),
                        "messageId": message_id,
                        "chatName": chat_group_name,
                        "chatType": chat_type,
                        "dmPartnerUser": dm_partner_user,
                        "isThread": True,
                        "content": thread_message_body,
                        "contentText": content_text,
                        "sender": sender,
                        "receiver": receiver,
                        "taskId": int(task_id) if task_id else None,
                        "displayId": display_id or None,
                        "taskStatus": None,
                        # PM bubbles share an IDB key with the parent for
                        # the same task, so this new auto-bubble would
                        # clobber the chip's count without this field.
                        # `parent_message` is only populated on POST, so
                        # fall back to 0 on PUT/edit (the count didn't
                        # change there anyway).
                        "taskCommentCount": (
                            parent_message.get("taskCommentCount", 0) if parent_message else 0
                        ),
                        "tsSent": ts_created,
                        "tsUpdated": ts_updated,
                        "isEdited": is_edited,
                        "isPrivate": is_private,
                        # Forwarded so the notification router can suppress
                        # the generic `thread_replies` toast for users who
                        # will already get the more-specific `mentions`
                        # toast via the parallel activity push.
                        "mentionedUserIds": mentioned_user_ids,
                    }
                else:
                    content = {"chatId": None}

                # Set to '1', but if the message includes mentions, the activityId and activityType
                # will be updated in the react/frontend side by using mentionedUserIds.
                ACTIVITY_TYPE = 1
                _task_id = int(task_id) if task_id else None
                dm_partner_user_id = dm_partner_user.get("userId", "")
                dm_partner_user_name = dm_partner_user.get("userName", "")
                dm_partner_user_email = dm_partner_user.get("userEmail", "")
                sender_id = sender["userId"]
                sender_name = sender["userName"]
                activity = {
                    "wsType": "activity",
                    "activityId": "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
                        activity_type=ACTIVITY_TYPE,
                        chat_type=chat_type,
                        chat_id=dest_cg_id,
                        thread_id=thread_id,
                        message_id=message_id,
                    ),
                    "activityType": ACTIVITY_TYPE,
                    "chatType": chat_type,
                    "chatId": int(dest_cg_id),
                    "chatName": chat_group_name,
                    "dmPartnerUserId": dm_partner_user_id,
                    "dmPartnerUserName": dm_partner_user_name,
                    "dmPartnerUserEmail": dm_partner_user_email,
                    "isThread": True,
                    "threadId": int(thread_id),
                    "messageId": int(message_id),
                    "messageUniqueKey": (
                        f"{dest_cg_id}-{thread_id}"
                        if chat_type != 3
                        else f"{dest_cg_id}-{_task_id}"
                    ),
                    "threadMessageUniqueKey": (
                        f"{dest_cg_id}-{thread_id}-{message_id}"
                        if chat_type != 3
                        else f"{dest_cg_id}-{_task_id}-{message_id}"
                    ),
                    "taskId": _task_id,
                    "displayId": display_id or None,
                    "projectId": int(dest_cg_id),
                    "projectName": dest_cg_name,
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
                    "latest_reaction_user": None,
                    "senderId": sender_id,
                    "senderName": sender_name,
                    "receiver": receiver,
                    "reactions": [],
                    "tsSent": ts_created,
                    "mentionedUserIds": mentioned_user_ids,
                    # Per-user "by group" filter source. Empty `{}` when
                    # the thread message had no group mentions.
                    "mentionedViaGroups": mentioned_via_groups,
                    "isRead": False,
                    # Surfaced so the notification router can recognize
                    # bot-narrated PM thread mentions ("New task created
                    # by @you", "@you moved this task to In Progress")
                    # and suppress the self-attribution toast.
                    "systemUserId": system_user_id,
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

                    if send_activity == True and activity:
                        send(activity, to=send_to, callback=acknowledge)

                    # Send an update parent message for num of replies.
                    if method_type == methodType.POST.value:
                        updated_message = {
                            "wsType": "chat",
                            "isReactionUpdated": False,
                            "chatType": chat_type,
                            "chatId": parent_message["chatId"],
                            "systemUserId": system_user_id,
                            "messageId": parent_message["messageId"],
                            "chatName": dest_cg_name,
                            "dmPartnerUser": parent_message.get(
                                "receiver",
                                {
                                    "userName": "",
                                    "userId": "",
                                    "avatarImgPath": "",
                                    "tsLastSeen": "",
                                    "tsJoined": "",
                                    "customStatus": "",
                                },
                            ),
                            "isThread": False,
                            "content": parent_message["content"],
                            "contentText": content_text,
                            "receiver": parent_message["receiver"],
                            "sender": parent_message["sender"],
                            "tsSent": parent_message["tsSent"],
                            "tsUpdated": parent_message["tsUpdated"],
                            "numReplies": parent_message["numReplies"],
                            # Carry the PM task-comment count so the
                            # under-bar chip survives this broadcast.
                            # See `updated_parent_message` above for the
                            # rationale.
                            "taskCommentCount": parent_message.get("taskCommentCount", 0),
                            "taskId": parent_message["taskId"],
                            # Forwarded if the PM message endpoint
                            # populates it; safe-absent for non-PM.
                            "displayId": parent_message.get("displayId"),
                            "taskStatus": parent_message["taskStatus"],
                            "project": parent_message["project"],
                            "reactions": parent_message["reactions"],
                            "isEdited": True,
                        }
                        send(updated_message, to=send_to, callback=acknowledge)
                else:
                    logger.info(
                        f"Failed to set `send_to` variable due to unexpected `chat_type`: {chat_type}"
                    )

                dm_partner_user_id = dm_partner_user.get("userId", None)
                if _task_id:
                    project = int(dest_cg_id)
                else:
                    project = None

                # Exclude PM thread message from system user (i.e., PM for a new task comment)

                if send_activity == True:
                    activity_to_db = {
                        "team": team_id,
                        "activity_id": "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
                            activity_type=ACTIVITY_TYPE,
                            chat_type=chat_type,
                            chat_id=dest_cg_id,
                            thread_id=thread_id,
                            message_id=message_id,
                        ),
                        "activity_type": ACTIVITY_TYPE,
                        "chat_type": chat_type,
                        "chat_id": int(dest_cg_id),
                        "chat_name": chat_group_name,
                        "dm_partner_user": dm_partner_user_id,
                        "is_thread": True,
                        "thread_id": int(thread_id),
                        "message_id": int(message_id),
                        "message_unique_key": (
                            f"{dest_cg_id}-{thread_id}"
                            if chat_type != 3
                            else f"{dest_cg_id}-{_task_id}"
                        ),
                        "thread_message_unique_key": (
                            f"{dest_cg_id}-{thread_id}-{message_id}"
                            if chat_type != 3
                            else f"{dest_cg_id}-{_task_id}-{message_id}"
                        ),
                        "task": _task_id,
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

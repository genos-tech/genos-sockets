import sys

sys.path.append("..")

from flask_socketio import send
from flask import request

from utils.common import get_utc_now_millisec_str, generate_first_line
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from utils.legacy_chat_ws_traffic import record_legacy_chat_event
from django_request_handlers.main_handler import (
    methodType,
    http_request_with_token,
    cached_get,
)


logger = CustomLogger.setup_logger()

ACTIVITY_TYPE = 2


def register_message_reaction_events(socketio):
    @socketio.on("message_reaction")
    def handle_reaction(data):
        connected_user_team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        # Phase 1 of the legacy-chat-WS retirement.
        record_legacy_chat_event(
            "message_reaction",
            user_name=connected_user_name,
            user_id=connected_user_id,
        )
        logger.info(f"message_reaction: user={connected_user_name}")
        access_token = request.headers.get("Authorization")

        method_type = data.get("method_type")
        current_emojis = list(data.get("current_emojis"))
        is_reaction_deleted = False
        send_activity = data.get("send_activity", True)
        # Optional client-provided snapshot of the reacted-to message; when
        # present, skip the per-chat-type Django refetch since the React store
        # already has this data. Snapshot shape: {sender, receiver, taskId,
        # content, contentText, dmPartnerUser, tsSent, tsUpdated,
        # lastReadMessageId, isEdited, isPrivate, systemUserId}.
        message_snapshot = data.get("messageSnapshot")

        # Insert a new reaction
        if method_type == methodType.POST.value:
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.POST,
                url="chat/reaction/",
                data={
                    "team_id": data.get("team_id"),
                    "sender_id": connected_user_id,
                    "chat_type": data.get("chat_type"),
                    "chat_id": data.get("chat_id"),
                    "thread_id": data.get("thread_id"),
                    "message_id": data.get("message_id"),
                    "is_thread_binary": data.get("is_thread_binary"),
                    "reaction_emoji": data.get("reaction_emoji"),
                },
            )

        # Delete the existing reaction
        elif method_type == methodType.DELETE.value:
            is_reaction_deleted = True
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.DELETE,
                url="chat/reaction/",
                queries={
                    "team_id": data.get("team_id"),
                    "sender_id": connected_user_id,
                    "chat_type": data.get("chat_type"),
                    "chat_id": data.get("chat_id"),
                    "thread_id": data.get("thread_id"),
                    "message_id": data.get("message_id"),
                    "is_thread_binary": data.get("is_thread_binary"),
                    "reaction_emoji": data.get("reaction_emoji"),
                },
            )

        # Get the updated message with "reaction" updated.
        updated_message = {}
        is_thread_binary = int(data.get("is_thread_binary"))
        if message_snapshot:
            # Fast path: client supplied the message; skip the 8-way Django refetch.
            # `reactions` is set after the append/no-append below so it reflects
            # the post-mutation state, mirroring what the refetch path returns.
            updated_message = {
                "messageId": int(data.get("message_id")),
                "chatId": int(data.get("chat_id")),
                "threadId": int(data.get("thread_id") or 0),
                "content": message_snapshot.get("content"),
                "contentText": message_snapshot.get("contentText", ""),
                "sender": message_snapshot.get("sender") or {},
                "receiver": message_snapshot.get("receiver") or {},
                "taskId": message_snapshot.get("taskId"),
                "taskStatus": message_snapshot.get("taskStatus"),
                "tsSent": message_snapshot.get("tsSent", ""),
                "tsUpdated": message_snapshot.get("tsUpdated", ""),
                "lastReadMessageId": message_snapshot.get("lastReadMessageId", -1),
                "isPrivate": message_snapshot.get("isPrivate"),
                "systemUserId": message_snapshot.get("systemUserId"),
                "isThread": is_thread_binary == 1,
            }
        elif is_thread_binary == 0:
            if int(data.get("chat_type")) == 1:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="dm/message/",
                    queries={
                        "team_id": data.get("team_id"),
                        "user_id": connected_user_id,
                        "dm_id": data.get("chat_id"),
                        "message_id": data.get("message_id"),
                    },
                )
            elif int(data.get("chat_type")) == 2:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="gm/message/",
                    queries={
                        "team_id": data.get("team_id"),
                        "user_id": connected_user_id,
                        "gm_id": data.get("chat_id"),
                        "message_id": data.get("message_id"),
                    },
                )
            elif int(data.get("chat_type")) == 3:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="pm/message/",
                    queries={
                        "team_id": data.get("team_id"),
                        "user_id": connected_user_id,
                        "project_id": data.get("chat_id"),
                        "message_id": data.get("message_id"),
                    },
                )
            elif int(data.get("chat_type")) == 4:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="mdm/message/",
                    queries={
                        "team_id": data.get("team_id"),
                        "user_id": connected_user_id,
                        "mdm_id": data.get("chat_id"),
                        "message_id": data.get("message_id"),
                    },
                )

            updated_message["isThread"] = False
        else:
            if int(data.get("chat_type")) == 1:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="dm/threadMessage/",
                    queries={
                        "team_id": data.get("team_id"),
                        "user_id": connected_user_id,
                        "dm_id": data.get("chat_id"),
                        "thread_id": data.get("thread_id"),
                        "message_id": data.get("message_id"),
                    },
                )
            elif int(data.get("chat_type")) == 2:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="gm/threadMessage/",
                    queries={
                        "team_id": data.get("team_id"),
                        "user_id": connected_user_id,
                        "gm_id": data.get("chat_id"),
                        "thread_id": data.get("thread_id"),
                        "message_id": data.get("message_id"),
                    },
                )
            elif int(data.get("chat_type")) == 3:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="pm/threadMessage/",
                    queries={
                        "team_id": data.get("team_id"),
                        "user_id": connected_user_id,
                        "project_id": data.get("chat_id"),
                        "thread_id": data.get("thread_id"),
                        "message_id": data.get("message_id"),
                    },
                )
            elif int(data.get("chat_type")) == 4:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="mdm/threadMessage/",
                    queries={
                        "team_id": data.get("team_id"),
                        "user_id": connected_user_id,
                        "mdm_id": data.get("chat_id"),
                        "thread_id": data.get("thread_id"),
                        "message_id": data.get("message_id"),
                    },
                )

            updated_message["isThread"] = True

        # If it's a DM, set the `dm_partner_user`.
        if int(data.get("chat_type")) == 1:
            if message_snapshot and message_snapshot.get("dmPartnerUser"):
                dm_partner_user = message_snapshot["dmPartnerUser"]
            else:
                dm_partner_user = cached_get(
                    access_token=access_token,
                    url="team/getTeamMemberInfo/",
                    queries={
                        "team_id": data.get("team_id"),
                        "user_id": data.get("dm_partner_user_id"),
                    },
                    ttl=60,
                )
            chat_name = dm_partner_user["userName"]
        else:
            dm_partner_user = {
                "userName": "",
                "userId": "",
                "avatarImgPath": "",
                "tsLastSeen": "",
                "tsJoined": "",
                "customStatus": "",
            }
            chat_name = data.get("chat_name")

        # Configure the rest of updated message metadata.
        updated_message["wsType"] = "chat"
        updated_message["isReactionUpdated"] = True
        updated_message["chatType"] = data.get("chat_type")
        updated_message["chatName"] = chat_name
        updated_message["dmPartnerUser"] = dm_partner_user
        updated_message["isEdited"] = True

        tsNow = get_utc_now_millisec_str()
        is_thread = int(data.get("is_thread_binary"))

        if is_reaction_deleted == False:
            current_emojis.append(
                {
                    "id": int(response["reaction_id"]),
                    "emoji": data.get("reaction_emoji"),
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

        # In the snapshot path the refetch was skipped, so the broadcast's
        # reactions list comes from `current_emojis` (now post-mutation).
        if message_snapshot:
            updated_message["reactions"] = current_emojis

        thread_id = data.get("thread_id") if is_thread == 1 else 0

        if int(data.get("chat_type")) == 3:
            message_unique_key = f"{data.get("chat_id")}-{updated_message.get("taskId", -1)}"
            if is_thread == 1:
                thread_message_unique_key = f"{data.get("chat_id")}-{updated_message.get("taskId", -1)}-{data.get("message_id")}"
            else:
                thread_message_unique_key = ""
        else:
            if is_thread == 1:
                message_unique_key = f"{data.get("chat_id")}-{thread_id}"
                thread_message_unique_key = (
                    f"{data.get("chat_id")}-{thread_id}-{data.get("message_id")}"
                )
            else:
                message_unique_key = f"{data.get("chat_id")}-{data.get("message_id")}"
                thread_message_unique_key = ""

        if is_thread == 1:
            activity_id = "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
                activity_type=ACTIVITY_TYPE,
                chat_type=data.get("chat_type"),
                chat_id=data.get("chat_id"),
                thread_id=thread_id,
                message_id=data.get("message_id"),
            )
        else:
            activity_id = "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
                activity_type=ACTIVITY_TYPE,
                chat_type=data.get("chat_type"),
                chat_id=data.get("chat_id"),
                thread_id=0,
                message_id=data.get("message_id"),
            )

        dm_partner_user_id = dm_partner_user.get("userId", "")
        dm_partner_user_name = dm_partner_user.get("userName", "")
        dm_partner_user_email = dm_partner_user.get("userEmail", "")
        sender_id = updated_message["sender"]["userId"]

        activity = {
            "wsType": "activity",
            "activityId": activity_id,
            "activityType": ACTIVITY_TYPE,
            "chatType": data.get("chat_type"),
            "chatId": int(data.get("chat_id")),
            "chatName": chat_name,
            "dmPartnerUserId": dm_partner_user_id,
            "dmPartnerUserName": dm_partner_user_name,
            "dmPartnerUserEmail": dm_partner_user_email,
            "isThread": is_thread == 1,
            "threadId": thread_id,
            "messageId": int(data.get("message_id")),
            "messageUniqueKey": message_unique_key,
            "threadMessageUniqueKey": thread_message_unique_key,
            "taskId": updated_message.get("taskId", -1),
            # Forwarded if the reacted-on message snapshot carries a
            # `displayId` field. Not stamped yet on EmojiReaction's
            # `messageSnapshot`, so today this is None and the activity
            # chip falls back to "#<taskId>" via `formatTaskDisplayId`
            # until the next REST history refetch hydrates the proper
            # value.
            "displayId": updated_message.get("displayId") or None,
            "firstLineContent": generate_first_line(data.get("message_body")[0]),
            "latestReaction": {
                "emoji": data.get("reaction_emoji"),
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
            "senderId": sender_id,
            "senderName": connected_user_name,
            "receiver": updated_message["receiver"],
            "reactions": current_emojis,
            "tsSent": tsNow,
            "isRead": False,
        }

        dm_partner_user_id = dm_partner_user.get("userId", None)
        task_id = updated_message.get("taskId", None)
        if task_id:
            project = data.get("chat_id") if int(data.get("chat_type")) in [3, 4] else None
        else:
            project = None

        # Save the reaction only when `sender != reaction_user`
        if str(updated_message["sender"]["userId"]) != str(connected_user_id):
            activity_to_db = {
                "team": connected_user_team_id,
                "activity_id": activity_id,
                "activity_type": ACTIVITY_TYPE,
                "chat_type": data.get("chat_type"),
                "chat_id": int(data.get("chat_id")),
                "chat_name": chat_name,
                "dm_partner_user": dm_partner_user_id,
                "is_thread": is_thread == 1,
                "thread_id": thread_id,
                "message_id": int(data.get("message_id")),
                "message_unique_key": message_unique_key,
                "thread_message_unique_key": thread_message_unique_key,
                "task": task_id,
                "project": project,
                "first_line_content": generate_first_line(data.get("message_body")[0]),
                "latest_reaction": {
                    "emoji": data.get("reaction_emoji"),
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
                "latest_reaction_user": connected_user_id,
                "sender": updated_message["sender"]["userId"],
                "receiver": updated_message["receiver"]["userId"],
                "reactions": current_emojis,
                "mentioned_user_ids": [],
            }

            if is_reaction_deleted:
                http_request_with_token(
                    access_token=access_token,
                    method=methodType.DELETE,
                    url="chat/activity/",
                    data=activity_to_db,
                )

            else:
                http_request_with_token(
                    access_token=access_token,
                    method=methodType.PUT,
                    url="chat/activity/",
                    data=activity_to_db,
                )

        send_to = None
        match int(data.get("chat_type")):
            case 1:
                send_to = f"dm-{data.get("chat_id")}"
            case 2:
                send_to = f"gm-{data.get("chat_id")}"
            case 3:
                send_to = f"prj-{data.get("chat_id")}"
            case 4:
                send_to = f"mdm-{data.get("chat_id")}"

        # The updated message must be sent no matter if a reaction is inserted or deleted.
        if send_to:
            send(updated_message, to=send_to, callback=acknowledge)

            # Send the activity only when no reaction is deleted and the flag `send_activity` is true.
            # (if the reaction deleted from the message/comment, the activity is no need to be sent.)
            if is_reaction_deleted == False and send_activity == True:
                send(activity, to=send_to, callback=acknowledge)
        else:
            logger.info(
                f"Failed to set `send_to` variable due to unexpected `chat_type`: {data.get("chat_type")}"
            )

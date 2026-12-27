import sys

sys.path.append("..")

from flask import request
from flask_socketio import emit, send

from django_request_handlers.main_handler import (
    describe_response,
    http_request_with_token,
    methodType,
)
from utils.callback_ack import acknowledge
from utils.common import generate_first_line, get_utc_now_millisec_str
from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()

ACTIVITY_TYPE = 2
CHAT_TYPE = 4


def register_task_comment_reaction_events(socketio):
    @socketio.on("task_comment_reaction")
    def handle_reaction(data):
        logger.info(f"task_comment_reaction: user={request.args.get('userId')}")

        connected_user_id = request.args.get("userId")
        access_token = request.headers.get("Authorization")

        method_type = data["method_type"]

        # Insert a new reaction
        if method_type == methodType.POST.value:
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.POST,
                url="task/comment/reaction/",
                data={
                    "team_id": data["team_id"],
                    "sender_id": connected_user_id,
                    "task_id": data["task_id"],
                    "comment_id": data["comment_id"],
                    "reaction_emoji": data["reaction_emoji"],
                },
            )

        # Delete the existing reaction
        elif method_type == methodType.DELETE.value:
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.DELETE,
                url="task/comment/reaction/",
                queries={
                    "team_id": data["team_id"],
                    "sender_id": connected_user_id,
                    "task_id": data["task_id"],
                    "comment_id": data["comment_id"],
                    "reaction_emoji": data["reaction_emoji"],
                },
            )

        else:
            logger.warning(f"task_comment_reaction: unsupported method_type `{method_type}`")
            return

        # Everything below is read from Django's answer, not from `data`.
        # The client named the project room, the project's name, the task's
        # display id, and the author and first line of the comment it
        # reacted to; a reaction could land in any project room the sender
        # was in, quoting any author saying anything. A refused write, or
        # an answer without a project (an API that predates MIP-715), is
        # not announced at all.
        if not isinstance(response, dict) or "error" in response:
            logger.warning(
                f"task_comment_reaction {method_type} refused: {describe_response(response)}"
            )
            return
        project_id = response.get("projectId")
        if not project_id:
            logger.warning(f"task_comment_reaction: no projectId in {describe_response(response)}")
            return
        send_to = f"prj-{project_id}"

        # A repeat POST (the person already had this emoji on the comment) is answered 200 with
        # the row already there and `created: false` (MIP-1595); the HTTP client above returns
        # the body of any 2xx alike, so this field is the only way to tell it from a new one.
        # Nothing changed, so nothing is announced: no live toast, no comment-list refresh.
        # Only an explicit false skips: an API that does not send `created` yet (or sends null)
        # is announced as a new reaction, the behaviour before this field existed.
        if method_type == methodType.POST.value and response.get("created") is False:
            logger.debug(f"task_comment_reaction: repeat by `{connected_user_id}`, not announced")
            return

        # Only a new reaction is news to the comment's author. An unreact
        # still refreshes everyone's comment list below, but announcing it
        # as an activity would file "X reacted to your comment" for a
        # reaction that was just taken back.
        if method_type == methodType.POST.value:
            if "_v3_activities" in response:
                # The row of the author's feed, to the author alone, as for a comment and for a
                # reaction in a chat (MIP-4151). It carries the id its push is named after, so
                # the open page shows one card and not two. Empty: nobody is to be told.
                for activity in response["_v3_activities"] or []:
                    recipient = activity.get("recipientUserId")
                    if recipient:
                        emit(
                            "activity.created",
                            activity,
                            to=f"user:{recipient}",
                            namespace="/v3",
                        )
            else:
                # An API from before MIP-4151.
                activity = _reaction_activity(response, data["reaction_emoji"], connected_user_id)
                send(activity, to=send_to, callback=acknowledge)

        # Send a message to the attendees in the project so they can
        # update their comments in the task.
        send(
            {
                "wsType": "task",
                "msg": "Task comment updated.",
                "NOTE": "This should be the same as the common message sync approach.",
            },
            to=send_to,
            callback=acknowledge,
        )

        # The reaction is persisted by the POST above, and its v3 activity
        # is created there too. This used to also `PUT chat/activity/`, a
        # legacy route that no longer exists, so that call only ever 404'd.


def _reaction_activity(response, emoji, connected_user_id) -> dict:
    """The older `activity` a new reaction is announced with, when the API does not send its own."""
    project_id = int(response["projectId"])
    task_id = int(response["task"])
    comment_id = int(response["comment_id"])
    project_name = response.get("projectName") or ""
    sender_name = response.get("senderName") or ""
    comment_body = response.get("commentBody") or []
    ts_now = get_utc_now_millisec_str()
    reactor = {
        "userName": sender_name,
        "userId": connected_user_id,
        "avatarImgPath": "",
        "tsLastSeen": "",
        "tsJoined": "",
        "customStatus": "",
    }
    return {
        "wsType": "activity",
        "activityId": "{activity_type}-{chat_type}-{chat_id}-{thread_id}-{message_id}".format(
            activity_type=ACTIVITY_TYPE,
            chat_type=CHAT_TYPE,
            chat_id=project_id,
            thread_id=0,
            message_id=int(str(task_id) + str(comment_id)),  # NOTE: concat to make it unique
        ),
        "activityType": ACTIVITY_TYPE,
        "chatType": CHAT_TYPE,
        "chatId": project_id,
        "chatName": project_name,
        "dmPartnerUserId": "",
        "dmPartnerUserName": "",
        "dmPartnerUserEmail": "",
        "isThread": False,
        "threadId": 0,
        "messageId": comment_id,
        "messageUniqueKey": f"{project_id}-{task_id}",
        "threadMessageUniqueKey": "",
        "taskId": task_id,
        "displayId": response.get("displayId") or None,
        "projectId": project_id,
        "projectName": project_name,
        "firstLineContent": generate_first_line(comment_body[0]) if comment_body else "",
        "latestReaction": {"emoji": emoji, "sender": reactor, "tsSent": ts_now},
        "latest_reaction_user": connected_user_id,
        # The comment's author, as Django has it. The client decides
        # whether to file this as "someone reacted to your comment" by
        # comparing it to itself, so a forged one put the notice in front
        # of whoever it named. A deleted comment has no author: None
        # matches no one.
        "senderId": response.get("commentSenderId"),
        "senderName": sender_name,
        "reactions": [
            {
                "id": int(response["reaction_id"]),
                "emoji": emoji,
                "sender": reactor,
                "tsSent": ts_now,
            }
        ],
        "tsSent": ts_now,
        "isRead": False,
    }

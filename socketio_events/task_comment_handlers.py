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
from utils.custom_logger import CustomLogger
from utils.mention_handler import new_task_comment_mentions, update_task_comment_mentions

logger = CustomLogger.setup_logger()


def _refused(response, method_type, task_id) -> bool:
    """Whether Django turned the write down, so there is nothing to announce.

    `http_request_with_token` swallows the HTTP error and hands back
    `{"error": ...}`. The POST and PUT branches used to index into that
    and raise; the DELETE branch already checked. All three check now.
    """
    if isinstance(response, dict) and "error" not in response:
        return False
    logger.warning(
        f"task_comment {method_type} refused: task={task_id} {describe_response(response)}"
    )
    return True


def register_task_comment_events(socketio):
    @socketio.on("task_comment")
    def handle_task_comment(data):
        logger.info(f"task_comment: user={request.args.get('userId')}")

        team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        method_type = data["method_type"]
        task_id = -1
        mentioned_user_ids = []

        if method_type == methodType.POST.value:
            # Insert a task comment
            task_id = data["task_id"]
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.POST,
                url="task/comment/",
                data={
                    "task_id": task_id,
                    "sender_id": connected_user_id,
                    "comment_body": data["comment_body"],
                },
            )
            if _refused(response, method_type, task_id):
                return

            mentioned_user_ids = new_task_comment_mentions(
                access_token=access_token,
                comment_body=data["comment_body"],
                post_data={
                    "team_id": team_id,
                    "task_id": task_id,
                    "is_thread_binary": 0,
                    "comment_id": response["comment_id"],
                },
            )

            response_data = {
                "wsType": "task",
                "isReactionUpdated": False,
                "projectId": response.get("projectId"),
                "taskId": task_id,
                "commentId": response["comment_id"],
                "commentBody": response["comment_body"],
                "tsSent": response["ts_sent_at"],
                "tsUpdated": response["ts_updated_at"],
                "senderId": response["sender"],
                "isEdited": False,
                "isPrivate": bool(response.get("isPrivate")),
            }

        elif method_type == methodType.PUT.value:
            # Insert a task comment
            task_id = data["task_id"]
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.PUT,
                url="task/comment/",
                data={
                    "task_id": task_id,
                    "comment_id": data["comment_id"],
                    "comment_body": data["comment_body"],
                },
            )
            if _refused(response, method_type, task_id):
                return

            deleted_user_ids, mentioned_user_ids = update_task_comment_mentions(
                access_token=access_token,
                comment_body=data["comment_body"],
                queries={
                    "team_id": team_id,
                    "task_id": task_id,
                    "is_thread_binary": 0,
                    "comment_id": data["comment_id"],
                },
            )

            response_data = {
                "wsType": "task",
                "projectId": response.get("projectId"),
                "taskId": task_id,
                "commentId": response["comment_id"],
                "commentBody": response["comment_body"],
                "tsSent": response["ts_sent_at"],
                "tsUpdated": response["ts_updated_at"],
                "senderId": response["sender"],
                "isEdited": True,
                "isPrivate": bool(response.get("isPrivate")),
            }

        elif method_type == methodType.DELETE.value:
            # Soft-delete a task comment. Django keeps the row (the
            # per-task `comment_id` sequence depends on it) and filters it
            # out of every live read.
            task_id = data["task_id"]
            comment_id = data["comment_id"]
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.DELETE,
                url="task/comment/",
                queries={"task_id": task_id, "comment_id": comment_id},
            )

            # A delete that Django refused (404, network drop) must not be
            # broadcast: peers would drop a comment that still exists, and
            # only a reload would bring it back.
            if _refused(response, method_type, task_id):
                return

            response_data = {
                "wsType": "task",
                "projectId": response.get("projectId"),
                "taskId": task_id,
                "commentId": comment_id,
                # Authoritative live count from Django. The FE bumps the PM
                # card's comment chip from this payload; on delete it must
                # SET (a `max()` can only ever grow).
                "taskCommentCount": response.get("taskCommentCount"),
                "isDeleted": True,
                "isEdited": False,
                "isPrivate": bool(response.get("isPrivate")),
            }

        else:
            logger.warning(f"task_comment: unsupported method_type `{method_type}`")
            return

        # The room is the one Django says the task is in, never the
        # `project_id` the client sent: that named any project the sender
        # belonged to, so a comment written on a task in one project could
        # be announced, marked unread and counted in another. A response
        # without one (an API that predates MIP-715) skips the room rather
        # than guessing, and the mention fan-out below still runs.
        project_id = response.get("projectId")
        if project_id:
            send_to = f"prj-{project_id}"
            logger.debug(f"`{connected_user_id}` sent to `{send_to}`")
            send(response_data, to=send_to, callback=acknowledge)
        else:
            logger.warning(f"task_comment: no projectId for task={task_id}; not broadcast")

        # v3 mention activities for this comment were created server-side
        # by the comment POST above (the Django view mirrors the comment
        # into the PM channel as a thread-reply Message and creates a
        # channel-scoped MENTION Activity per mentioned user, returned
        # under `_v3_activities`). Broadcast each as `activity.created` to
        # the recipient's `user:{id}` room on the /v3 namespace — the
        # room + event the v3 activity feed listens on. Replaces the
        # deleted legacy `PUT /api/v2/chat/activity/` persist and the
        # legacy `send(activity, to="prj-…")` broadcast (which the v3 FE
        # no longer consumes), the root cause of "task comment mentions
        # produce no activity/notification".
        for activity in response.get("_v3_activities") or []:
            recipient = activity.get("recipientUserId")
            if recipient:
                emit(
                    "activity.created",
                    activity,
                    to=f"user:{recipient}",
                    namespace="/v3",
                )

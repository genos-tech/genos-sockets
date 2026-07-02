import sys

sys.path.append("..")

from flask import request
from flask_socketio import emit, send

from django_request_handlers.main_handler import http_request_with_token, methodType
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from utils.mention_handler import new_task_comment_mentions, update_task_comment_mentions

logger = CustomLogger.setup_logger()


def register_task_comment_events(socketio):
    @socketio.on("task_comment")
    def handle_task_comment(data):
        logger.info(f"task_comment: user={request.args.get('userName')}")

        team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        method_type = data["method_type"]
        task_id = -1
        project_name = data["project_name"]
        is_private = data["is_private"]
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
                "projectId": data["project_id"],
                "taskId": task_id,
                "commentId": response["comment_id"],
                "commentBody": response["comment_body"],
                "tsSent": response["ts_sent_at"],
                "tsUpdated": response["ts_updated_at"],
                "senderId": response["sender"],
                "isEdited": False,
                "isPrivate": is_private,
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
                "projectId": data["project_id"],
                "taskId": task_id,
                "commentId": response["comment_id"],
                "commentBody": response["comment_body"],
                "tsSent": response["ts_sent_at"],
                "tsUpdated": response["ts_updated_at"],
                "senderId": response["sender"],
                "isEdited": True,
                "isPrivate": is_private,
            }

        send_to = f"prj-{data['project_id']}"
        logger.debug(f"`{connected_user_id}` sent to `{send_to}`")
        # Broadcast the comment itself to the project room (unchanged).
        send(response_data, to=send_to, callback=acknowledge)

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

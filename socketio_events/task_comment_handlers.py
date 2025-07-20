import sys

sys.path.append("..")

from flask_socketio import send
from flask import  request

from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from utils.djnago_backend_api import BASEURL, http_request_with_token

logger = CustomLogger.setup_logger()


def register_task_comment_events(socketio):
    @socketio.on("task_comment")
    def handle_task_comment(data):
        logger.info("================ Receive Task Comment ================")

        connected_user_id = request.args.get("userId")
        access_token = request.headers.get("Authorization")

        # API V2 request
        method = "POST"
        url = f"{BASEURL}/task/addComment/"
        post_body = {
            "task_id": data["task_id"],
            "sender_id": connected_user_id,
            "comment_body": data["comment_body"],
        }
        print("url:", url)
        response = http_request_with_token(method, url, post_body, access_token)
        print(response)

        response_data = {
            "wsType": "task",
            "projectId": data["project_id"],
            "taskId": response["task"],
            "commentId": response["comment_id"],
            "commentBody": response["comment_body"],
            "tsSent": response["ts_sent_at"],
            "senderId": response["sender"],
        }

        send_to = f"prj-{data["project_id"]}"
        logger.debug(f"`{connected_user_id}` sent to `{send_to}`")
        send(response_data, to=send_to, callback=acknowledge)

import sys

sys.path.append("..")

import traceback

from flask import request
from flask_socketio import emit, join_room

from django_request_handlers.main_handler import http_request_with_token, methodType
from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()


def register_connect_events(socketio):
    @socketio.on("connect")
    def handle_connect(auth=None):
        # `auth` carries the optional payload from `io.connect(..., {auth: {...}})`
        # on the FE. We don't use it today, but Flask-SocketIO 5.x passes it
        # positionally, so the handler must accept it or the connection
        # raises `TypeError: handle_connect() takes 0 positional arguments`
        # on every socket open.
        team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")
        logger.info(f"connect: user={connected_user_name} team={team_id}")

        if access_token in ["", None]:
            emit(
                "auth_error",
                {"message": "Authorization token is missing or invalid"},
            )
            return
        if connected_user_name in ["", "null", None]:
            emit(
                "auth_error",
                {"message": "WS connected username not found"},
            )
            return

        try:
            # Personal + team rooms — still used by the surviving non-chat
            # event surfaces (notifications, task events, request/approve
            # handlers). The DM/GM/MDM room joins that used to live here
            # were deleted alongside the legacy chat WS handlers in
            # Phase 4; v3 chat traffic uses the `/v3` namespace's
            # `channel.subscribe` event instead.
            join_room(connected_user_id)
            join_room(team_id)

            # Project rooms — task_comment_handlers / task_body_mention_handlers
            # broadcast to `prj-{project_id}` for cross-pane task realtime.
            response = http_request_with_token(
                access_token=access_token,
                method=methodType.GET,
                url="project/projects/",
                queries={"attendee_id": connected_user_id, "team_id": team_id},
            )
            for project in response:
                project_id = project.get("projectId")
                if project_id is None:
                    error_msg = "projectId not found in a http request of api/v2/project/projects/"
                    logger.error(error_msg)
                    emit("param_error", {"message": error_msg})
                    continue
                logger.debug(f"`{connected_user_name}` joins to project `prj-{project_id}`")
                join_room(f"prj-{project_id}")
        except Exception:
            logger.error(traceback.format_exc())

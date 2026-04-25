import sys

sys.path.append("..")

import traceback
from flask_socketio import join_room, emit
from flask import request

from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import methodType, http_request_with_token


logger = CustomLogger.setup_logger()


def register_connect_events(socketio):
    @socketio.on("connect")
    def handle_connect():
        logger.info("============== New WS Connection ==============")
        # logger.debug("request.args:", request.args)

        team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        if access_token in ["", None]:
            emit(
                "auth_error",
                {"message": "Authorization token is missing or invalid"},
            )
        elif connected_user_name in ["", "null", None]:
            emit(
                "auth_error",
                {"message": "WS connected username not found"},
            )
        else:
            try:
                # Join personal connection
                join_room(connected_user_id)

                # Join team room. This will be used for team-wise realtime sync
                join_room(team_id)

                # Extract all DM ids that the connected user joins
                response = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="dm/ids/",
                    queries={"user_id": connected_user_id},
                )
                for dm_id in response["dm_ids"]:
                    logger.debug(f"`{connected_user_name}` joins to `dm-{dm_id}`")
                    join_room(f"dm-{dm_id}")

                # Extract all GM ids that the connected user joins
                response = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="gm/ids/",
                    queries={"attendee_id": connected_user_id},
                )
                for gm_id in response["gm_ids"]:
                    logger.debug(f"`{connected_user_name}` joins to `gm-{gm_id}`")
                    join_room(f"gm-{gm_id}")

                # Extract all Projects that the connected user joins
                response = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="project/projects/",
                    queries={"attendee_id": connected_user_id, "team_id": team_id},
                )
                for project in response:
                    if "projectId" in project:
                        project_id = project["projectId"]
                        logger.debug(
                            f"`{connected_user_name}` joins to project `prj-{project_id}`"
                        )
                        join_room(f"prj-{project_id}")
                    else:
                        error_msg = (
                            "projectId not found in a http request of api/v2/project/projects/"
                        )
                        logger.error(error_msg)
                        emit("param_error", {"message": error_msg})

                # Extract all MDM ids that the connected user joins
                response = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="mdm/ids/",
                    queries={"attendee_id": connected_user_id},
                )
                for mdm_id in response["mdm_ids"]:
                    logger.debug(f"`{connected_user_name}` joins to `mdm-{mdm_id}`")
                    join_room(f"mdm-{mdm_id}")

            except Exception as e:
                logger.error(traceback.format_exc())

        logger.info("=================================================")

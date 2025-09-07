import sys

sys.path.append("..")

import traceback
from flask_socketio import send, emit
from flask import request

from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import methodType, http_request_with_token


logger = CustomLogger.setup_logger()


def register_heartbeat_events(socketio):
    @socketio.on("heartbeat")
    def handle_heartbeat(data):
        logger.info("============== WS Heartbeat ==============")
        logger.debug("request.args:", request.args)
        team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        access_token = request.headers.get("Authorization")

        if access_token in ["", None]:
            logger.error(f"Something wrong in access_token: {access_token}")
        else:
            is_online = bool(data["is_online"])
            user = data["user"]
            if is_online and user:
                user["isOnline"] = True

                my_teams = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="team/getMyTeams/",
                    queries={
                        "user_id": connected_user_id,
                    },
                )

                for team in my_teams:
                    send(
                        {"wsType": "userStatus", "user": user},
                        to=team["teamId"],
                        callback=acknowledge,
                    )

            logger.info("=================================================")

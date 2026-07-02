import sys

sys.path.append("..")

from flask import request
from flask_socketio import send

from django_request_handlers.main_handler import cached_get
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()


def register_heartbeat_events(socketio):
    @socketio.on("heartbeat")
    def handle_heartbeat(data):
        connected_user_id = request.args.get("userId")
        access_token = request.headers.get("Authorization")

        if access_token in ["", None]:
            logger.error(f"Something wrong in access_token: {access_token}")
        else:
            is_online = bool(data["is_online"])
            user = data["user"]
            if is_online and user:
                user["isOnline"] = True

                my_teams = cached_get(
                    access_token=access_token,
                    url="team/getMyTeams/",
                    queries={"user_id": connected_user_id},
                    ttl=30,
                )

                for team in my_teams:
                    send(
                        {"wsType": "userStatus", "user": user},
                        to=team["teamId"],
                        callback=acknowledge,
                    )

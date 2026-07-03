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

                # `cached_get` returns `{"error": ...}` on any request failure
                # (timeout, 5xx, network) — and this is a per-heartbeat hot path,
                # so a slow/overloaded API makes that common. Iterating that dict
                # yields its string keys, so the old `for team in my_teams:
                # team["teamId"]` raised `TypeError: string indices must be
                # integers`. Guard the shape and skip the broadcast on error.
                if not isinstance(my_teams, list):
                    logger.error(f"getMyTeams did not return a team list: {my_teams}")
                    return

                for team in my_teams:
                    if not isinstance(team, dict) or "teamId" not in team:
                        continue
                    send(
                        {"wsType": "userStatus", "user": user},
                        to=team["teamId"],
                        callback=acknowledge,
                    )

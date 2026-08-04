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

                for team_id in _audience(access_token, connected_user_id):
                    send(
                        {"wsType": "userStatus", "user": user},
                        to=team_id,
                        callback=acknowledge,
                    )


def _audience(access_token, connected_user_id) -> list:
    """The team rooms this person's status belongs in.

    Not "the teams they can switch into", which is what this used to ask
    (`team/getMyTeams/`) and is a smaller set: it stops at the team
    boundary, so anyone reached through a cross-team share was never in a
    room the other side listens to and rendered as permanently offline to
    the very people they are in a chat with. Django answers the wider
    question, including the teams on the other side of a live share
    (`user/presence/teams/`).

    `user_id` travels in the query because `cached_get` deliberately
    leaves the token out of its cache key — without it, one person's
    audience would be served to the next caller. Django checks it against
    the token and refuses anyone else's.

    Falls back to the old question if the new one fails: presence inside
    your own team is the part people notice, and a 5xx should not take it
    down. `cached_get` reports failure as `{"error": ...}`, and iterating
    that dict yields strings — hence the shape guards rather than a
    truthiness check.
    """
    audience = cached_get(
        access_token=access_token,
        url="user/presence/teams/",
        queries={"user_id": connected_user_id},
        ttl=30,
    )
    if isinstance(audience, dict) and isinstance(audience.get("teamIds"), list):
        return [str(team_id) for team_id in audience["teamIds"] if team_id]

    logger.error(f"presence/teams did not return a team list: {audience}")
    my_teams = cached_get(
        access_token=access_token,
        url="team/getMyTeams/",
        queries={"user_id": connected_user_id},
        ttl=30,
    )
    if not isinstance(my_teams, list):
        logger.error(f"getMyTeams did not return a team list: {my_teams}")
        return []
    return [
        str(team["teamId"])
        for team in my_teams
        if isinstance(team, dict) and team.get("teamId")
    ]

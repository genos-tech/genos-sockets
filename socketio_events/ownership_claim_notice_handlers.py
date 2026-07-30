"""Live delivery of a team-ownership claim to the team's owner.

WHY THIS EXISTS. Every other inbox request type (join team / project /
GM, note access) is FILED by this service, which pushes the new row to
the receiver in the same breath. Break-glass ownership claims are filed
over HTTP instead — their guards live in a locked Django transaction —
so nothing pushes them, and the owner's open tab shows nothing until a
full page reload.

For this item type that matters more than it would elsewhere: if the
owner never answers, the claimant may take the team. Their silence is
the authorisation, so "they were never shown it" is not an acceptable
way for the notice to fail.

WHY THE PAYLOAD IS NOT TAKEN FROM THE CLIENT. The relay is triggered by
the claimant's browser, so accepting a body and a recipient from it
would be a way to push arbitrary inbox content at any user. Instead this
asks Django who the claim is against and what it says, using the
caller's own token — the API returns `claim.notice` only to the person
who actually filed the claim.
"""

import sys

sys.path.append("..")

from flask import request
from flask_socketio import emit, send

from django_request_handlers.main_handler import http_request_with_token, methodType
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()


def register_ownership_claim_notice_events(socketio):
    @socketio.on("ownership_claim_notice")
    def handle_ownership_claim_notice(data):
        """Relay the caller's own pending ownership claim to the owner.

        Emitted by the claimant right after the HTTP filing succeeds.
        Carries only `teamId` — everything delivered is read back from
        Django.
        """
        connected_user_id = request.args.get("userId")
        team_id = (data or {}).get("teamId")

        access_token = request.headers.get("Authorization")
        if access_token in ["", None]:
            error_msg = "Authorization token is missing or invalid"
            emit("auth_error", {"message": error_msg})
            logger.error(error_msg)
            return

        if not team_id:
            logger.warning("ownership_claim_notice: no teamId; nothing to relay")
            return

        status = http_request_with_token(
            access_token=access_token,
            method=methodType.GET,
            url="team/ownership-claim/",
            queries={"team_id": team_id},
        )
        claim = (status or {}).get("claim")
        # `notice` is present only when the caller is the claimant, so
        # this doubles as the authorisation check — a non-claimant gets
        # nothing to relay even if they emit this event by hand.
        notice = (claim or {}).get("notice")
        if not notice or not notice.get("receiver"):
            logger.info(
                f"ownership_claim_notice: nothing to relay for user={connected_user_id} "
                f"team={team_id}"
            )
            return

        send_body = {
            "wsType": "inbox",
            "alreadyExist": False,
            "data": notice["data"],
            "receiver": notice["receiver"],
        }
        send(send_body, to=notice["receiver"], callback=acknowledge)
        logger.info(
            f"ownership_claim_notice: relayed claim item={notice['data'].get('itemId')} "
            f"to owner={notice['receiver']} team={team_id}"
        )

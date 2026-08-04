"""Live delivery of a cross-team request to the team being asked.

WHY THIS EXISTS. Two things in cross-team sharing need somebody else's
approval: a team asking another team to connect, and a team offering one of
its chats, projects or note folders to a team it is connected to. Both are
filed over HTTP in Django, where the ACL rules live — unlike inbox request
types 1-4, which this service files and pushes to the receiver in one step.

So nothing pushed them, and the addressee's open tab showed nothing until a
full page reload. For a feature whose first step is "wait for them to
approve", an invisible request is indistinguishable from a broken one.

WHY THE PAYLOAD IS NOT TAKEN FROM THE CLIENT. The relay is triggered by the
REQUESTER's browser, so accepting a body and a recipient from it would be a
way to push arbitrary inbox content at any user. This asks Django what the
card says and who it is for, using the caller's own token; the API returns a
notice only to a manager of the team that filed the request, and only while
it is still unanswered. Same shape as `ownership_claim_notice_handlers`.
"""

import sys

sys.path.append("..")

from flask import request
from flask_socketio import emit, send

from django_request_handlers.main_handler import http_request_with_token, methodType
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()


def register_cross_team_notice_events(socketio):
    @socketio.on("cross_team_request_notice")
    def handle_cross_team_request_notice(data):
        """Relay the caller's own pending connection request or share offer(s).

        Emitted right after the HTTP call that created it. Carries only ids
        — `connectionId`, `grantId`, or the `objectType`/`objectId` of a
        just-created object — and everything delivered is read back from
        Django.

        Plural because one action can ask several teams: an external chat
        created with three guest teams owes three different owners a card.
        """
        payload = data or {}
        queries = {}
        if payload.get("connectionId"):
            queries = {"connection_id": payload["connectionId"]}
        elif payload.get("grantId"):
            queries = {"grant_id": payload["grantId"]}
        elif payload.get("objectType") and payload.get("objectId"):
            queries = {
                "object_type": payload["objectType"],
                "object_id": payload["objectId"],
            }

        access_token = request.headers.get("Authorization")
        if access_token in ["", None]:
            error_msg = "Authorization token is missing or invalid"
            emit("auth_error", {"message": error_msg})
            logger.error(error_msg)
            return

        if not queries:
            logger.warning("cross_team_request_notice: nothing named in the payload")
            return

        result = http_request_with_token(
            access_token=access_token,
            method=methodType.GET,
            url="team/notice/",
            queries=queries,
        )
        # Empty whenever there is nothing to relay: already answered, or
        # the caller has no standing over the request they named.
        notices = (result or {}).get("notices") or []
        relayed = 0
        for notice in notices:
            receiver = notice.get("receiver")
            if not receiver:
                continue
            send(
                {
                    "wsType": "inbox",
                    "alreadyExist": False,
                    "data": notice["data"],
                    "receiver": receiver,
                },
                to=receiver,
                callback=acknowledge,
            )
            relayed += 1
        logger.info(f"cross_team_request_notice: relayed {relayed} for {queries}")

import sys

sys.path.append("..")

from flask import request
from flask_socketio import emit, send

from django_request_handlers.main_handler import (
    describe_response,
    http_request_with_token,
    methodType,
)
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from utils.inbox_refusal import is_quiet, is_refused
from utils.verified_identity import resolve_verified_user

logger = CustomLogger.setup_logger()


def register_join_gm_request_events(socketio):
    @socketio.on("join_gm_request")
    def handle_join_gm_request(data):
        logger.info(
            f"join_gm_request: user={request.args.get('userId')} gm={data.get('joiningGMId')}"
        )

        connected_user_team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")

        gm_id = data["joiningGMId"]
        gm_name = data["joiningGMName"]

        access_token = request.headers.get("Authorization")
        if access_token in ["", None]:
            error_msg = "Authorization token is missing or invalid"
            emit("auth_error", {"message": error_msg})
            logger.error(error_msg)
        elif (verified := resolve_verified_user(access_token)) is None:
            error_msg = "Authorization token is missing or invalid"
            emit("auth_error", {"message": error_msg})
            logger.error(error_msg)
        else:
            # Name and email come from the token's own user, never the URL.
            connected_user_name = verified.name
            connected_user_email = verified.email
            item_body = [
                {
                    "type": "paragraph",
                    "props": {
                        "textColor": "default",
                        "textAlignment": "left",
                        "backgroundColor": "default",
                    },
                    "content": [
                        {
                            "type": "mention",
                            "props": {
                                "teamId": connected_user_team_id,
                                "userId": connected_user_id,
                                "teamName": "N/A",
                                "userName": connected_user_name,
                                "userEmail": connected_user_email,
                                "avatarImgPath": "",
                                "tsLastSeen": "",
                                "tsJoined": "",
                                "customStatus": "",
                            },
                        },
                        {"text": " wants to join GM - ", "type": "text", "styles": {}},
                        {
                            "text": gm_name,
                            "type": "text",
                            "styles": {"bold": True, "textColor": "pink"},
                        },
                        {
                            "text": ".",
                            "type": "text",
                            "styles": {},
                        },
                    ],
                    "children": [],
                },
                {
                    "type": "paragraph",
                    "props": {
                        "textColor": "default",
                        "textAlignment": "left",
                        "backgroundColor": "default",
                    },
                    "content": [
                        {"text": "Waiting for your approval...", "type": "text", "styles": {}},
                    ],
                    "children": [],
                },
                {
                    "type": "paragraph",
                    "props": {
                        "textColor": "default",
                        "textAlignment": "left",
                        "backgroundColor": "default",
                    },
                    "content": [],
                    "children": [],
                },
            ]

            # For approver (gm owner)
            approver_response = http_request_with_token(
                access_token=access_token,
                method=methodType.POST,
                url="inbox/joinGMRequest/",
                data={
                    "team_id": connected_user_team_id,
                    "sender_id": connected_user_id,
                    "item_body": item_body,
                    "item_type": 3,
                    "item_optionals": {
                        "gm_id": gm_id,
                        "gm_name": gm_name,
                    },
                },
            )
            if is_refused(approver_response, "receiver"):
                logger.error(f"join_gm_request failed: {describe_response(approver_response)}")
                emit(
                    "request_error",
                    {"message": "Failed to send the request to join the group chat."},
                )
                # No acknowledgement: the web app files its "request sent" notice on one.
                return socketio.server.not_handled
            if not is_quiet(approver_response):
                send(approver_response, to=approver_response["receiver"], callback=acknowledge)
            logger.debug(f"sent inbox to approver {approver_response.get('receiver')}")

            item_body = [
                {
                    "type": "paragraph",
                    "props": {
                        "textColor": "default",
                        "textAlignment": "left",
                        "backgroundColor": "default",
                    },
                    "content": [
                        {
                            "text": "Has sent a request to join the GM: ",
                            "type": "text",
                            "styles": {},
                        },
                        {
                            "text": gm_name,
                            "type": "text",
                            "styles": {"bold": True, "textColor": "pink"},
                        },
                        {
                            "text": ".",
                            "type": "text",
                            "styles": {},
                        },
                    ],
                    "children": [],
                },
                {
                    "type": "paragraph",
                    "props": {
                        "textColor": "default",
                        "textAlignment": "left",
                        "backgroundColor": "default",
                    },
                    "content": [],
                    "children": [],
                },
            ]

            # To requester
            requester_response = http_request_with_token(
                access_token=access_token,
                method=methodType.POST,
                url="inbox/",
                data={
                    "team_id": connected_user_team_id,
                    "sender_id": connected_user_id,
                    "receiver_id": connected_user_id,
                    "item_body": item_body,
                    "item_type": 0,
                    # genos-frontend says this notice in the reader's language from this
                    # marker; the English body is for a client that does not read it.
                    "item_optionals": {"join_request_sent": {"kind": "gm", "name": gm_name}},
                },
            )
            # The request is filed by now, so a refused notice is only logged.
            if is_refused(requester_response, "data"):
                logger.error(
                    f"join_gm_request notice failed: {describe_response(requester_response)}"
                )
                return
            send(requester_response, to=connected_user_id, callback=acknowledge)
            logger.debug(f"sent inbox to requester {connected_user_id}")

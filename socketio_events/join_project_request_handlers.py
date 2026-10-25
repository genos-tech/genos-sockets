import sys

sys.path.append("..")

from flask import request
from flask_socketio import emit, send

from django_request_handlers.main_handler import http_request_with_token, methodType
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from utils.verified_identity import resolve_verified_user

logger = CustomLogger.setup_logger()


def register_join_project_request_events(socketio):
    @socketio.on("join_project_request")
    def handle_join_project_request(data):
        logger.info(
            f"join_project_request: user={request.args.get('userId')} project={data.get('joiningProjectName')}"
        )

        connected_user_team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")

        project_id = data["joiningProjectId"]
        project_name = data["joiningProjectName"]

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
                        {"text": " wants to join project - ", "type": "text", "styles": {}},
                        {
                            "text": project_name,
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

            # For approver (project owner)
            approver_response = http_request_with_token(
                access_token=access_token,
                method=methodType.POST,
                url="inbox/joinProjectRequest/",
                data={
                    "team_id": connected_user_team_id,
                    "sender_id": connected_user_id,
                    "item_body": item_body,
                    "item_type": 2,
                    "item_optionals": {
                        "project_id": project_id,
                        "project_name": project_name,
                    },
                },
            )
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
                            "text": "Has sent a request to join the project: ",
                            "type": "text",
                            "styles": {},
                        },
                        {
                            "text": project_name,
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
                },
            )
            send(requester_response, to=connected_user_id, callback=acknowledge)
            logger.debug(f"sent inbox to requester {connected_user_id}")

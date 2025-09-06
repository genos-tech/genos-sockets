import sys

sys.path.append("..")

from flask_socketio import emit
from flask import request
from pprint import pprint

from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import methodType, http_request_with_token


logger = CustomLogger.setup_logger()


def register_join_project_request_events(socketio):
    @socketio.on("join_project_request")
    def handle_join_project_request(data):
        logger.info("============== Got join project request ==============")
        logger.debug("request.args:")
        pprint(request.args)
        logger.debug("data:")
        pprint(data)

        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        connected_user_email = request.args.get("userEmail")

        joining_team_id = data["teamId"]
        joining_project_id = data["joiningProjectId"]
        joining_project_name = data["joiningProjectName"]

        access_token = request.headers.get("Authorization")
        if access_token == "":
            error_msg = "Authorization token is missing or invalid"
            emit("auth_error", {"message": error_msg})
            logger.error(error_msg)
        else:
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
                                "teamId": joining_team_id,
                                "userId": connected_user_id,
                                "teamName": "N/A",
                                "userName": connected_user_name,
                                "userEmail": connected_user_email,
                                "customStatus": "N/A",
                                "avatarImgPath": "",
                                "tsLastSeen": "",
                                "tsJoined": "",
                                "customStatus": "",
                            },
                        },
                        {"text": " wants to join ", "type": "text", "styles": {}},
                        {
                            "text": joining_project_name,
                            "type": "text",
                            "styles": {"code": True},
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

            http_request_with_token(
                access_token=access_token,
                method=methodType.POST,
                url="inbox/joinProjectRequest/",
                data={
                    "team_id": joining_team_id,
                    "sender_id": connected_user_id,
                    "item_body": item_body,
                    "item_type": 2,
                    "item_optionals": {"project_id": joining_project_id},
                },
            )
        # Send the request to the project owners in real-time

        logger.info("=================================================")

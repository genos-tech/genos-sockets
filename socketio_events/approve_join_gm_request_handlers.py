import sys

sys.path.append("..")

from flask_socketio import emit, send
from flask import request

from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import methodType, http_request_with_token

logger = CustomLogger.setup_logger()


def register_approve_join_gm_request_events(socketio):
    @socketio.on("approve_join_gm_request")
    def handle_approve_join_gm_request(data):
        logger.info(
            f"approve_join_gm_request: user={request.args.get('userId')} item={data.get('item_id')}"
        )

        connected_user_team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")

        item_id = data["item_id"]

        access_token = request.headers.get("Authorization")
        if access_token in ["", None]:
            error_msg = "Authorization token is missing or invalid"
            emit("auth_error", {"message": error_msg})
            logger.error(error_msg)
        else:
            prj_join_response = http_request_with_token(
                access_token=access_token,
                method=methodType.POST,
                url="gm/join/fromInbox/",
                data={"item_id": item_id},
            )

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
                            "text": "Request has been approved to join the GM: ",
                            "type": "text",
                            "styles": {},
                        },
                        {
                            "text": prj_join_response["gmName"],
                            "type": "text",
                            "styles": {"bold": True, "textColor": "pink"},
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

            approved_msg_response = http_request_with_token(
                access_token=access_token,
                method=methodType.POST,
                url="inbox/",
                data={
                    "team_id": connected_user_team_id,
                    "sender_id": connected_user_id,
                    "receiver_id": prj_join_response["attendee"],
                    "item_body": item_body,
                    "item_type": 0,
                },
            )

            # To requestor
            send_body = {
                "wsType": "inbox",
                "alreadyExist": False,
                "data": {
                    "itemId": item_id,
                    "itemBody": approved_msg_response["data"]["itemBody"],
                    "itemType": approved_msg_response["data"]["itemType"],
                    "isRead": approved_msg_response["data"]["isRead"],
                    "tsSent": approved_msg_response["data"]["tsSent"],
                },
                "receiver": prj_join_response["attendee"],
            }
            send(
                send_body,
                to=prj_join_response["attendee"],
                callback=acknowledge,
            )
            logger.debug(
                f"sent inbox to requestor {send_body['receiver']} item={send_body['data']['itemId']}"
            )

            # To approver
            request_handled_msg_response = http_request_with_token(
                access_token=access_token,
                method=methodType.PUT,
                url="inbox/",
                data={
                    "team_id": connected_user_team_id,
                    "item_id": item_id,
                    "is_read": True,
                    "request_status": "approved",
                },
            )

            send_body = {
                "wsType": "inbox",
                "alreadyExist": False,
                "data": {
                    "itemId": item_id,
                    "itemBody": request_handled_msg_response["item_body"],
                    "itemType": request_handled_msg_response["item_type"],
                    "isRead": request_handled_msg_response["is_read"],
                    "requestStatus": request_handled_msg_response.get(
                        "request_status", "approved"
                    ),
                    "tsSent": request_handled_msg_response["ts_created_at"],
                },
                "receiver": connected_user_id,
            }
            send(
                send_body,
                to=connected_user_id,
                callback=acknowledge,
            )
            logger.debug(
                f"sent inbox to approver {send_body['receiver']} item={send_body['data']['itemId']}"
            )

            # "Joined" message for the approved user.
            approved_joined_msg_body = [
                {
                    "type": "paragraph",
                    "props": {
                        "textColor": "default",
                        "textAlignment": "left",
                        "backgroundColor": "default",
                    },
                    "content": [
                        {
                            "text": "Has joined",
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

            sent_to = f"gm-{prj_join_response['gmId']}"
            send(approved_joined_msg_body, to=sent_to, callback=acknowledge)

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
from utils.inbox_refusal import answered_here, is_refused, tell_refused
from utils.inbox_sender import sender_fields

logger = CustomLogger.setup_logger()

REJECT_CONFIG = {
    "reject_join_team_request": {
        "log_label": "team",
        "item_text": "Request has been rejected to join the team.",
    },
    "reject_join_project_request": {
        "log_label": "project",
        "item_text": "Request has been rejected to join the project.",
    },
    "reject_join_gm_request": {
        "log_label": "GM",
        "item_text": "Request has been rejected to join the GM.",
    },
    "reject_note_access_request": {
        "log_label": "note access",
        "item_text": "Your request to access the note has been declined.",
    },
}


def _handle_reject(data, config):
    logger.info(
        f"reject_{config['log_label']}_request: user={request.args.get('userId')} item={data.get('item_id')}"
    )

    connected_user_team_id = request.args.get("teamId")
    connected_user_id = request.args.get("userId")
    item_id = data["item_id"]

    access_token = request.headers.get("Authorization")
    if access_token in ["", None]:
        error_msg = "Authorization token is missing or invalid"
        emit("auth_error", {"message": error_msg})
        logger.error(error_msg)
        return

    # Mark the request as read + rejected
    request_handled_msg_response = http_request_with_token(
        access_token=access_token,
        method=methodType.PUT,
        url="inbox/",
        data={
            "team_id": connected_user_team_id,
            "item_id": item_id,
            "is_read": True,
            "request_status": "rejected",
        },
    )
    if is_refused(request_handled_msg_response, "item_type", "ts_created_at"):
        logger.error(
            f"reject_{config['log_label']}_request failed for item={item_id}: "
            f"{describe_response(request_handled_msg_response)}"
        )
        tell_refused(item_id, f"Failed to reject the {config['log_label']} request.")
        return

    # Send "handled" update to the approver
    send_body = {
        "wsType": "inbox",
        "alreadyExist": False,
        "data": {
            "itemId": item_id,
            "itemBody": request_handled_msg_response["item_body"],
            "itemType": request_handled_msg_response["item_type"],
            "isRead": request_handled_msg_response["is_read"],
            "requestStatus": request_handled_msg_response.get("request_status", "rejected"),
            "tsSent": request_handled_msg_response["ts_created_at"],
            **sender_fields(request_handled_msg_response, person_key="senderProfile"),
        },
        "receiver": connected_user_id,
    }
    send(send_body, to=connected_user_id, callback=acknowledge)
    logger.debug(
        f"sent inbox to approver {send_body['receiver']} item={send_body['data']['itemId']}"
    )

    # Build rejection notification for the requestor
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
                    "text": config["item_text"],
                    "type": "text",
                    "styles": {"textColor": "red"},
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

    sender_id = request_handled_msg_response.get("sender")
    if sender_id and answered_here(request_handled_msg_response):
        rejected_msg_response = http_request_with_token(
            access_token=access_token,
            method=methodType.POST,
            url="inbox/",
            data={
                "team_id": connected_user_team_id,
                "sender_id": connected_user_id,
                "receiver_id": sender_id,
                "item_body": item_body,
                "item_type": 0,
            },
        )
        if is_refused(rejected_msg_response, "data"):
            logger.error(
                f"reject_{config['log_label']}_request notice failed for item={item_id}: "
                f"{describe_response(rejected_msg_response)}"
            )
            tell_refused(item_id, "Rejected, but the notice could not be sent.")
            return

        send_body = {
            "wsType": "inbox",
            "alreadyExist": False,
            "data": {
                "itemId": rejected_msg_response["data"]["itemId"],
                "itemBody": rejected_msg_response["data"]["itemBody"],
                "itemType": rejected_msg_response["data"]["itemType"],
                "isRead": rejected_msg_response["data"]["isRead"],
                "tsSent": rejected_msg_response["data"]["tsSent"],
                **sender_fields(rejected_msg_response["data"]),
            },
            "receiver": sender_id,
        }
        send(send_body, to=sender_id, callback=acknowledge)
        logger.debug(
            f"sent inbox to requestor {send_body['receiver']} item={send_body['data']['itemId']}"
        )


def register_reject_request_events(socketio):
    @socketio.on("reject_join_team_request")
    def handle_reject_join_team_request(data):
        _handle_reject(data, REJECT_CONFIG["reject_join_team_request"])

    @socketio.on("reject_join_project_request")
    def handle_reject_join_project_request(data):
        _handle_reject(data, REJECT_CONFIG["reject_join_project_request"])

    @socketio.on("reject_join_gm_request")
    def handle_reject_join_gm_request(data):
        _handle_reject(data, REJECT_CONFIG["reject_join_gm_request"])

    @socketio.on("reject_note_access_request")
    def handle_reject_note_access_request(data):
        _handle_reject(data, REJECT_CONFIG["reject_note_access_request"])

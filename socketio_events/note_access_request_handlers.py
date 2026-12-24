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
from utils.inbox_refusal import answered_here, is_quiet, is_refused, tell_refused
from utils.inbox_sender import sender_fields

logger = CustomLogger.setup_logger()


def register_note_access_request_events(socketio):
    @socketio.on("note_access_request")
    def handle_note_access_request(data):
        """Role-less user requests access to a note (shared-URL case).

        Payload: {note_type, note_id}. Unlike the project/GM join
        requests, the item_body is built by DJANGO (`inbox/
        noteAccessRequest/`) — a role-less requester can't read the
        note, so the client has no title to embed; the server resolves
        title + owner and returns the finished inbox payload for the
        live `send()` to the owner.
        """
        logger.info(
            f"note_access_request: user={request.args.get('userId')} "
            f"note_type={data.get('note_type')} note_id={data.get('note_id')}"
        )

        connected_user_team_id = request.args.get("teamId")

        access_token = request.headers.get("Authorization")
        if access_token in ["", None]:
            error_msg = "Authorization token is missing or invalid"
            emit("auth_error", {"message": error_msg})
            logger.error(error_msg)
            return

        response = http_request_with_token(
            access_token=access_token,
            method=methodType.POST,
            url="inbox/noteAccessRequest/",
            data={
                "team_id": connected_user_team_id,
                "note_type": data.get("note_type"),
                "note_id": data.get("note_id"),
            },
        )

        if not isinstance(response, dict) or "error" in response or not response.get("receiver"):
            logger.error(f"note_access_request failed: {describe_response(response)}")
            emit("request_error", {"message": "Failed to send the note access request."})
            return

        # Live-update the note owner's inbox. A duplicate (pending
        # request already filed) creates no new row, so there's nothing
        # to deliver.
        quiet = is_quiet(response)
        if not response.get("alreadyExist") and not quiet:
            send(response, to=response["receiver"], callback=acknowledge)
            logger.debug(f"sent inbox to note owner {response.get('receiver')}")


def register_approve_note_access_request_events(socketio):
    @socketio.on("approve_note_access_request")
    def handle_approve_note_access_request(data):
        """Note owner approves an access request from their inbox.

        Mirrors `approve_join_gm_request`: Django grants the VIEWER role
        (`note/role/fromInbox/`), then the requester gets an inbox
        notice + the approver's request card flips to approved.
        """
        logger.info(
            f"approve_note_access_request: user={request.args.get('userId')} "
            f"item={data.get('item_id')}"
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

        grant_response = http_request_with_token(
            access_token=access_token,
            method=methodType.POST,
            url="note/role/fromInbox/",
            data={"item_id": item_id},
        )
        if is_refused(grant_response, "attendee"):
            logger.error(
                f"approve_note_access_request failed for item={item_id}: "
                f"{describe_response(grant_response)}"
            )
            tell_refused(item_id, "Failed to approve the note access request.")
            return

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
                        "text": "Your request was approved — you can now view the note: ",
                        "type": "text",
                        "styles": {},
                    },
                    {
                        "text": grant_response.get("noteTitle") or "Untitled note",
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

        notice_failed = False
        if answered_here(grant_response):
            approved_msg_response = http_request_with_token(
                access_token=access_token,
                method=methodType.POST,
                url="inbox/",
                data={
                    "team_id": connected_user_team_id,
                    "sender_id": connected_user_id,
                    "receiver_id": grant_response["attendee"],
                    "item_body": item_body,
                    "item_type": 0,
                },
            )
            if is_refused(approved_msg_response, "data"):
                logger.error(
                    f"approve_note_access_request notice failed for item={item_id}: "
                    f"{describe_response(approved_msg_response)}"
                )
                notice_failed = True
            else:
                # To requestor
                send_body = {
                    "wsType": "inbox",
                    "alreadyExist": False,
                    "data": {
                        "itemId": approved_msg_response["data"]["itemId"],
                        "itemBody": approved_msg_response["data"]["itemBody"],
                        "itemType": approved_msg_response["data"]["itemType"],
                        "isRead": approved_msg_response["data"]["isRead"],
                        "tsSent": approved_msg_response["data"]["tsSent"],
                        **sender_fields(approved_msg_response["data"]),
                    },
                    "receiver": grant_response["attendee"],
                }
                send(send_body, to=grant_response["attendee"], callback=acknowledge)
                logger.debug(
                    f"sent inbox to requestor {send_body['receiver']} item={send_body['data']['itemId']}"
                )

        # To approver — flip the request card to "approved".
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
        if is_refused(request_handled_msg_response, "item_type", "ts_created_at"):
            logger.error(
                f"approve_note_access_request card update failed for item={item_id}: "
                f"{describe_response(request_handled_msg_response)}"
            )
            tell_refused(item_id, "Failed to update the request card.")
            return

        send_body = {
            "wsType": "inbox",
            "alreadyExist": False,
            "data": {
                "itemId": item_id,
                "itemBody": request_handled_msg_response["item_body"],
                "itemType": request_handled_msg_response["item_type"],
                "isRead": request_handled_msg_response["is_read"],
                "requestStatus": request_handled_msg_response.get("request_status", "approved"),
                "tsSent": request_handled_msg_response["ts_created_at"],
                **sender_fields(request_handled_msg_response, person_key="senderProfile"),
            },
            "receiver": connected_user_id,
        }
        send(send_body, to=connected_user_id, callback=acknowledge)
        logger.debug(f"sent inbox to approver {connected_user_id} item={item_id}")
        if notice_failed:
            tell_refused(item_id, "Approved, but the notice could not be sent.")

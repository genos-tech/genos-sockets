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


def register_approve_join_project_request_events(socketio):
    @socketio.on("approve_join_project_request")
    def handle_approve_join_project_request(data):
        logger.info(
            f"approve_join_project_request: user={request.args.get('userId')} item={data.get('item_id')}"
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
                url="project/join/fromInbox/",
                data={"team_id": connected_user_team_id, "item_id": item_id},
            )
            if is_refused(prj_join_response, "attendee", "project", "projectName"):
                logger.error(
                    f"approve_join_project_request failed for item={item_id}: "
                    f"{describe_response(prj_join_response)}"
                )
                tell_refused(item_id, "Failed to approve the project join request.")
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
                            "text": "Request has been approved to join the project: ",
                            "type": "text",
                            "styles": {},
                        },
                        {
                            "text": prj_join_response["projectName"],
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

            # Carry the routing ids so the requester's card can link to the
            # project it names. Same keys the join REQUEST stores, so the FE
            # resolves both through one path. The approve response reads them
            # off that original request item, so they're always present here.
            #
            # Only meaningful on an APPROVAL: the requester is now a member, so
            # the project is in their own chat list and the link resolves. The
            # reject / "waiting for approval" receipts deliberately carry none
            # — the target is inaccessible to them by construction, and a link
            # that 404s is worse than plain text.
            item_optionals = {
                "project_id": prj_join_response["project"],
                "project_name": prj_join_response["projectName"],
            }

            notice_failed = False
            if answered_here(prj_join_response):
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
                        "item_optionals": item_optionals,
                    },
                )
                if is_refused(approved_msg_response, "data"):
                    logger.error(
                        f"approve_join_project_request notice failed for item={item_id}: "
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
                            # The client stores this payload verbatim, so anything
                            # omitted here is missing from the live card until a full
                            # refetch. Falls back to what we sent, so the notice still
                            # links on an API that predates the echo.
                            "itemOptionals": approved_msg_response["data"].get(
                                "itemOptionals", item_optionals
                            ),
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
            if is_refused(request_handled_msg_response, "item_type", "ts_created_at"):
                logger.error(
                    f"approve_join_project_request card update failed for item={item_id}: "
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
            send(
                send_body,
                to=connected_user_id,
                callback=acknowledge,
            )
            logger.debug(
                f"sent inbox to approver {send_body['receiver']} item={send_body['data']['itemId']}"
            )
            if notice_failed:
                tell_refused(item_id, "Approved, but the notice could not be sent.")

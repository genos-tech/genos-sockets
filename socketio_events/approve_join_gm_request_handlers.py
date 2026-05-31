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

            # The `gm/join/fromInbox/` Django route was removed in the v3
            # cutover, and GM-join is currently broken at the source (the
            # join request carries gm_id=0 because v3 GM channels have no
            # `legacy_chat_id`). `http_request_with_token` returns an
            # {"error": ...} dict on the resulting 404 rather than raising,
            # so without this guard the `prj_join_response["gmName"]`
            # dereference below raises KeyError and aborts the handler.
            # Fail gracefully until the GM-join flow is restored on v3.
            if (
                not isinstance(prj_join_response, dict)
                or "error" in prj_join_response
                or not prj_join_response.get("gmName")
                or not prj_join_response.get("attendee")
            ):
                logger.error(
                    f"approve_join_gm_request failed for item={item_id}: {prj_join_response}"
                )
                emit("request_error", {"message": "Failed to approve GM join request."})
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

            # NOTE: the legacy "Has joined" broadcast to the `gm-{gmId}`
            # socket room was removed in the v3 cutover — those rooms no
            # longer exist (v3 chat traffic uses the `/v3` namespace's
            # channel rooms), and `prj_join_response['gmId']` would also
            # KeyError here. Persisting a v3 "has joined" system message +
            # `message.created` emit is part of the GM-join restore follow-up.

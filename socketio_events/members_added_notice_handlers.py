import sys

sys.path.append("..")

from flask import request
from flask_socketio import emit, send

from django_request_handlers.main_handler import http_request_with_token, methodType
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()

# Human labels for the notice text, keyed by the FE's `target_kind`.
# Anything else is rejected outright rather than rendering "added you to
# the : Foo" — a typo'd kind should be a loud no-op, not a broken card.
_TARGET_LABELS = {
    "project": "project",
    "gm": "group",
}


def _build_item_body(
    *,
    team_id,
    actor_id,
    actor_name,
    actor_email,
    target_kind,
    target_name,
):
    """BlockNote blocks for the "X added you to <thing> Y" inbox card.

    Same shape as the join-request handlers: a `mention` inline node so
    the FE renders the actor's chip (and so the in-app toast can recover
    the "who" — `extractInboxText` reads mention nodes), then plain text,
    then the target name in bold pink.
    """
    return [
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
                        "teamId": team_id,
                        "userId": actor_id,
                        "teamName": "N/A",
                        "userName": actor_name,
                        "userEmail": actor_email,
                        "avatarImgPath": "",
                        "tsLastSeen": "",
                        "tsJoined": "",
                        "customStatus": "",
                    },
                },
                {
                    "text": f" added you to the {_TARGET_LABELS[target_kind]}: ",
                    "type": "text",
                    "styles": {},
                },
                {
                    "text": target_name,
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


def register_members_added_notice_events(socketio):
    @socketio.on("members_added_notice")
    def handle_members_added_notice(data):
        """Tell people they've just been added to a project / GM.

        NOTICE only — this handler does not add anyone. The client has
        already performed the add through the primitive that owns it
        (`POST project/join/` for a project, whose signal mirrors the PM
        channel membership; the v3 `channel.member.add` event for a GM),
        and then emits this so the added users get an inbox card.

        Splitting it that way keeps each add on its existing, permissioned
        path instead of giving this handler a second way to mutate
        membership.

        Payload: {target_kind: "project"|"gm", target_name, receiver_ids}.
        `item_type: 0` = plain activity card (no approve/reject) — the FE's
        `ITEM_TYPE_CONFIG` has no entry for 0, so it renders informational
        by construction. `POST inbox/` also schedules the webpush.
        """
        target_kind = data.get("target_kind")
        target_name = data.get("target_name") or ""
        receiver_ids = data.get("receiver_ids") or []

        logger.info(
            f"members_added_notice: user={request.args.get('userName')} "
            f"kind={target_kind} target={target_name} receivers={len(receiver_ids)}"
        )

        if target_kind not in _TARGET_LABELS:
            logger.error(f"members_added_notice: unknown target_kind={target_kind}")
            return
        if not receiver_ids:
            return

        connected_user_team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")
        connected_user_email = request.args.get("userEmail")

        access_token = request.headers.get("Authorization")
        if access_token in ["", None]:
            error_msg = "Authorization token is missing or invalid"
            emit("auth_error", {"message": error_msg})
            logger.error(error_msg)
            return

        item_body = _build_item_body(
            team_id=connected_user_team_id,
            actor_id=connected_user_id,
            actor_name=connected_user_name,
            actor_email=connected_user_email,
            target_kind=target_kind,
            target_name=target_name,
        )

        for receiver_id in receiver_ids:
            # Never notify the actor about their own action, and never
            # trust a blank id into the Django FK lookup.
            if not receiver_id or receiver_id == connected_user_id:
                continue
            try:
                notice_response = http_request_with_token(
                    access_token=access_token,
                    method=methodType.POST,
                    url="inbox/",
                    data={
                        "team_id": connected_user_team_id,
                        "sender_id": connected_user_id,
                        "receiver_id": receiver_id,
                        "item_body": item_body,
                        "item_type": 0,
                    },
                )
            except Exception:  # noqa: BLE001
                # One bad receiver must not cost the rest their notice —
                # the membership write already succeeded client-side.
                logger.exception(
                    f"members_added_notice: inbox POST failed for receiver={receiver_id}"
                )
                continue

            # `http_request_with_token` SWALLOWS HTTP errors and returns
            # `{"error": "..."}` rather than raising — so the try/except above
            # catches almost nothing, and a failed POST reaches here as a dict
            # with no "data". Without this guard that KeyError'd and killed the
            # whole loop, costing every LATER receiver their notice too.
            if not isinstance(notice_response, dict) or "data" not in notice_response:
                logger.error(
                    f"members_added_notice: inbox POST rejected for "
                    f"receiver={receiver_id}: {notice_response}"
                )
                continue

            # `inbox/` dedupes on (team, sender, receiver, item_body, type)
            # and SKIPS `serializer.save()` on a hit — so `itemId` comes back
            # None. There's no new row to deliver anyway (this exact card is
            # already in their inbox), so don't send a null-id payload.
            if notice_response.get("alreadyExist"):
                logger.debug(
                    f"members_added_notice: notice already exists for receiver={receiver_id}"
                )
                continue

            send_body = {
                "wsType": "inbox",
                "alreadyExist": False,
                "data": {
                    "itemId": notice_response["data"]["itemId"],
                    "itemBody": notice_response["data"]["itemBody"],
                    "itemType": notice_response["data"]["itemType"],
                    "isRead": notice_response["data"]["isRead"],
                    "tsSent": notice_response["data"]["tsSent"],
                },
                "receiver": receiver_id,
            }
            send(send_body, to=receiver_id, callback=acknowledge)
            logger.debug(
                f"sent inbox to added member {receiver_id} item={send_body['data']['itemId']}"
            )

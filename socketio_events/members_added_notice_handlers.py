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
from utils.inbox_refusal import is_quiet
from utils.inbox_sender import sender_fields
from utils.verified_identity import resolve_verified_user

logger = CustomLogger.setup_logger()

# Human labels for the notice text, keyed by the FE's `target_kind`.
# Anything else is rejected outright rather than rendering "added you to
# the : Foo" — a typo'd kind should be a loud no-op, not a broken card.
_TARGET_LABELS = {
    "project": "project",
    "gm": "group",
}


def _build_item_optionals(*, target_kind, target_id, target_name):
    """Routing payload so the card can link to the thing it names.

    Deliberately reuses the exact keys the join-REQUEST handlers store
    (`project_id`/`project_name`, `gm_id`/`gm_name`) so the FE resolves
    requests and activities through one path rather than learning a second
    vocabulary for the same two objects.

    Note the id types differ and are not interchangeable: a project's is the
    LEGACY integer (the FE matches `chat.project.projectId`), a GM's is the v3
    Channel UUID (matches `chat.chatId`).

    Returns None when there's no id — the receiver still gets the notice, just
    without a link. Older clients don't send one.
    """
    if not target_id:
        return None
    if target_kind == "project":
        return {"project_id": target_id, "project_name": target_name}
    if target_kind == "gm":
        return {"gm_id": target_id, "gm_name": target_name}
    return None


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

        Payload: {target_kind: "project"|"gm", target_id, target_name,
        receiver_ids}. `item_type: 0` = plain activity card (no
        approve/reject) — the FE's `ITEM_TYPE_CONFIG` has no entry for 0, so
        it renders informational by construction. `POST inbox/` also schedules
        the webpush.

        `target_id` lets the card link to the thing it names. Optional: a
        client that predates it still gets a working (unlinked) notice, so
        this handler must never require it.
        """
        target_kind = data.get("target_kind")
        target_id = data.get("target_id")
        target_name = data.get("target_name") or ""
        receiver_ids = data.get("receiver_ids") or []

        logger.info(
            f"members_added_notice: user={request.args.get('userId')} "
            f"kind={target_kind} target={target_id} receivers={len(receiver_ids)}"
        )

        if target_kind not in _TARGET_LABELS:
            logger.error(f"members_added_notice: unknown target_kind={target_kind}")
            return
        if not receiver_ids:
            return

        connected_user_team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")

        access_token = request.headers.get("Authorization")
        if access_token in ["", None]:
            error_msg = "Authorization token is missing or invalid"
            emit("auth_error", {"message": error_msg})
            logger.error(error_msg)
            return
        # Name and email come from the token's own user, never the URL: this card
        # is shown to the receivers as coming from them.
        verified = resolve_verified_user(access_token)
        if verified is None:
            error_msg = "Authorization token is missing or invalid"
            emit("auth_error", {"message": error_msg})
            logger.error(error_msg)
            return
        connected_user_name = verified.name
        connected_user_email = verified.email

        item_body = _build_item_body(
            team_id=connected_user_team_id,
            actor_id=connected_user_id,
            actor_name=connected_user_name,
            actor_email=connected_user_email,
            target_kind=target_kind,
            target_name=target_name,
        )
        item_optionals = _build_item_optionals(
            target_kind=target_kind,
            target_id=target_id,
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
                        "item_optionals": item_optionals,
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
                    f"receiver={receiver_id}: {describe_response(notice_response)}"
                )
                continue

            # `inbox/` dedupes on (team, sender, receiver, item_body, type)
            # and SKIPS `serializer.save()` on a hit — so `itemId` comes back
            # None. There's no new row to deliver anyway (this exact card is
            # already in their inbox), so don't send a null-id payload.
            if is_quiet(notice_response):
                continue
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
                    **sender_fields(notice_response["data"]),
                    # The client stores this payload verbatim, so anything
                    # omitted here is missing from the live card until a full
                    # refetch. Falls back to what we sent, so the notice still
                    # links on an API that predates the echo.
                    "itemOptionals": notice_response["data"].get("itemOptionals", item_optionals),
                },
                "receiver": receiver_id,
            }
            send(send_body, to=receiver_id, callback=acknowledge)
            logger.debug(
                f"sent inbox to added member {receiver_id} item={send_body['data']['itemId']}"
            )

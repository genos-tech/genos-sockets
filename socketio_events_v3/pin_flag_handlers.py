"""
Pin + Flag events: pin.add / pin.remove / flag.add / flag.remove /
flag.complete / flag.uncomplete.

Both pin and flag are PER-USER bookmarks (not shared with other channel
members) — pinning a channel only changes its sort position in YOUR
chat list, and flagging a message only marks it for YOUR follow-up
queue. So the broadcast scope is the `user:<userId>` room, NOT the
channel room — every other tab the same user has open should hear
about the change immediately so the sidebar / message indicator stays
in sync, but other channel members get nothing.

Each handler proxies to the existing v3 REST endpoint
(`POST|DELETE /api/v3/channels/{id}/pin/` and
`POST|DELETE /api/v3/messages/{id}/flag/`) and broadcasts the result.
Keeping the REST endpoints as the storage authority means the auth +
membership checks live in exactly one place (the view) and the socket
layer is a pure broadcast wrapper. That matches the pattern in
`reaction_handlers.py`.
"""

from flask import request
from flask_socketio import emit

from socketio_events_v3._helpers import (
    ensure_correlation_id,
    err_ack,
    logger,
    ok_ack,
    room_for_user,
    with_ack,
)
from socketio_events_v3._http import delete, django_call, patch, post


def register_pin_flag_events(socketio, namespace):
    @socketio.on("pin.add", namespace=namespace)
    @with_ack("pin.add")
    def handle_pin_add(payload):
        corr = ensure_correlation_id(payload)
        channel_id = payload.get("channel_id")
        if not channel_id:
            return err_ack("VALIDATION_FAILED", "channel_id is required.", correlation_id=corr)

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack("UNAUTHENTICATED", "Missing access token.", correlation_id=corr)

        # Django returns the new (or existing — endpoint is idempotent)
        # Pin row. Use it as the broadcast payload so every tab has the
        # server-authoritative id + tsCreated, not a placeholder.
        pin = django_call(
            access_token=access_token,
            method=post,
            url=f"api/v3/channels/{channel_id}/pin/",
        )

        user_id = request.args.get("userId")
        emit(
            "pin.added",
            {
                "pin": pin,
                "correlation_id": corr,
            },
            to=room_for_user(user_id),
            namespace=namespace,
        )

        logger.info(f"v3 pin.add ok user={user_id} channel={channel_id} corr={corr}")
        return ok_ack(data=pin, correlation_id=corr)

    @socketio.on("pin.remove", namespace=namespace)
    @with_ack("pin.remove")
    def handle_pin_remove(payload):
        corr = ensure_correlation_id(payload)
        channel_id = payload.get("channel_id")
        if not channel_id:
            return err_ack("VALIDATION_FAILED", "channel_id is required.", correlation_id=corr)

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack("UNAUTHENTICATED", "Missing access token.", correlation_id=corr)

        django_call(
            access_token=access_token,
            method=delete,
            url=f"api/v3/channels/{channel_id}/pin/",
        )

        user_id = request.args.get("userId")
        # The store key on the FE is channelId, so that's all we need
        # for the broadcast. The Pin row's UUID is opaque — the FE
        # doesn't reference it for removal.
        emit(
            "pin.removed",
            {
                "channelId": channel_id,
                "correlation_id": corr,
            },
            to=room_for_user(user_id),
            namespace=namespace,
        )

        logger.info(f"v3 pin.remove ok user={user_id} channel={channel_id} corr={corr}")
        return ok_ack(correlation_id=corr)

    @socketio.on("flag.add", namespace=namespace)
    @with_ack("flag.add")
    def handle_flag_add(payload):
        corr = ensure_correlation_id(payload)
        message_id = payload.get("message_id")
        if not message_id:
            return err_ack("VALIDATION_FAILED", "message_id is required.", correlation_id=corr)

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack("UNAUTHENTICATED", "Missing access token.", correlation_id=corr)

        flag = django_call(
            access_token=access_token,
            method=post,
            url=f"api/v3/messages/{message_id}/flag/",
        )

        user_id = request.args.get("userId")
        emit(
            "flag.added",
            {
                "flag": flag,
                "correlation_id": corr,
            },
            to=room_for_user(user_id),
            namespace=namespace,
        )

        logger.info(f"v3 flag.add ok user={user_id} msg={message_id} corr={corr}")
        return ok_ack(data=flag, correlation_id=corr)

    @socketio.on("flag.remove", namespace=namespace)
    @with_ack("flag.remove")
    def handle_flag_remove(payload):
        corr = ensure_correlation_id(payload)
        message_id = payload.get("message_id")
        if not message_id:
            return err_ack("VALIDATION_FAILED", "message_id is required.", correlation_id=corr)

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack("UNAUTHENTICATED", "Missing access token.", correlation_id=corr)

        django_call(
            access_token=access_token,
            method=delete,
            url=f"api/v3/messages/{message_id}/flag/",
        )

        user_id = request.args.get("userId")
        emit(
            "flag.removed",
            {
                "messageId": message_id,
                "correlation_id": corr,
            },
            to=room_for_user(user_id),
            namespace=namespace,
        )

        logger.info(f"v3 flag.remove ok user={user_id} msg={message_id} corr={corr}")
        return ok_ack(correlation_id=corr)

    # `flag.complete` / `flag.uncomplete` toggle a flag's "done" state
    # (retained, not deleted — distinct from `flag.remove`). Both proxy to
    # `PATCH /api/v3/messages/{id}/flag/` with the completed flag and
    # broadcast the server-authoritative row (incl. `completedAt`) to the
    # user's room, so every tab moves the row between the active and past
    # flag lists and clears/re-lights the bubble indicator.
    def _handle_flag_toggle(payload, *, completed, event_out, log_label):
        corr = ensure_correlation_id(payload)
        message_id = payload.get("message_id")
        if not message_id:
            return err_ack("VALIDATION_FAILED", "message_id is required.", correlation_id=corr)

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack("UNAUTHENTICATED", "Missing access token.", correlation_id=corr)

        flag = django_call(
            access_token=access_token,
            method=patch,
            url=f"api/v3/messages/{message_id}/flag/",
            data={"completed": completed},
        )

        user_id = request.args.get("userId")
        emit(
            event_out,
            {
                "flag": flag,
                "correlation_id": corr,
            },
            to=room_for_user(user_id),
            namespace=namespace,
        )

        logger.info(f"v3 {log_label} ok user={user_id} msg={message_id} corr={corr}")
        return ok_ack(data=flag, correlation_id=corr)

    @socketio.on("flag.complete", namespace=namespace)
    @with_ack("flag.complete")
    def handle_flag_complete(payload):
        return _handle_flag_toggle(
            payload, completed=True, event_out="flag.completed", log_label="flag.complete"
        )

    @socketio.on("flag.uncomplete", namespace=namespace)
    @with_ack("flag.uncomplete")
    def handle_flag_uncomplete(payload):
        return _handle_flag_toggle(
            payload, completed=False, event_out="flag.uncompleted", log_label="flag.uncomplete"
        )

"""
Messages pinned in a chat for everyone: message_pin.add / message_pin.remove (MIP-2487).

Not `pin.add` / `pin.remove` (`pin_flag_handlers.py`), which pin a whole chat in one person's
sidebar and are heard only by that person.

Each proxies to `POST|DELETE /api/v3/messages/{id}/message_pin/`, where membership, the limit and
the other checks live, and tells the CHAT room, using the channel the API answered with (never one
the client named). The event carries ids only: every client reads the pinned list from the API,
which applies that member's history window, so no pinned text is broadcast.
"""

from flask import request

from socketio_events_v3._helpers import (
    emit_in_room,
    ensure_correlation_id,
    err_ack,
    ok_ack,
    room_for_channel,
    with_ack,
)
from socketio_events_v3._http import delete, django_call, post


def register_message_pin_events(socketio, namespace):
    def change(payload, verb, broadcast):
        corr = ensure_correlation_id(payload)
        message_id = payload.get("message_id")
        if not message_id:
            return err_ack("VALIDATION_FAILED", "message_id is required.", correlation_id=corr)

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack("UNAUTHENTICATED", "Missing access token.", correlation_id=corr)

        result = django_call(
            access_token=access_token,
            method=verb,
            url=f"api/v3/messages/{message_id}/message_pin/",
        )
        channel_id = result["channelId"]
        channel_kind = result["channelKind"]
        data = {
            "messageId": result["messageId"],
            "channelId": channel_id,
            "channelKind": channel_kind,
        }
        emit_in_room(
            socketio,
            namespace,
            broadcast,
            {**data, "correlation_id": corr},
            room_for_channel(channel_kind, channel_id),
            result.get("_only_to"),
        )
        return ok_ack(data=data, correlation_id=corr)

    @socketio.on("message_pin.add", namespace=namespace)
    @with_ack("message_pin.add")
    def handle_message_pin_add(payload):
        return change(payload, post, "message_pin.added")

    @socketio.on("message_pin.remove", namespace=namespace)
    @with_ack("message_pin.remove")
    def handle_message_pin_remove(payload):
        return change(payload, delete, "message_pin.removed")

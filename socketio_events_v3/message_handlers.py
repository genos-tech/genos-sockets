"""
message.send + message.created broadcast.

The flow:

  1. Client emits `message.send` with {channel_id, body, body_text?,
     parent_id?, metadata?, correlation_id}.
  2. Handler proxies to `POST /api/v3/channels/{id}/messages/`. Django
     allocates the seq+id under a row-level lock, returns the serialized
     Message (matching the `MessageSerializer` wire shape).
  3. Handler broadcasts `message.created` to `channel:{kind}:{id}` with
     the same payload. The sender's own session also receives the
     broadcast (they're in the room), which the FE uses to confirm the
     optimistic send.
  4. Handler returns `ok_ack(data=<message>)` to the original client.

Errors: validation failures return `err_ack("VALIDATION_FAILED")`;
Django errors propagate as `BackendError → err_ack("BACKEND_ERROR")`
via the `with_ack` decorator. The broadcast is skipped on any error
so half-written state never reaches subscribers.

`message.updated` (edit) and `message.deleted` ship in a follow-up
commit alongside their REST counterparts (PATCH/DELETE message detail).
"""

from flask import request
from flask_socketio import emit

from socketio_events_v3._helpers import (
    ensure_correlation_id,
    err_ack,
    logger,
    ok_ack,
    room_for_channel,
    with_ack,
)
from socketio_events_v3._http import django_call, post


def register_message_events(socketio, namespace):
    @socketio.on("message.send", namespace=namespace)
    @with_ack("message.send")
    def handle_message_send(payload):
        corr = ensure_correlation_id(payload)
        channel_id = payload.get("channel_id")
        body = payload.get("body")
        body_text = payload.get("body_text") or ""
        parent_id = payload.get("parent_id") or None
        metadata = payload.get("metadata") or {}

        if not channel_id:
            return err_ack(
                "VALIDATION_FAILED",
                "channel_id is required.",
                correlation_id=corr,
            )
        if body is None or not isinstance(body, list):
            return err_ack(
                "VALIDATION_FAILED",
                "body must be a non-empty list of blocks.",
                correlation_id=corr,
            )

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        # Proxy to Django. Any error (4xx/5xx/network) raises BackendError
        # which `with_ack` converts to err_ack — the broadcast below is
        # only reached on success.
        message = django_call(
            access_token=access_token,
            method=post,
            url=f"api/v3/channels/{channel_id}/messages/",
            data={
                "body": body,
                "body_text": body_text,
                "parent_id": parent_id,
                "metadata": metadata,
            },
        )

        # Broadcast `message.created` to every member of the channel.
        # The sender's own session is in the room too — the FE de-dupes
        # the broadcast against its pending-send map via correlation_id
        # so the optimistic message gets replaced (not duplicated) by
        # the server-confirmed copy.
        kind = message.get("channelKind")
        broadcast_payload = {
            **message,
            "correlation_id": corr,
        }
        emit(
            "message.created",
            broadcast_payload,
            to=room_for_channel(kind, channel_id),
            namespace=namespace,
        )

        logger.info(
            f"v3 message.send ok user={request.args.get('userId')} "
            f"channel={channel_id} msg={message.get('id')} corr={corr}"
        )
        return ok_ack(data=message, correlation_id=corr)

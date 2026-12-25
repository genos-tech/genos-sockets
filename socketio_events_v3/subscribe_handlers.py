"""
Channel subscribe / unsubscribe handlers.

The connect handler auto-joins every channel the user is a member of, so
these events are needed only when a user joins a channel mid-session
(e.g. accepts a GM invite, gets added to an MDM, gets project access).
Without them the client would miss live events for the new channel until
their next page reload.

Membership is verified via `GET /api/v3/channels/{id}/` — if Django
returns 200, the user is a member and we join the room. Otherwise we
don't join: `FORBIDDEN` when Django refused, `BACKEND_ERROR` for any
other failure, so the client can try again.
"""

from flask import request
from flask_socketio import join_room, leave_room

from socketio_events_v3._helpers import (
    BackendError,
    ensure_correlation_id,
    err_ack,
    logger,
    ok_ack,
    room_for_channel,
    with_ack,
)
from socketio_events_v3._http import django_call, get
from utils.room_retry import fetch_current


def register_subscribe_events(socketio, namespace):
    @socketio.on("channel.subscribe", namespace=namespace)
    @with_ack("channel.subscribe")
    def handle_subscribe(payload):
        corr = ensure_correlation_id(payload)
        channel_id = payload.get("channel_id")
        if not channel_id:
            return err_ack(
                "VALIDATION_FAILED",
                "channel_id is required.",
                correlation_id=corr,
            )

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        # Verify membership via Django. A 404 Django wrote (the 404-not-403
        # pattern we use to avoid existence leaks) becomes FORBIDDEN here
        # because the client did supply a channel_id — telling them
        # "channel doesn't exist for you" is the same as "you can't see it".
        try:
            response = fetch_current(
                lambda: django_call(
                    access_token=access_token,
                    method=get,
                    url=f"api/v3/channels/{channel_id}/",
                )
            )
        except BackendError as e:
            # `api_refusal` is True only for a 403 / 404 genos-api wrote itself.
            if e.api_refusal:
                logger.info(
                    f"v3 channel.subscribe forbidden user={request.args.get('userId')} "
                    f"channel={channel_id} reason={e}"
                )
                return err_ack(
                    "FORBIDDEN",
                    "Not a member of this channel.",
                    correlation_id=corr,
                    api_refusal=True,
                )
            logger.warning(f"v3 channel.subscribe BACKEND_ERROR channel={channel_id} reason={e}")
            # A failing HTTP status leads the message (WEBSOCKET_EVENTS.md).
            status, _, _ = str(e).partition(": ")
            prefix = f"{status}: " if status.isdigit() else ""
            return err_ack(
                "BACKEND_ERROR",
                f"{prefix}Couldn't check membership; try again.",
                correlation_id=corr,
                api_refusal=e.api_refusal,
            )

        if response is None:
            logger.info(f"v3 channel.subscribe not settled channel={channel_id}")
            return err_ack(
                "BACKEND_ERROR",
                "Membership is changing; try again.",
                correlation_id=corr,
            )

        channel = response.get("channel") if isinstance(response, dict) else None
        if not channel:
            return err_ack(
                "BACKEND_ERROR",
                "Unexpected Django response shape.",
                correlation_id=corr,
            )

        # The room is the one that was asked for, or none.
        if str(channel["id"]).lower() != str(channel_id).lower():
            logger.warning(f"v3 channel.subscribe answer for another channel={str(channel_id)[:80]!r}")
            return err_ack(
                "BACKEND_ERROR",
                "Unexpected Django response shape.",
                correlation_id=corr,
            )

        join_room(room_for_channel(channel["kind"], channel["id"]))
        logger.info(
            f"v3 channel.subscribe ok user={request.args.get('userId')} "
            f"channel={channel_id} kind={channel['kind']}"
        )
        return ok_ack(
            data={"channel_id": channel_id, "kind": channel["kind"]},
            correlation_id=corr,
        )

    @socketio.on("channel.unsubscribe", namespace=namespace)
    @with_ack("channel.unsubscribe")
    def handle_unsubscribe(payload):
        corr = ensure_correlation_id(payload)
        channel_id = payload.get("channel_id")
        kind = payload.get("kind")
        if not channel_id or kind is None:
            return err_ack(
                "VALIDATION_FAILED",
                "channel_id and kind are required.",
                correlation_id=corr,
            )

        # No Django roundtrip needed — leave_room is purely local socket
        # bookkeeping. Even a malicious client unsubscribing from a
        # channel they shouldn't only affects themselves.
        leave_room(room_for_channel(kind, channel_id))
        logger.info(
            f"v3 channel.unsubscribe user={request.args.get('userId')} "
            f"channel={channel_id} kind={kind}"
        )
        return ok_ack(correlation_id=corr)

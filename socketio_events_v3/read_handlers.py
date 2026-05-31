"""
Read-cursor event: read.advance.

Proxies to `PUT /api/v3/channels/{id}/read_cursor/` and broadcasts
`read.advanced` to the user's OWN room (`user:{user_id}`) — NOT the
channel room. Read state is per-user; other channel members don't
need (or want) to know when you read up to seq N.

The broadcast reaches every active session of the same user so a
read advance in one tab decrements the unread badge in another tab
without a round-trip to the chat-list endpoint.

Cross-tab broadcast semantics:
  - Tab A reads up to msg N → emits `read.advance`.
  - Tab B (same user, different sid) is in `user:{user_id}` and
    receives `read.advanced` → updates its `useChannelList` unread
    badge live.
  - Other users in the same channel see nothing because they're
    not in this user's room.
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
from socketio_events_v3._http import django_call, put


def register_read_events(socketio, namespace):
    @socketio.on("read.advance", namespace=namespace)
    @with_ack("read.advance")
    def handle_read_advance(payload):
        corr = ensure_correlation_id(payload)
        channel_id = payload.get("channel_id")
        last_read_message_id = payload.get("last_read_message_id")
        thread_root_id = payload.get("thread_root_id") or None

        if not channel_id or not last_read_message_id:
            return err_ack(
                "VALIDATION_FAILED",
                "channel_id and last_read_message_id are required.",
                correlation_id=corr,
            )

        access_token = request.headers.get("Authorization")
        user_id = request.args.get("userId")
        if not access_token or not user_id:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token or userId.",
                correlation_id=corr,
            )

        cursor = django_call(
            access_token=access_token,
            method=put,
            url=f"api/v3/channels/{channel_id}/read_cursor/",
            data={
                "last_read_message_id": last_read_message_id,
                "thread_root_id": thread_root_id,
            },
        )

        emit(
            "read.advanced",
            {**cursor, "correlation_id": corr},
            to=room_for_user(user_id),
            namespace=namespace,
        )

        logger.info(
            f"v3 read.advance ok user={user_id} channel={channel_id} "
            f"last={last_read_message_id} corr={corr}"
        )
        return ok_ack(data=cursor, correlation_id=corr)

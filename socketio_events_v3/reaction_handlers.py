"""
Reaction events: reaction.add / reaction.remove.

Both proxy to the v3 REST surface
(`POST|DELETE /api/v3/messages/{id}/reactions/`) and broadcast their
result to the channel room so every subscriber updates their bubble
chip in real time.

The client needs to pass `channel_id` + `channel_kind` along with the
`message_id` because:
  * On add: Django returns the new reaction row (no parent channel
    info), so we have nowhere to derive the room from.
  * On remove: Django returns 204 No Content for symmetry with add and
    to avoid an N+1 lookup just to get the channel id.

The FE already knows the channel context for any message it's reacting
to (the message is rendered inside that channel's pane), so passing
the room coordinates is cheap.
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
from socketio_events_v3._http import django_call, delete, post


def register_reaction_events(socketio, namespace):
    @socketio.on("reaction.add", namespace=namespace)
    @with_ack("reaction.add")
    def handle_reaction_add(payload):
        corr = ensure_correlation_id(payload)
        message_id = payload.get("message_id")
        channel_id = payload.get("channel_id")
        channel_kind = payload.get("channel_kind")
        emoji = payload.get("emoji")

        if not message_id or not channel_id or channel_kind is None or not emoji:
            return err_ack(
                "VALIDATION_FAILED",
                "message_id, channel_id, channel_kind, and emoji are required.",
                correlation_id=corr,
            )

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        reaction = django_call(
            access_token=access_token,
            method=post,
            url=f"api/v3/messages/{message_id}/reactions/",
            data={"emoji": emoji},
        )

        # Same Django→Flask side-channel as the message.send handler:
        # the REST POST returns an internal `_v3_activities` list with
        # the activity row to broadcast (if the actor != the message's
        # sender). Strip it before the channel-wide reaction broadcast.
        activities = reaction.pop("_v3_activities", []) or []
        logger.info(
            f"v3 reaction.add response: activities_count={len(activities)} "
            f"reaction_keys={list(reaction.keys())}"
        )

        emit(
            "reaction.added",
            {
                "messageId": message_id,
                "channelId": channel_id,
                "channelKind": channel_kind,
                "reaction": reaction,
                "correlation_id": corr,
            },
            to=room_for_channel(channel_kind, channel_id),
            namespace=namespace,
        )

        for activity in activities:
            recipient_id = activity.get("recipientUserId")
            if not recipient_id:
                continue
            logger.info(
                f"v3 reaction.add → broadcasting activity.created to user:{recipient_id} "
                f"activity_id={activity.get('id')} corr={corr}"
            )
            emit(
                "activity.created",
                {**activity, "correlation_id": corr},
                to=f"user:{recipient_id}",
                namespace=namespace,
            )

        logger.info(
            f"v3 reaction.add ok user={request.args.get('userId')} "
            f"msg={message_id} emoji={emoji} corr={corr}"
        )
        return ok_ack(data=reaction, correlation_id=corr)

    @socketio.on("reaction.remove", namespace=namespace)
    @with_ack("reaction.remove")
    def handle_reaction_remove(payload):
        corr = ensure_correlation_id(payload)
        message_id = payload.get("message_id")
        channel_id = payload.get("channel_id")
        channel_kind = payload.get("channel_kind")
        emoji = payload.get("emoji")

        if not message_id or not channel_id or channel_kind is None or not emoji:
            return err_ack(
                "VALIDATION_FAILED",
                "message_id, channel_id, channel_kind, and emoji are required.",
                correlation_id=corr,
            )

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        # The REST DELETE expects `emoji` in the body — DRF reads it
        # via `request.data` regardless of method.
        django_call(
            access_token=access_token,
            method=delete,
            url=f"api/v3/messages/{message_id}/reactions/",
            data={"emoji": emoji},
        )

        emit(
            "reaction.removed",
            {
                "messageId": message_id,
                "channelId": channel_id,
                "channelKind": channel_kind,
                "userId": request.args.get("userId"),
                "emoji": emoji,
                "correlation_id": corr,
            },
            to=room_for_channel(channel_kind, channel_id),
            namespace=namespace,
        )

        logger.info(
            f"v3 reaction.remove ok user={request.args.get('userId')} "
            f"msg={message_id} emoji={emoji} corr={corr}"
        )
        return ok_ack(correlation_id=corr)

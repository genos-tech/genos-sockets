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
    emit_in_room,
    ensure_correlation_id,
    err_ack,
    logger,
    ok_ack,
    room_for_channel,
    with_ack,
)
from socketio_events_v3._http import delete, django_call, post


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
        # Trust the SERVER-derived channel for the broadcast room, not the
        # client-asserted `channel_id`/`channel_kind` (a client could
        # otherwise misroute a reaction into another channel's room). Pop
        # them off so the forwarded `reaction` payload stays clean. Fall
        # back to the client values only if the server omitted them.
        bcast_channel_id = reaction.pop("channelId", None) or channel_id
        bcast_channel_kind = reaction.pop("channelKind", None)
        if bcast_channel_kind is None:
            bcast_channel_kind = channel_kind
        reaction.pop("_reply_counts", None)
        only_to = reaction.pop("_only_to", None)
        logger.info(
            f"v3 reaction.add response: activities_count={len(activities)} "
            f"reaction_keys={list(reaction.keys())}"
        )

        emit_in_room(
            socketio,
            namespace,
            "reaction.added",
            {
                "messageId": message_id,
                "channelId": bcast_channel_id,
                "channelKind": bcast_channel_kind,
                "reaction": reaction,
                "correlation_id": corr,
            },
            room_for_channel(bcast_channel_kind, bcast_channel_id),
            only_to,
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
        # via `request.data` regardless of method. It now returns the
        # message's real channel coordinates so we broadcast to the
        # server-derived room rather than the client-asserted one.
        result = django_call(
            access_token=access_token,
            method=delete,
            url=f"api/v3/messages/{message_id}/reactions/",
            data={"emoji": emoji},
        )
        bcast_channel_id = (result or {}).get("channelId") or channel_id
        bcast_channel_kind = (result or {}).get("channelKind")
        if bcast_channel_kind is None:
            bcast_channel_kind = channel_kind

        emit_in_room(
            socketio,
            namespace,
            "reaction.removed",
            {
                "messageId": message_id,
                "channelId": bcast_channel_id,
                "channelKind": bcast_channel_kind,
                # request.args userId is validated against the token at
                # connect (see connect_handlers), so it's the real user.
                "userId": request.args.get("userId"),
                "emoji": emoji,
                "correlation_id": corr,
            },
            room_for_channel(bcast_channel_kind, bcast_channel_id),
            (result or {}).get("_only_to"),
        )

        logger.info(
            f"v3 reaction.remove ok user={request.args.get('userId')} "
            f"msg={message_id} emoji={emoji} corr={corr}"
        )
        return ok_ack(correlation_id=corr)

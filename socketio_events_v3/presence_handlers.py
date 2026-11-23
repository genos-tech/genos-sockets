"""
Presence + typing events: `presence.ping` / `presence.changed` / `typing`.

These are pure broadcast events — they don't write to Django because
neither typing-indicator state nor online presence is durable. Both
collapse to "best-effort hint" semantics: a missed broadcast just means
the indicator times out a bit late or the wrong online dot persists for
another tick.

  typing:
    Client emits {channel_id, channel_kind} when the user types in a
    composer; debounced client-side so it fires at most once per
    `TYPING_THROTTLE_MS`. We re-broadcast to the channel room as
    `typing` so every member's bubble shows "X is typing…".
    No ack. No persistence.

    Only into a room this socket is in. Both events name their room from
    something the client chose (the payload's channel, the connect URL's
    team), and every room here is joined only after Django says yes, so
    "already in it" is the membership check — without it anyone could
    announce themselves into any channel or team by naming it.

    The frontend clears the indicator after TYPING_TIMEOUT_MS (5s);
    if the user keeps typing, the next emit refreshes the timeout.

  presence.ping:
    Heartbeat from any active session. We re-broadcast as
    `presence.changed` to the user's team room with status="online"
    and ts=server-now. Other team members' tabs update the green-dot
    next to this user's avatar.
    No ack. No persistence.

    The frontend treats absence of heartbeats for PRESENCE_TIMEOUT_MS
    (60s) as offline.
"""

from datetime import datetime, timezone

from flask import request
from flask_socketio import emit, rooms

from socketio_events_v3._helpers import (
    logger,
    room_for_channel,
    room_for_team,
)
from utils import flood_limits


def register_presence_events(socketio, namespace):
    @socketio.on("typing", namespace=namespace)
    def handle_typing(payload):
        """Broadcast a typing-indicator hint to the channel room.

        No ack: the client doesn't need confirmation, and the indicator
        is self-clearing on a timeout. If the broadcast fails (room
        empty, server overloaded), the indicator just doesn't show —
        no user-visible damage.
        """
        if not flood_limits.allow_event(request.sid, namespace, "typing"):
            return
        payload = payload or {}
        if not isinstance(payload, dict):
            return
        channel_id = payload.get("channel_id")
        channel_kind = payload.get("channel_kind")
        user_id = request.args.get("userId")
        if not channel_id or channel_kind is None or not user_id:
            # Invalid payload: silently drop. Typing is hint-only;
            # surfacing a validation error to the client gives nothing
            # actionable (the composer already debounced this emit).
            return
        room = room_for_channel(channel_kind, channel_id)
        if room not in rooms(namespace=namespace):
            return
        emit(
            "typing",
            {
                "channelId": channel_id,
                "channelKind": channel_kind,
                "userId": user_id,
            },
            to=room,
            namespace=namespace,
            include_self=False,
        )

    @socketio.on("presence.ping", namespace=namespace)
    def handle_presence_ping(payload):
        """Broadcast `presence.changed` to the user's team room.

        The team_id is read from connect-time query args, NOT the
        payload. Those are the client's too, though, and connect joins
        the team room only for a team the user is in, so the ping is
        sent only when that join happened.
        """
        if not flood_limits.allow_event(request.sid, namespace, "presence.ping"):
            return
        user_id = request.args.get("userId")
        team_id = request.args.get("teamId")
        if not user_id or not team_id:
            # Anonymous / pre-auth ping; can't broadcast presence
            # without a target room, so drop silently.
            return
        room = room_for_team(team_id)
        if room not in rooms(namespace=namespace):
            return
        emit(
            "presence.changed",
            {
                "userId": user_id,
                "status": "online",
                "ts": datetime.now(timezone.utc).isoformat(),
            },
            to=room,
            namespace=namespace,
            include_self=False,
        )
        # Verbose at debug level only — presence pings happen every
        # ~30s per active session and would otherwise dominate the log.
        logger.debug(f"v3 presence.ping user={user_id} team={team_id}")

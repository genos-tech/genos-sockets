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

    Only into a room this socket is in. The room is named by something the
    client chose (the payload's channel), and every room here is joined only
    after Django says yes, so "already in it" is the membership check —
    without it anyone could announce themselves into any channel by naming it.

    The frontend clears the indicator after TYPING_TIMEOUT_MS (5s);
    if the user keeps typing, the next emit refreshes the timeout.

  presence.ping:
    Sent by the phone app about once a minute while it is in the
    foreground. It is told to the same people as the web's `heartbeat`
    (`user/presence/teams/`), as `userStatus` on `/` and as
    `presence.changed` on `/v3`. Who the sender is and whether they
    appear offline are genos-api's answers; the payload is not read.
    The sender hears its own `presence.changed` too: it is how the app learns what the
    others are told of its person.

    No ack. No persistence.

    Each client treats a person it has not heard from for a while as
    offline.
"""

from datetime import datetime, timezone

from flask import request
from flask_socketio import emit, rooms

from socketio_events_v3._helpers import (
    BackendError,
    logger,
    room_for_channel,
)
from socketio_events_v3._http import django_call, get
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
    def handle_presence_ping(payload=None):
        """Tell the people who see this person's web status that they are here.

        Nothing is sent unless genos-api says who the token is and whether
        they appear offline. That is asked at every ping, not cached: a
        change made on the web holds from the next one.
        """
        if not flood_limits.allow_event(request.sid, namespace, "presence.ping"):
            return
        # Verified against the token at connect.
        user_id = request.args.get("userId")
        access_token = request.headers.get("Authorization")
        if not user_id or not access_token:
            return
        # Here because `heartbeat_handlers` imports this package.
        from socketio_events.heartbeat_handlers import (
            audience_of,
            listeners,
            presence_changed,
            presence_state,
            user_status,
        )

        try:
            me = django_call(access_token=access_token, method=get, url="api/v2/user/me/")
        except BackendError as e:
            logger.warning(f"v3 presence.ping: could not read the setting user={user_id} err={e}")
            return
        if not isinstance(me, dict) or str(me.get("id")) != str(user_id):
            return

        # `cached_get` adds `Bearer` itself.
        team_ids, card, receivers = audience_of(
            access_token.removeprefix("Bearer "), user_id, fresh=True
        )
        state = presence_state(
            {
                "isOfflineForced": "true" if me.get("is_offline_forced") else "false",
                "customStatus": me.get("custom_status") or "",
                "customStatusExpiry": me.get("custom_status_expiry"),
                # With its offset: the web reads it to tell who is still here.
                "tsLastSeen": datetime.now(timezone.utc)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z"),
            }
        )
        user = {**card, **state, "isOnline": True}
        presence = presence_changed(user)
        manager = socketio.server.manager
        for team_id in team_ids:
            for sid in listeners(manager, "/", team_id, receivers):
                socketio.send(user_status(user, team_id), to=sid, namespace="/")
            for sid in listeners(manager, namespace, team_id, receivers):
                socketio.emit("presence.changed", presence, to=sid, namespace=namespace)

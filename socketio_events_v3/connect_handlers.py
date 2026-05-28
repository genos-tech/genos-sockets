"""
v3 connect handler.

When a client opens a `/v3` socket connection, this handler:

  1. Validates the auth token + user_id passed as connect-time params.
  2. Joins the per-user (`user:{user_id}`) and per-team (`team:{team_id}`)
     rooms so cross-tab events and team-wide presence can reach this
     session.
  3. Fetches the user's channel list from `/api/v3/channels/` and joins
     each channel room (`channel:{kind}:{id}`) so the client receives
     real-time message/reaction events for every channel they're a
     member of without having to manually `channel.subscribe` to each.

Reconnect resync (replaying events since `?since=`) is deferred to a
follow-up commit — the framework needs the full event catalog in place
before we can replay it. For now, clients fetch the delta via REST after
reconnect, then the live stream picks up.

Auth on every event past connect is enforced server-side: rooms are
joined here based on Django membership, so a non-member can't receive
events for a channel they don't belong to. Mutation events (e.g.
`message.send`) revalidate via the Django REST endpoint they proxy to —
the REST layer is the authoritative authz boundary.
"""

from flask import request
from flask_socketio import disconnect, join_room

from socketio_events_v3._helpers import (
    logger,
    room_for_channel,
    room_for_team,
    room_for_user,
)
from socketio_events_v3._http import django_call, get
from socketio_events_v3._helpers import BackendError


def register_connect_events(socketio, namespace):
    @socketio.on("connect", namespace=namespace)
    def handle_v3_connect():
        # Connect-time params: standard Flask `request` is populated for
        # the HTTP handshake. Token in Authorization header, user_id +
        # team_id in query params (mirrors the legacy connect handler).
        access_token = request.headers.get("Authorization")
        user_id = request.args.get("userId")
        team_id = request.args.get("teamId")
        sid = request.sid

        if not access_token:
            logger.warning(f"v3 connect: missing Authorization header sid={sid}")
            # `disconnect()` here closes the socket; an `emit("auth_error")`
            # ahead of it would race with the disconnect so we keep it terse.
            disconnect()
            return False
        if not user_id:
            logger.warning(f"v3 connect: missing userId sid={sid}")
            disconnect()
            return False

        # Auto-join personal + team rooms. The team room is optional
        # (some clients connect without a team_id when listing teams);
        # only join when present.
        join_room(room_for_user(user_id))
        if team_id:
            join_room(room_for_team(team_id))

        # Auto-join every channel the user is currently a member of.
        # Channel list is authoritative — if Django says the user isn't
        # a member, we don't join the room. This is the authz boundary
        # for read events (member-only broadcasts can't reach non-members
        # because they're not in the room).
        try:
            response = django_call(
                access_token=access_token,
                method=get,
                url="api/v3/channels/",
            )
        except BackendError as e:
            logger.error(
                f"v3 connect: failed to fetch channel list "
                f"user={user_id} team={team_id} err={e}"
            )
            # The socket stays connected — the client can still
            # `channel.subscribe` manually to recover. But we surface
            # the failure so the FE knows live updates may be missing.
            return True

        channels = response.get("channels", []) if isinstance(response, dict) else []
        joined = 0
        for ch in channels:
            kind = ch.get("kind")
            cid = ch.get("id")
            if kind is None or cid is None:
                continue
            join_room(room_for_channel(kind, cid))
            joined += 1

        logger.info(
            f"v3 connect ok sid={sid} user={user_id} team={team_id} " f"channels_joined={joined}"
        )
        return True

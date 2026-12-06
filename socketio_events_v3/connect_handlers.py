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
  4. If the client sent a `?since=<ISO>` query param (typical on
     reconnect), replays missed events per channel via `resync.batch`
     envelopes emitted to the connecting socket. The client applies
     each envelope to its IDB like a delta sync.

Auth on every event past connect is enforced server-side: rooms are
joined here based on Django membership, so a non-member can't receive
events for a channel they don't belong to. Mutation events (e.g.
`message.send`) revalidate via the Django REST endpoint they proxy to —
the REST layer is the authoritative authz boundary.
"""

from flask import request
from flask_socketio import disconnect, emit, join_room

from socketio_events_v3._helpers import (
    BackendError,
    logger,
    room_for_channel,
    room_for_team,
    room_for_user,
)
from socketio_events_v3._http import django_call, get
from socketio_events_v3.resync_handlers import (
    MAX_CHANNELS_PER_RESYNC,
    _merge_envelope_per_channel,
    changed_channel_ids,
)
from utils import flood_limits


def register_connect_events(socketio, namespace):
    @socketio.on("disconnect", namespace=namespace)
    def handle_v3_disconnect(*_args):
        flood_limits.release(request.sid, namespace)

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

        # Bind the connection to a token-verified identity BEFORE joining
        # any user/team room. The `userId` / `teamId` query args are
        # client-supplied; without this check a client could connect with
        # `?userId=<victim>` and join the victim's `user:{id}` room, which
        # receives their private cross-tab pushes (read.advanced, pin/flag
        # add+remove, channel.created, channel.member_removed, activity.
        # created). `request.args` is fixed for the connection's lifetime,
        # so verifying it once here also makes every downstream handler's
        # `request.args.get("userId")` (pin/flag/read/presence) trustworthy.
        #
        # `api/v2/user/me/` resolves the *token's* user and 401s on an
        # invalid/expired token — which also closes the prior hole where a
        # bad token still reached the room joins (the channel-list failure
        # path below keeps the socket connected).
        if flood_limits.try_open(sid, namespace, flood_limits.client_ip(request)):
            disconnect()
            return False
        if flood_limits.token_recently_refused(access_token):
            logger.warning(f"v3 connect: token refused moments ago sid={sid}")
            flood_limits.release(sid, namespace)
            disconnect()
            return False
        try:
            me = django_call(
                access_token=access_token,
                method=get,
                url="api/v2/user/me/",
            )
        except BackendError as e:
            logger.warning(f"v3 connect: token validation failed sid={sid} err={e}")
            if flood_limits.is_auth_refusal(e):
                flood_limits.remember_refused_token(access_token)
            flood_limits.release(sid, namespace)
            if flood_limits.is_transient_failure(e):
                raise flood_limits.try_again_refusal() from e
            disconnect()
            return False

        auth_user_id = str((me or {}).get("id") or "")
        if not auth_user_id:
            logger.warning(f"v3 connect: user/me returned no id sid={sid}")
            flood_limits.release(sid, namespace)
            disconnect()
            return False
        if auth_user_id != str(user_id):
            logger.warning(
                f"v3 connect: userId spoof rejected sid={sid} "
                f"claimed={user_id} token_user={auth_user_id}"
            )
            flood_limits.release(sid, namespace)
            disconnect()
            return False
        if flood_limits.bind_user(sid, namespace, auth_user_id):
            flood_limits.release(sid, namespace)
            disconnect()
            return False

        # Auto-join the personal room using the token-verified id.
        join_room(room_for_user(auth_user_id))

        # Team room is optional (some clients connect without a team_id
        # when listing teams). Join ONLY when the authenticated user is
        # actually a member of the claimed team — otherwise a client could
        # pass `?teamId=<other team>` and receive that team's presence
        # stream. `getMyTeams` is the cached heartbeat endpoint; we pass
        # the token-derived id (NOT the raw client arg) so the membership
        # set is authoritative.
        if team_id:
            try:
                my_teams = django_call(
                    access_token=access_token,
                    method=get,
                    url="api/v2/team/getMyTeams/",
                    queries={"user_id": auth_user_id},
                )
            except BackendError as e:
                logger.warning(f"v3 connect: getMyTeams failed sid={sid} err={e}")
                my_teams = None
            member_team_ids = {
                str(t.get("teamId")) for t in (my_teams or []) if isinstance(t, dict)
            }
            if str(team_id) in member_team_ids:
                join_room(room_for_team(team_id))
            else:
                logger.warning(
                    f"v3 connect: teamId not a member — skipping team room "
                    f"sid={sid} user={auth_user_id} claimed_team={team_id}"
                )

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
        joined_channels = []  # [(kind, id), ...] for reconnect-resync below
        for ch in channels:
            kind = ch.get("kind")
            cid = ch.get("id")
            if kind is None or cid is None:
                continue
            join_room(room_for_channel(kind, cid))
            joined_channels.append((kind, cid))
            joined += 1

        # Reconnect-resync: if the client supplied `?since=<ISO>`, replay
        # missed events per channel via `resync.batch` envelopes. Mirrors
        # the `resync` event handler logic; this just runs automatically
        # on reconnect so the client doesn't have to emit it explicitly.
        #
        # Per-channel failures emit a `resync.error` event so the FE knows
        # one channel is stale without killing the rest of the resync.
        # Capped at `MAX_CHANNELS_PER_RESYNC` channels — beyond that, the
        # client should fall back to per-channel REST delta sync (the
        # auto-rejoin above keeps the live stream working for new events).
        since = request.args.get("since")
        replayed = 0
        replay_errors = 0
        asked = 0
        if since and joined_channels:
            queries = {"since": since}
            to_replay = joined_channels[:MAX_CHANNELS_PER_RESYNC]
            # Ask once which chats changed, and replay only those (MIP-2734): a reconnect after a short
            # blip used to cost two calls for every chat, one chat after another, to find nothing. If the
            # API has no such answer (404, "all") every chat is replayed; if it fails, none is (MIP-2888).
            try:
                verdict = changed_channel_ids(django_call, access_token, since)
            except BackendError as e:
                # No replay while the API is struggling: say which chats are stale instead.
                verdict = None
                for _kind, cid in to_replay:
                    emit("resync.error", {"channel_id": cid, "error": str(e)})
                    replay_errors += 1
                to_replay = []
            if verdict is not None:
                changed, known, _as_of = verdict
                to_replay = [
                    (kind, cid)
                    for kind, cid in to_replay
                    if str(cid) not in known or str(cid) in changed
                ]
            asked = len(to_replay)
            for kind, cid in to_replay:
                try:
                    messages_env = django_call(
                        access_token=access_token,
                        method=get,
                        url=f"api/v3/channels/{cid}/messages/",
                        queries=queries,
                    )
                    threads_env = django_call(
                        access_token=access_token,
                        method=get,
                        url=f"api/v3/channels/{cid}/threads/",
                        queries=queries,
                    )
                    envelope = _merge_envelope_per_channel(messages_env, threads_env)
                    # Only emit if there's actual data to replay — saves
                    # a no-op roundtrip on every channel for clients that
                    # are reconnecting after a clean idle period.
                    data = envelope.get("data") or {}
                    if (
                        data.get("messages")
                        or data.get("thread_messages")
                        or data.get("deletes")
                        or envelope.get("force_full_reload")
                    ):
                        emit(
                            "resync.batch",
                            {
                                "channel_id": cid,
                                "envelope": envelope,
                            },
                        )
                        replayed += 1
                except BackendError as e:
                    logger.warning(
                        f"v3 connect resync partial failure "
                        f"channel={cid} err={e} user={user_id}"
                    )
                    emit(
                        "resync.error",
                        {"channel_id": cid, "error": str(e)},
                    )
                    replay_errors += 1

        logger.info(
            f"v3 connect ok sid={sid} user={user_id} team={team_id} "
            f"channels_joined={joined} since={since!r} "
            f"asked={asked} replayed={replayed} replay_errors={replay_errors}"
        )
        return True

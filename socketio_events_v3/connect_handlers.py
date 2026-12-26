"""
v3 connect handler.

When a client opens a `/v3` socket connection, this handler:

  1. Validates the auth token + user_id passed as connect-time params.
  2. Joins the per-user (`user:{user_id}`) and per-team (`team:{team_id}`)
     rooms so cross-tab events and team-wide presence can reach this
     session.
  3. Fetches the ids of the user's channels from `/api/v3/channels/ids/`
     (the full list, `/api/v3/channels/`, while the API has no such route) and joins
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

A team or channel list the API does not answer is asked again later, with the
socket left open (`utils.room_retry`). Channels joined that way then get what
they missed as `resync.batch`.
"""

from datetime import datetime, timedelta, timezone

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
from utils.room_retry import fetch_current, join_rooms_later

# What this server tells without being asked, so that a client can stop asking for it.
SERVER_FEATURES = {"taskComments": True}

# How far before the connect a late join's catch-up reaches, for clocks that differ.
LATE_JOIN_SINCE_MARGIN = timedelta(seconds=30)


def _fetch_my_teams(access_token, user_id):
    """The caller's team ids, or None when the API did not answer."""
    try:
        my_teams = django_call(
            access_token=access_token,
            method=get,
            url="api/v2/team/getMyTeams/",
            queries={"user_id": user_id},
        )
    except BackendError as e:
        logger.warning(f"v3 connect: getMyTeams failed user={user_id} err={e}")
        return None
    return {str(t.get("teamId")) for t in (my_teams or []) if isinstance(t, dict)}


def _list_channels(access_token):
    """The API's answer naming the caller's channels: ids and kinds only (MIP-2884).

    An API deployed before that route answers 404, and the full list is asked instead. Any
    other failure is raised: asking a struggling API for the much dearer list would add load.
    """
    try:
        return django_call(access_token=access_token, method=get, url="api/v3/channels/ids/")
    except BackendError as e:
        if not str(e).startswith("404"):
            raise
    return django_call(access_token=access_token, method=get, url="api/v3/channels/")


def _fetch_channels(access_token, user_id):
    """The caller's `[(kind, id), ...]`, or None when the API did not answer."""
    try:
        response = _list_channels(access_token)
    except BackendError as e:
        logger.error(f"v3 connect: failed to fetch channel list user={user_id} err={e}")
        return None
    channels = response.get("channels", []) if isinstance(response, dict) else []
    return [
        (ch.get("kind"), ch.get("id"))
        for ch in channels
        if ch.get("kind") is not None and ch.get("id") is not None
    ]


def _replay(access_token, channels, since, send, user_id, keep_checkpoint=False):
    """Send `resync.batch` for each of `channels` with something newer than `since`.

    `keep_checkpoint` leaves out the envelope's `server_time`, so the client takes the
    rows without moving its sync checkpoint: for a replay whose `since` is this server's
    own guess, anything older that the client never fetched must stay fetchable.
    Returns `(replayed, errors)`.
    """
    replayed = errors = 0
    for _kind, cid in channels:
        try:
            envelopes = [
                django_call(
                    access_token=access_token,
                    method=get,
                    url=f"api/v3/channels/{cid}/{stream}/",
                    queries={"since": since},
                )
                for stream in ("messages", "threads")
            ]
            envelope = _merge_envelope_per_channel(*envelopes)
            if keep_checkpoint:
                envelope.update(server_time=None, force_full_reload=False)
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
                send("resync.batch", {"channel_id": cid, "envelope": envelope})
                replayed += 1
        except BackendError as e:
            logger.warning(
                f"v3 connect resync partial failure channel={cid} err={e} user={user_id}"
            )
            send("resync.error", {"channel_id": cid, "error": str(e)})
            errors += 1
    return replayed, errors


def _join_channels_later(socketio, namespace, sid, user_id, since):
    """The channel list did not arrive at connect: join once it does, then catch up."""
    found = []

    def fetch(access_token):
        channels = _fetch_channels(access_token, user_id)
        if channels is None:
            return None
        found[:] = channels
        return [room_for_channel(kind, cid) for kind, cid in channels]

    def catch_up(access_token):
        def send(event, data):
            socketio.emit(event, data, to=sid, namespace=namespace)

        send("server.features", SERVER_FEATURES)
        to_replay = found[:MAX_CHANNELS_PER_RESYNC]
        try:
            verdict = changed_channel_ids(django_call, access_token, since)
            reason = "could not tell which chats changed"
        except BackendError as e:
            verdict, reason = None, str(e)
        if verdict is None:
            # Nothing is replayed here: say which chats may be stale, and the client
            # syncs them from its own checkpoint.
            for _kind, cid in to_replay:
                send("resync.error", {"channel_id": cid, "error": reason})
            return
        changed, known, _as_of = verdict
        to_replay = [(k, c) for k, c in to_replay if str(c) not in known or str(c) in changed]
        _replay(access_token, to_replay, since, send, user_id, keep_checkpoint=True)

    join_rooms_later(socketio, namespace, sid, "v3 connect channels", fetch, catch_up)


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
            transient = flood_limits.is_transient_failure(e)
            if transient:
                logger.warning(
                    f"v3 connect: could not check the token, answering try again "
                    f"sid={sid} err={e}"
                )
            else:
                logger.warning(f"v3 connect: token validation failed sid={sid} err={e}")
            if flood_limits.is_auth_refusal(e):
                flood_limits.remember_refused_token(access_token)
            flood_limits.release(sid, namespace)
            if transient:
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

            def fetch_team_room(token):
                member_team_ids = _fetch_my_teams(token, auth_user_id)
                if member_team_ids is None:
                    return None
                if str(team_id) in member_team_ids:
                    return [room_for_team(team_id)]
                logger.warning(
                    f"v3 connect: teamId not a member — skipping team room "
                    f"sid={sid} user={auth_user_id} claimed_team={team_id}"
                )
                return []

            team_rooms = fetch_current(lambda: fetch_team_room(access_token))
            if team_rooms is None:
                join_rooms_later(socketio, namespace, sid, "v3 connect team", fetch_team_room)
            else:
                for room in team_rooms:
                    join_room(room)

        # Auto-join every channel the user is currently a member of.
        # Channel list is authoritative — if Django says the user isn't
        # a member, we don't join the room. This is the authz boundary
        # for read events (member-only broadcasts can't reach non-members
        # because they're not in the room).
        since = request.args.get("since")
        connected_at = datetime.now(timezone.utc)
        joined_channels = fetch_current(lambda: _fetch_channels(access_token, auth_user_id))
        if joined_channels is None:
            # The socket stays connected and the list is asked again.
            late_since = since or (connected_at - LATE_JOIN_SINCE_MARGIN).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            _join_channels_later(socketio, namespace, sid, auth_user_id, late_since)
            return True

        for kind, cid in joined_channels:
            join_room(room_for_channel(kind, cid))
        joined = len(joined_channels)
        # Only now: what a chat's room is told reaches this socket from here on.
        emit("server.features", SERVER_FEATURES)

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
        replayed = 0
        replay_errors = 0
        asked = 0
        if since and joined_channels:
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
            replayed, replay_errors = _replay(access_token, to_replay, since, emit, user_id)

        logger.info(
            f"v3 connect ok sid={sid} user={user_id} team={team_id} "
            f"channels_joined={joined} since={since!r} "
            f"asked={asked} replayed={replayed} replay_errors={replay_errors}"
        )
        return True

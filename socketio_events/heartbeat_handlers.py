import sys
from datetime import datetime, timezone

sys.path.append("..")

from cachetools import TTLCache
from flask import request
from flask_socketio import send

from django_request_handlers.main_handler import cached_get, describe_response, drop_cached
from socketio_events_v3._helpers import own_sids, room_for_team
from utils import flood_limits
from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()

AUDIENCE_URL = "user/presence/teams/"

# Who has had their card refetched in the last 30 seconds (the card's own
# cache window). A beat whose avatar never matches the server's (a blank
# localStorage, a made-up URL) would otherwise skip the cache on every
# beat, and a client can beat as often as it likes.
_refreshed = TTLCache(maxsize=10_000, ttl=30)

# What a beat may still say about its sender: the presence state only the
# sender's own browser knows, and nothing else. Each with the type the
# client sends, so a beat can't plant an object or a 10 MB string in every
# roster it reaches. `customStatus` is capped where the API caps it.
_PRESENCE_STRINGS = {
    "isOfflineForced": 8,
    "customStatus": 50,
    "customStatusExpiry": 40,
    "tsLastSeen": 40,
}


def register_heartbeat_events(socketio):
    @socketio.on("heartbeat")
    def handle_heartbeat(data):
        if not flood_limits.allow_event(request.sid, "/", "heartbeat"):
            return
        connected_user_id = request.args.get("userId")
        access_token = request.headers.get("Authorization")

        if access_token in ["", None]:
            logger.error("heartbeat without an access token")
            return
        if not isinstance(data, dict) or not data.get("is_online"):
            return
        beat = data.get("user")
        if not isinstance(beat, dict) or not beat:
            return

        team_ids, card, receivers = audience_of(access_token, connected_user_id, beat)
        user = {**card, **presence_state(beat), "isOnline": True}
        # The same, for a client that listens on `/v3` only (the phone app).
        presence = presence_changed(user)

        manager = socketio.server.manager
        for team_id in team_ids:
            for sid in listeners(manager, "/", team_id, receivers):
                send(user_status(user, team_id), to=sid, callback=acknowledge)
            for sid in listeners(manager, "/v3", team_id, receivers):
                socketio.emit("presence.changed", presence, to=sid, namespace="/v3")


def listeners(manager, namespace, team_id, receivers) -> list:
    """The sockets in one team's room that a card may be sent to.

    The room holds guests and other teams' people too, who are shown only part
    of the team: `receivers` is genos-api's `{team id: user ids}` of who may
    hear this sender there. A room it does not list hears nothing. None (an API
    that does not say yet) is the whole room.
    """
    v3 = namespace == "/v3"
    room = room_for_team(team_id) if v3 else team_id
    if receivers is None:
        return [room]
    named = set(receivers.get(team_id) or [])
    if v3:
        return own_sids(manager, namespace, room, named)
    return own_sids(manager, namespace, room, named, user_room=str)


def user_status(user, team_id) -> dict:
    """What the web is told in one team room.

    `teamId` is the room's own, so a sender nobody has seen yet is filed under
    the team that heard them. A known sender keeps the team their roster row
    says (the client pins it, see genos-frontend `withStoredIdentity`).
    """
    return {"wsType": "userStatus", "user": {**user, "teamId": team_id}}


def presence_changed(user) -> dict:
    """What `/v3` is told: who and whether, under the id connect verified."""
    return {
        "userId": str(user["userId"]),
        "status": "offline" if user.get("isOfflineForced") == "true" else "online",
        "ts": datetime.now(timezone.utc).isoformat(),
    }


def presence_state(beat) -> dict:
    """The part of a beat the sender is the authority on.

    The socket layer used to rebroadcast the beat's whole `user` object:
    the sender's `myself`, phone number and email included, into rooms on
    the far side of cross-team shares, and with a `userId` / `userName` /
    avatar of the sender's choosing, so a member could overwrite a
    colleague's row in everyone's roster. Who the sender is now comes from
    Django (`presence_profile`); only these fields come from the beat.

    They stay beat-sourced because the server is behind on them, not
    ahead: the edit sites fire an immediate beat and only then PUT the
    change, and the card is cached here for 30 seconds besides. Taking
    them from the card would show the old status to everyone until both
    caught up. They are the sender's own state and reach nobody's row
    but theirs (the card's `userId` wins), so that is all a beat can do.
    """
    state = {}
    for key, limit in _PRESENCE_STRINGS.items():
        value = beat.get(key)
        if isinstance(value, str):
            state[key] = value[:limit]
    if beat.get("customStatusExpiry") is None and "customStatusExpiry" in beat:
        state["customStatusExpiry"] = None
    if isinstance(beat.get("isNotificationsPaused"), bool):
        state["isNotificationsPaused"] = beat["isNotificationsPaused"]
    return state


def audience_of(access_token, connected_user_id, beat=None, fresh=False) -> tuple:
    """The team rooms a heartbeat goes to, the card it is sent with, and who
    in those rooms may receive it (see `listeners`).

    All come from one Django answer (`user/presence/teams/`): the rooms
    as described below, `receivers`, and `profile`, who the sender is as the
    server knows them. Without a card (the fallback below, or an API that
    predates MIP-715) the card is just the `userId` connect verified, so
    the beat still says "online" and nothing about who they are; the
    client lays it over the row it already has.

    The card is cached for 30 seconds, and an avatar upload lands inside
    that window. When the beat's avatar differs from the cached card's,
    the card is fetched once more without the cache, so a fresh upload
    is not answered with the old picture (which the sender's own other
    tabs would then adopt, see genos-frontend `useReconcileMyselfAvatar`).
    At most once per window per person, and the beat's avatar is only
    ever the trigger, never the value.

    A `presence.ping` has no avatar to compare, so it asks with `fresh`: an
    old picture sent to one's own web tabs would be taken up by them.
    """
    audience = _presence_audience(access_token, connected_user_id, fresh=fresh)
    if (
        isinstance(audience, dict)
        and isinstance(audience.get("profile"), dict)
        and isinstance(beat, dict)
        and beat.get("avatarImgPath") != audience["profile"].get("avatarImgPath")
        and str(connected_user_id) not in _refreshed
    ):
        _refreshed[str(connected_user_id)] = True
        audience = _presence_audience(access_token, connected_user_id, fresh=True)

    bare = {"userId": str(connected_user_id)}
    if isinstance(audience, dict) and isinstance(audience.get("teamIds"), list):
        card = audience.get("profile")
        if not isinstance(card, dict) or str(card.get("userId")) != str(connected_user_id):
            card = bare
        team_ids = [str(team_id) for team_id in audience["teamIds"] if team_id]
        receivers = None
        if "receivers" in audience:
            # Said but unreadable reaches nobody, not the whole room.
            receivers = audience["receivers"]
            receivers = receivers if isinstance(receivers, dict) else {}
        return team_ids, card, receivers

    team_ids, receivers = _fallback_audience(access_token, connected_user_id)
    return team_ids, bare, receivers


def _presence_audience(access_token, connected_user_id, fresh=False):
    queries = {"user_id": connected_user_id}
    if fresh:
        drop_cached(AUDIENCE_URL, queries, ttl=30)
    return cached_get(
        access_token=access_token,
        url=AUDIENCE_URL,
        queries=queries,
        ttl=30,
    )


def _fallback_audience(access_token, connected_user_id) -> tuple:
    """The team rooms this person's status belongs in, and who may hear it there.

    Only the teams the person is a member of, and in each only its members: this
    answer does not say what anyone outside a team shares with the sender.

    Not "the teams they can switch into", which is what this used to ask
    (`team/getMyTeams/`) and is a smaller set: it stops at the team
    boundary, so anyone reached through a cross-team share was never in a
    room the other side listens to and rendered as permanently offline to
    the very people they are in a chat with. Django answers the wider
    question, including the teams on the other side of a live share
    (`user/presence/teams/`).

    `user_id` travels in the query because `cached_get` deliberately
    leaves the token out of its cache key — without it, one person's
    audience would be served to the next caller. Django checks it against
    the token and refuses anyone else's.

    Falls back to the old question if the new one fails: presence inside
    your own team is the part people notice, and a 5xx should not take it
    down. `cached_get` reports failure as `{"error": ...}`, and iterating
    that dict yields strings — hence the shape guards rather than a
    truthiness check.
    """
    logger.error("presence/teams did not return a team list")
    my_teams = cached_get(
        access_token=access_token,
        url="team/getMyTeams/",
        queries={"user_id": connected_user_id},
        ttl=30,
    )
    if not isinstance(my_teams, list):
        logger.error(f"getMyTeams did not return a team list: {describe_response(my_teams)}")
        return [], {}
    receivers = {
        str(team["teamId"]): [
            # The owner need not be listed, and the sender always hears itself.
            str(connected_user_id),
            str(team.get("teamOwnerId")),
            *(str(m.get("userId")) for m in team.get("teamMembers") or []),
        ]
        for team in my_teams
        if isinstance(team, dict) and team.get("teamId") and not team.get("isGuest")
    }
    return list(receivers), receivers

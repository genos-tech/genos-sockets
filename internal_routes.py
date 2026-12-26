"""Routes only genos-api calls (`/internal/*`), authenticated by `utils/internal_auth`.

genos-api writes some task comments without going through this service's
`task_comment` socket handler: the agent's and MCP's `add_comment` /
`update_comment` / `delete_comment`, undo, and any plain REST client. Nothing
announced those, so another person's open task never showed them until it was
reopened. genos-api now tells this service after such a write commits, and this
route re-sends it to the project room in the shape the browser already handles
(`wsType: "task"`, see genos-frontend `websocket-handlers.ts`), so the app needs
no change to start showing them.

The body carries facts only: the project, task and comment ids, what happened,
and for a delete the live count. The event is built here, so the wire format
stays this service's, and no comment text is relayed: the app refetches the
list when it hears of a change.
"""

from __future__ import annotations

from flask import jsonify, request

from config.config import Config
from socketio_events_v3._helpers import emit_in_room
from utils import room_retry
from utils.custom_logger import CustomLogger
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, verify

logger = CustomLogger.setup_logger()

TASK_COMMENT_PATH = "/internal/broadcast/task-comment"
# Ids and a count: a few hundred bytes. Anything bigger is not from genos-api.
MAX_BODY_BYTES = 4096
ACTIONS = ("created", "edited", "deleted")
# `ChannelKind.PM` in genos-api.
PROJECT_CHAT_KIND = 3


def _is_id(value) -> bool:
    """A positive integer. `True` is an int in Python and not an id."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def build_task_comment_event(payload) -> dict | None:
    """The `wsType: "task"` event for a request body, or None if it is malformed.

    Same shape the `task_comment` socket handler sends, minus the comment text.
    """
    if not isinstance(payload, dict):
        return None
    project_id = payload.get("projectId")
    task_id = payload.get("taskId")
    comment_id = payload.get("commentId")
    action = payload.get("action")
    if not (_is_id(project_id) and _is_id(task_id) and _is_id(comment_id)):
        return None
    if action not in ACTIONS:
        return None
    is_private = payload.get("isPrivate", False)
    if not isinstance(is_private, bool):
        return None

    event = {
        "wsType": "task",
        "isReactionUpdated": False,
        "projectId": project_id,
        "taskId": task_id,
        "commentId": comment_id,
        "isEdited": action == "edited",
        "isPrivate": is_private,
    }
    if action == "deleted":
        count = payload.get("taskCommentCount")
        # The app SETS its comment chip from this on a delete, so a missing or
        # wrong one would corrupt it; refuse rather than guess.
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            return None
        event["isDeleted"] = True
        event["taskCommentCount"] = count
    return event


# The `/v3` name for the same change (MIP-3740). `server.features` tells a client it is sent.
TASK_COMMENT_V3_EVENT = "task.comment_changed"
# Besides the members of the project's chat, only a task's own holders and the project's owner.
MAX_OUTSIDE_READERS = 10


def build_task_comment_v3(payload) -> tuple[list[str], dict] | None:
    """`(rooms, data)` of `task.comment_changed` on `/v3` for a request body that
    `build_task_comment_event` took, or None when it names no chat.

    `channelId` is the project's chat: its members are the project's members. `readerIds` are
    people who may read the task without being one (its assignee or reporter, say). genos-api
    decides both. Ids only, and no comment text.
    """
    from socketio_events_v3._helpers import room_for_channel, room_for_user

    channel_id = payload.get("channelId")
    readers = payload.get("readerIds", [])
    if not _is_text_id(channel_id):
        return None
    if not isinstance(readers, list) or len(readers) > MAX_OUTSIDE_READERS:
        return None
    if not all(_is_text_id(reader) for reader in readers):
        return None
    rooms = [room_for_channel(PROJECT_CHAT_KIND, channel_id)]
    rooms += [room_for_user(reader) for reader in readers]
    return rooms, {
        "projectId": payload["projectId"],
        "taskId": payload["taskId"],
        "commentId": payload["commentId"],
        "action": payload["action"],
    }


ACTIVITY_PATH = "/internal/broadcast/activity"
# One serialized activity: a few items of ids and short titles. 16 KB is far above that.
MAX_ACTIVITY_BODY_BYTES = 16384
# `ActivityType` in genos-api: 1 thread_reply ... 6 ai_app.
ACTIVITY_TYPES = range(1, 7)


def build_activity_push(payload) -> tuple[str, dict] | None:
    """`(recipient user id, the activity)` for a request body, or None if it is malformed.

    `{"userId": str, "activity": {...}}`, the activity exactly as genos-api's
    `ActivitySerializer` wrote it (what the `activity.created` events the handlers relay
    already carry). It is relayed as given, so the wire format stays genos-api's; this only
    refuses what is not one: not an object, no id, an unknown type, or an activity that is
    for somebody other than the room it would be sent to.
    """
    if not isinstance(payload, dict):
        return None
    user_id = payload.get("userId")
    activity = payload.get("activity")
    if not _is_text_id(user_id) or not isinstance(activity, dict):
        return None
    if not _is_text_id(activity.get("id")):
        return None
    atype = activity.get("activityType")
    if not isinstance(atype, int) or isinstance(atype, bool) or atype not in ACTIVITY_TYPES:
        return None
    if activity.get("recipientUserId") != user_id:
        return None
    return user_id, activity


ACTIVITY_READ_PATH = "/internal/broadcast/activity-read"
# A user id, up to a feed page of activity ids, and the flag.
MAX_ACTIVITY_READ_IDS = 200
MAX_ACTIVITY_READ_BODY_BYTES = 16384


def build_activity_read(payload) -> tuple[str, dict] | None:
    """`(user id, data)` for a request body, or None if it is malformed (MIP-3926).

    `{"userId": str, "activityIds": [str], "isRead": bool}`: that person marked these activities
    done, or not done, on one of their devices. Ids and the flag only, to their own room.
    """
    if not isinstance(payload, dict):
        return None
    user_id = payload.get("userId")
    ids = payload.get("activityIds")
    is_read = payload.get("isRead")
    if not _is_text_id(user_id) or not isinstance(is_read, bool):
        return None
    if not isinstance(ids, list) or not 0 < len(ids) <= MAX_ACTIVITY_READ_IDS:
        return None
    if not all(_is_text_id(i) for i in ids):
        return None
    return user_id, {"activityIds": ids, "isRead": is_read}


INBOX_PATH = "/internal/broadcast/inbox"
# A user id and a team id: nothing else rides on it.
MAX_INBOX_BODY_BYTES = 1024
BLOCKS_PATH = "/internal/broadcast/blocks"


APP_CARD_PATH = "/internal/broadcast/app-card"
# A title, a line of text and an address.
MAX_APP_CARD_BODY_BYTES = 8192


def build_app_card(payload) -> tuple[str, dict] | None:
    """`(user id, the card)` for a request body, or None if it is malformed.

    `{"userId": str, "card": {"id", "apps", "tag", "title", "body", "url", "icon"?,
    "messageId"?}}`: the notification
    genos-api would push to a browser, for the member's desktop app to show instead (MIP-3655).
    `apps` are the device ids of the apps it is for: the others in the room leave it alone. They
    tell genos-api that the card with this `id` came.
    `url` is a path inside Genos, never another site.
    """
    if not isinstance(payload, dict):
        return None
    user_id = payload.get("userId")
    card = payload.get("card")
    if not _is_text_id(user_id) or not isinstance(card, dict):
        return None
    tag, title, body, url = (card.get(key) for key in ("tag", "title", "body", "url"))
    if not all(isinstance(value, str) for value in (tag, title, body, url)):
        return None
    if not tag or not title or not url.startswith("/") or url.startswith("//"):
        return None
    icon, message_id = card.get("icon"), card.get("messageId")
    if any(value is not None and not isinstance(value, str) for value in (icon, message_id)):
        return None
    apps = card.get("apps")
    if (
        not _is_text_id(card.get("id"))
        or not isinstance(apps, list)
        or not apps
        or not all(_is_text_id(app) for app in apps)
    ):
        return None
    return user_id, {
        "id": card["id"],
        "apps": apps,
        "tag": tag,
        "title": title,
        "body": body,
        "url": url,
        "icon": icon,
        "messageId": message_id,
    }


MESSAGE_PATH = "/internal/broadcast/message"
# One serialized message. A task card is a few KB (its blocks, mentions, metadata); 128 KB is far
# above that and still bounded.
MAX_MESSAGE_BODY_BYTES = 131072
# What genos-api says happened -> the event the chat already listens on for it.
MESSAGE_EVENTS = {"created": "message.created", "updated": "message.updated"}

# The same for a message that is on one person's own devices only (MIP-3628).
OWN_MESSAGE_PATH = "/internal/broadcast/own-message"

MEMBERSHIP_REMOVED_PATH = "/internal/membership/removed"
# Ids only, but a team removal names every project and chat the person was in.
MAX_MEMBERSHIP_BODY_BYTES = 65536
MAX_ROOMS = 500
SCOPES = ("team", "project", "channel")
# A person's credentials ended (MIP-2241): `{"userId"}` and nothing else.
USER_DISCONNECT_PATH = "/internal/user/disconnect"
MAX_USER_DISCONNECT_BODY_BYTES = 1024
V2_NAMESPACE = "/"
V3_NAMESPACE = "/v3"

MESSAGES_DELETED_PATH = "/internal/broadcast/messages-deleted"
# One batch of "Delete all my messages" is 200 ids; 500 ids of 36 characters is ~20 KB.
MAX_MESSAGES_DELETED = 500
MAX_MESSAGES_DELETED_BODY_BYTES = 32768


def _is_text_id(value, *, limit: int = 64) -> bool:
    """A short id made of letters, digits and dashes (a UUID, or a channel id)."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and all(c.isalnum() or c == "-" for c in value)
    )


TODO_PATH = "/internal/broadcast/todo"
# A user id and a team id: nothing else rides on it.
MAX_TODO_BODY_BYTES = 1024


def build_user_nudge(payload) -> tuple[str, str | None] | None:
    """`(user id, team id or None)` for a request body, or None if it is malformed.

    `{"userId": str, "teamId"?: str}`: the body of every user-room nudge (`INBOX_PATH` MIP-1627,
    `TODO_PATH` MIP-1626). It says only THAT something of that user's changed, never what it is:
    an Inbox row can hold a request's text, a digest or a report, a to-do is private to one
    person, and these routes must not be a way to put content in front of anybody. The app
    answers by re-reading its own rows with the member's own token.
    """
    if not isinstance(payload, dict):
        return None
    user_id = payload.get("userId")
    if not _is_text_id(user_id):
        return None
    team_id = payload.get("teamId")
    if team_id is not None and not _is_text_id(team_id):
        return None
    return user_id, team_id


# The names each route's tests (and callers) already use.
build_inbox_push = build_todo_push = build_user_nudge


def register_user_nudge(
    app,
    socketio,
    signing_secret: str | None,
    *,
    path: str,
    event: str,
    endpoint: str,
    label: str,
    max_body_bytes: int,
) -> None:
    """Add one signed `POST <path>` that emits `event` to ONE user's `/v3` room and nothing else.

    Every such route is the same: refuse if no secret is configured (503), refuse a body over
    `max_body_bytes` (413), check the api's signature (401), validate `{userId, teamId?}` (400),
    then send `{"teamId": ...}` to `user:<userId>`. Only the path, the event name, the size limit
    and the label in the refusal log differ, so a change to that flow is made once, here.
    """

    def view():
        if not signing_secret:
            return jsonify({"error": "internal broadcast is not configured"}), 503

        if (request.content_length or 0) > max_body_bytes:
            return jsonify({"error": "body too large"}), 413
        body = request.get_data(cache=True)
        if len(body) > max_body_bytes:
            return jsonify({"error": "body too large"}), 413

        if not verify(
            signing_secret,
            request.headers.get(TIMESTAMP_HEADER),
            request.headers.get(SIGNATURE_HEADER),
            body,
        ):
            logger.warning(f"internal {label} push refused: bad or stale signature")
            return jsonify({"error": "unauthorized"}), 401

        pushed = build_user_nudge(request.get_json(silent=True))
        if pushed is None:
            return jsonify({"error": "invalid body"}), 400
        user_id, team_id = pushed

        socketio.emit(event, {"teamId": team_id}, to=f"user:{user_id}", namespace=V3_NAMESPACE)
        return jsonify({"ok": True}), 200

    app.add_url_rule(path, endpoint=endpoint, view_func=view, methods=["POST"])


def build_membership_removal(payload) -> dict | None:
    """What to take a person out of, from a request body; None if it is malformed.

    `{"userId", "scope": "team"|"project"|"channel", "teamId", "projectIds": [int],
    "channels": [{"kind": 1-4, "id": str}], "leaveTeamRoom"?: true}`. Facts only: sockets
    builds the room names. Any scope leaves what is listed. A team removal also leaves the
    team's own room, and so does `leaveTeamRoom` (MIP-2684: a person from another team who
    has nothing left in this one), without telling their app the team went.
    """
    if not isinstance(payload, dict):
        return None
    user_id = payload.get("userId")
    team_id = payload.get("teamId")
    scope = payload.get("scope")
    if not (_is_text_id(user_id) and _is_text_id(team_id) and scope in SCOPES):
        return None
    projects = payload.get("projectIds", [])
    channels = payload.get("channels", [])
    if not isinstance(projects, list) or not isinstance(channels, list):
        return None
    if len(projects) > MAX_ROOMS or len(channels) > MAX_ROOMS:
        return None
    if not all(_is_id(p) for p in projects):
        return None
    clean_channels = []
    for ch in channels:
        if not isinstance(ch, dict):
            return None
        kind, cid = ch.get("kind"), ch.get("id")
        if not (isinstance(kind, int) and not isinstance(kind, bool) and 1 <= kind <= 4):
            return None
        if not _is_text_id(cid):
            return None
        clean_channels.append({"kind": kind, "id": cid})
    removal = {
        "userId": user_id,
        "teamId": team_id,
        "scope": scope,
        "projectIds": list(dict.fromkeys(projects)),
        "channels": clean_channels,
    }
    if payload.get("leaveTeamRoom") is True:
        removal["leaveTeamRoom"] = True
    return removal


CHANNEL_APPEARED_PATH = "/internal/broadcast/channel"
# Four ids and a kind: a few hundred bytes. Anything bigger is not from genos-api.
MAX_CHANNEL_APPEARED_BODY_BYTES = 1024


def build_channel_appeared(payload) -> dict | None:
    """`{"userId", "teamId", "channelId", "kind"}` for a request body, or None if it is
    malformed (MIP-1719).

    Facts only, and never content: no title, no member list, no message. It says THAT a chat
    became visible to this person (a restored group, a group made over REST), not what it is;
    the app answers by re-reading its own chat list with its own token, so what it may see is
    still decided by genos-api. `kind` is a chat kind, 1-4 (DM, GM, PM, MDM).
    """
    if not isinstance(payload, dict):
        return None
    user_id = payload.get("userId")
    team_id = payload.get("teamId")
    channel_id = payload.get("channelId")
    kind = payload.get("kind")
    if not (_is_text_id(user_id) and _is_text_id(team_id) and _is_text_id(channel_id)):
        return None
    if not (isinstance(kind, int) and not isinstance(kind, bool) and 1 <= kind <= 4):
        return None
    return {"userId": user_id, "teamId": team_id, "channelId": channel_id, "kind": kind}


def build_message_push(payload) -> tuple[str, str, dict] | None:
    """`(event name, room, message)` for a request body, or None if it is malformed (MIP-1459).

    `{"event": "created"|"updated", "message": {...}}`, the message exactly as genos-api's
    `MessageSerializer` wrote it (what the `message.created` / `message.updated` events the
    handlers relay already carry). It is relayed as given, so the wire format stays genos-api's;
    this only refuses what is not one: not an object, an unknown event, no id, or no channel to
    send it to. The ROOM comes from the message's own channel, never from a separate field, so a
    body cannot name one place and carry another's message.
    """
    from socketio_events_v3._helpers import public_fields, room_for_channel

    if not isinstance(payload, dict):
        return None
    name = payload.get("event")
    message = payload.get("message")
    if not isinstance(name, str) or name not in MESSAGE_EVENTS or not isinstance(message, dict):
        return None
    if not _is_text_id(message.get("id")) or not _is_text_id(message.get("channelId")):
        return None
    kind = message.get("channelKind")
    if not (isinstance(kind, int) and not isinstance(kind, bool) and 1 <= kind <= 4):
        return None
    return (
        MESSAGE_EVENTS[name],
        room_for_channel(kind, message["channelId"]),
        public_fields(message),
    )


def build_messages_deleted(payload) -> tuple[str, str, dict] | None:
    """`(event name, room, data)` for a request body, or None if it is malformed (MIP-1951).

    `{"channelId": str, "channelKind": 1-4, "messageIds": [str, ...]}`: some messages of one chat
    were force-deleted. The event carries ids only, never text; the client blanks those rows it
    holds. The room comes from the channel fields, and only those three are relayed.
    """
    from socketio_events_v3._helpers import room_for_channel

    if not isinstance(payload, dict):
        return None
    channel_id = payload.get("channelId")
    kind = payload.get("channelKind")
    ids = payload.get("messageIds")
    if not _is_text_id(channel_id):
        return None
    if not (isinstance(kind, int) and not isinstance(kind, bool) and 1 <= kind <= 4):
        return None
    if not isinstance(ids, list) or not ids or len(ids) > MAX_MESSAGES_DELETED:
        return None
    if not all(_is_text_id(i) for i in ids):
        return None
    unique = list(dict.fromkeys(ids))
    return (
        "messages.deleted",
        room_for_channel(kind, channel_id),
        {"channelId": channel_id, "channelKind": kind, "messageIds": unique},
    )


HUDDLE_PATH = "/internal/broadcast/huddle"
# What happened to a huddle (a call inside a chat): the same names the app listens on.
HUDDLE_EVENTS = ("huddle.started", "huddle.updated", "huddle.ended")
# genos-api lets 25 people into a huddle; above that this is only a bound on the body.
MAX_HUDDLE_PARTICIPANTS = 50
# Two ids per person: 50 people are about 5 KB.
MAX_HUDDLE_BODY_BYTES = 8192


def build_huddle_push(payload) -> tuple[str, str, dict] | None:
    """`(event name, room, data)` for a request body, or None if it is malformed (MIP-3529).

    `{"event": "huddle.started"|"huddle.updated"|"huddle.ended", "huddleId": str,
    "channelId": str, "channelKind": 1-4, "participants": [{"id": str, "userId": str}, ...]}`.

    This is the one definition of the payload; genos-api's `realtime_push.push_huddle` sends
    exactly it. `participants` is everyone in the call now, never a difference, so an event that
    was missed is repaired by the next one. `id` is the person's id inside the call (the only
    thing the media server knows them by) and `userId` is who that is, so the app can put its own
    name and picture on it. An ended huddle has nobody in it. Ids only: no name or title is
    relayed. The room comes from the channel fields.
    """
    from socketio_events_v3._helpers import room_for_channel

    if not isinstance(payload, dict):
        return None
    event = payload.get("event")
    huddle_id = payload.get("huddleId")
    channel_id = payload.get("channelId")
    kind = payload.get("channelKind")
    people = payload.get("participants")
    if not isinstance(event, str) or event not in HUDDLE_EVENTS:
        return None
    if not (_is_text_id(huddle_id) and _is_text_id(channel_id)):
        return None
    if not (isinstance(kind, int) and not isinstance(kind, bool) and 1 <= kind <= 4):
        return None
    if not isinstance(people, list) or len(people) > MAX_HUDDLE_PARTICIPANTS:
        return None
    if event == "huddle.ended" and people:
        return None
    participants = []
    for person in people:
        if not isinstance(person, dict):
            return None
        if not (_is_text_id(person.get("id")) and _is_text_id(person.get("userId"))):
            return None
        participants.append({"id": person["id"], "userId": person["userId"]})
    return (
        event,
        room_for_channel(kind, channel_id),
        {
            "huddleId": huddle_id,
            "channelId": channel_id,
            "channelKind": kind,
            "participants": participants,
        },
    )


HUDDLE_DISMISSED_PATH = "/internal/broadcast/huddle-dismissed"
HUDDLE_RING_PATH = "/internal/broadcast/huddle-ring"
# Two ids.
MAX_HUDDLE_DISMISSED_BODY_BYTES = 512


def build_huddle_dismissed(payload) -> tuple[str, dict] | None:
    """`(user id, data)` for a request body, or None if it is malformed (MIP-3895).

    `{"userId": str, "huddleId": str}`: that person said "Not now" to a ringing huddle, or closed
    its missed notice, on one of their devices, so the others stop too. It goes to that person's
    own room only: nobody else, the caller included, is told.
    """
    if not isinstance(payload, dict):
        return None
    user_id = payload.get("userId")
    huddle_id = payload.get("huddleId")
    if not (_is_text_id(user_id) and _is_text_id(huddle_id)):
        return None
    return user_id, {"huddleId": huddle_id}


def build_huddle_ring(payload) -> tuple[str, dict] | None:
    """`(user id, data)` for a request body, or None if it is malformed (MIP-3965).

    `{"userId": str, "huddleId": str}`, the shape of a dismissal: somebody in that huddle rings
    this person into it. It goes to that person's own room only. Who rings is not sent: the app
    reads it from genos-api.
    """
    return build_huddle_dismissed(payload)


def rooms_to_leave(removal: dict) -> dict[str, list[str]]:
    """{namespace: rooms} the removed person's sockets must leave."""
    from socketio_events.connect_handlers import project_room
    from socketio_events_v3._helpers import room_for_channel, room_for_team

    v2 = [project_room(p) for p in removal["projectIds"]]
    v3 = [room_for_channel(c["kind"], c["id"]) for c in removal["channels"]]
    if removal["scope"] == "team" or removal.get("leaveTeamRoom"):
        v2.append(removal["teamId"])
        v3.append(room_for_team(removal["teamId"]))
    return {V2_NAMESPACE: v2, V3_NAMESPACE: v3}


def apply_membership_removal(socketio, removal: dict) -> int:
    """Take every socket of the person out of the rooms; tell them. Returns how many sockets.

    The person's sockets are found in their own rooms (`<userId>` on `/`, `user:<userId>` on
    `/v3`), which they join on connect, and each leaves the rooms of what they lost, so
    their open browser stops receiving it at once instead of when it reconnects. Rooms they
    were never in are ignored by the server. The notice goes to their user room, which they
    keep, so the app can update its lists.
    """
    from socketio_events_v3._helpers import room_for_user

    # A connection still waiting for its room list must not join from an older answer.
    room_retry.note_removal()
    user_rooms = {V2_NAMESPACE: removal["userId"], V3_NAMESPACE: room_for_user(removal["userId"])}
    rooms = rooms_to_leave(removal)
    manager = socketio.server.manager
    sockets = 0
    for namespace, user_room in user_rooms.items():
        for sid, _eio in list(manager.get_participants(namespace, user_room)):
            sockets += 1
            for room in rooms[namespace]:
                socketio.server.leave_room(sid, room, namespace=namespace)
    notice = {
        "scope": removal["scope"],
        "teamId": removal["teamId"],
        "projectIds": removal["projectIds"],
        "channels": removal["channels"],
    }
    socketio.emit("membership.removed", notice, to=user_rooms[V3_NAMESPACE], namespace=V3_NAMESPACE)
    return sockets


def build_user_disconnect(payload) -> str | None:
    """The user id from `{"userId"}`, or None for anything else (extra keys included)."""
    if not isinstance(payload, dict) or set(payload) != {"userId"}:
        return None
    user_id = payload["userId"]
    return user_id if _is_text_id(user_id) else None


def apply_user_disconnect(socketio, user_id: str) -> int:
    """Close every open socket of the person, on both namespaces. Returns how many.

    Found in their own rooms (`<userId>` on `/`, `user:<userId>` on `/v3`), which every
    connection joins on connect. The token is only checked at connect, so without this a
    stolen session kept receiving pushes after a password reset or an operator cutoff.
    """
    from socketio_events_v3._helpers import room_for_user

    user_rooms = {V2_NAMESPACE: user_id, V3_NAMESPACE: room_for_user(user_id)}
    manager = socketio.server.manager
    closed = 0
    for namespace, room in user_rooms.items():
        for sid, _eio in list(manager.get_participants(namespace, room)):
            socketio.server.disconnect(sid, namespace=namespace)
            closed += 1
    return closed


def register_internal_routes(app, socketio, secret: str | None = None) -> None:
    """Add `/internal/*` to `app`. `secret` defaults to `SOCKETS_INTERNAL_SECRET`."""
    signing_secret = Config.SOCKETS_INTERNAL_SECRET if secret is None else secret

    @app.post(TASK_COMMENT_PATH)
    def broadcast_task_comment():
        if not signing_secret:
            # Not configured here: refuse everything instead of accepting a
            # call signed with an empty key.
            return jsonify({"error": "internal broadcast is not configured"}), 503

        if (request.content_length or 0) > MAX_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413
        body = request.get_data(cache=True)
        if len(body) > MAX_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413

        if not verify(
            signing_secret,
            request.headers.get(TIMESTAMP_HEADER),
            request.headers.get(SIGNATURE_HEADER),
            body,
        ):
            logger.warning("internal broadcast refused: bad or stale signature")
            return jsonify({"error": "unauthorized"}), 401

        payload = request.get_json(silent=True)
        event = build_task_comment_event(payload)
        if event is None:
            return jsonify({"error": "invalid body"}), 400

        socketio.send(event, to=f"prj-{event['projectId']}")
        v3 = build_task_comment_v3(payload)
        if v3 is not None:
            rooms, data = v3
            # One list of rooms, so a socket in two of them hears it once.
            socketio.emit(TASK_COMMENT_V3_EVENT, data, to=rooms, namespace=V3_NAMESPACE)
        return jsonify({"ok": True}), 200

    @app.post(ACTIVITY_PATH)
    def broadcast_activity():
        """An activity genos-api made without a socket handler to announce it (MIP-1432: what
        a member's AI app did over MCP): send `activity.created` to the recipient's `/v3`
        user room, the event and room the Activity feed already listens on."""
        if not signing_secret:
            return jsonify({"error": "internal broadcast is not configured"}), 503

        if (request.content_length or 0) > MAX_ACTIVITY_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413
        body = request.get_data(cache=True)
        if len(body) > MAX_ACTIVITY_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413

        if not verify(
            signing_secret,
            request.headers.get(TIMESTAMP_HEADER),
            request.headers.get(SIGNATURE_HEADER),
            body,
        ):
            logger.warning("internal activity push refused: bad or stale signature")
            return jsonify({"error": "unauthorized"}), 401

        pushed = build_activity_push(request.get_json(silent=True))
        if pushed is None:
            return jsonify({"error": "invalid body"}), 400
        user_id, activity = pushed

        socketio.emit("activity.created", activity, to=f"user:{user_id}", namespace=V3_NAMESPACE)
        return jsonify({"ok": True}), 200

    @app.post(ACTIVITY_READ_PATH)
    def broadcast_activity_read():
        """A person marked activities done or not done (MIP-3926): send `activity.read_changed`
        to their own `/v3` room, so their other tabs and devices show it."""
        if not signing_secret:
            return jsonify({"error": "internal broadcast is not configured"}), 503

        if (request.content_length or 0) > MAX_ACTIVITY_READ_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413
        body = request.get_data(cache=True)
        if len(body) > MAX_ACTIVITY_READ_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413

        if not verify(
            signing_secret,
            request.headers.get(TIMESTAMP_HEADER),
            request.headers.get(SIGNATURE_HEADER),
            body,
        ):
            logger.warning("internal activity-read push refused: bad or stale signature")
            return jsonify({"error": "unauthorized"}), 401

        pushed = build_activity_read(request.get_json(silent=True))
        if pushed is None:
            return jsonify({"error": "invalid body"}), 400
        user_id, data = pushed

        socketio.emit("activity.read_changed", data, to=f"user:{user_id}", namespace=V3_NAMESPACE)
        return jsonify({"ok": True}), 200

    # Something changed in a member's Inbox with no socket handler to announce it (MIP-1627: a
    # digest, a reminder or a report filed by a cron, an approved agent write, a read flag flipped
    # on another device): `inbox.changed` to the member's `/v3` user room. Facts only; the app
    # re-reads the rows itself.
    register_user_nudge(
        app,
        socketio,
        signing_secret,
        path=INBOX_PATH,
        event="inbox.changed",
        endpoint="broadcast_inbox",
        label="inbox",
        max_body_bytes=MAX_INBOX_BODY_BYTES,
    )

    @app.post(APP_CARD_PATH)
    def broadcast_app_card():
        """A notification for the member's desktop app (MIP-3655): `app.card` to their `/v3` user
        room. A browser that hears it does nothing with it."""
        if not signing_secret:
            return jsonify({"error": "internal broadcast is not configured"}), 503

        if (request.content_length or 0) > MAX_APP_CARD_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413
        body = request.get_data(cache=True)
        if len(body) > MAX_APP_CARD_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413

        if not verify(
            signing_secret,
            request.headers.get(TIMESTAMP_HEADER),
            request.headers.get(SIGNATURE_HEADER),
            body,
        ):
            logger.warning("internal app-card push refused: bad or stale signature")
            return jsonify({"error": "unauthorized"}), 401

        pushed = build_app_card(request.get_json(silent=True))
        if pushed is None:
            return jsonify({"error": "invalid body"}), 400
        user_id, card = pushed

        socketio.emit("app.card", card, to=f"user:{user_id}", namespace=V3_NAMESPACE)
        return jsonify({"ok": True}), 200

    # A member blocked or unblocked somebody (MIP-3628): `blocks.changed` to their own devices,
    # which read their list again. It goes to nobody else and names nobody.
    register_user_nudge(
        app,
        socketio,
        signing_secret,
        path=BLOCKS_PATH,
        event="blocks.changed",
        endpoint="broadcast_blocks",
        label="blocks",
        max_body_bytes=MAX_INBOX_BODY_BYTES,
    )

    @app.post(OWN_MESSAGE_PATH)
    @app.post(MESSAGE_PATH)
    def broadcast_message():
        """A message genos-api wrote without a socket handler to announce it (MIP-1459: the
        task card it posts for a task made over MCP): send `message.created` / `message.updated`
        to the channel's `/v3` room, the event and room the chat already listens on, so a
        colleague who has that chat open sees it now instead of at their next sync."""
        if not signing_secret:
            return jsonify({"error": "internal broadcast is not configured"}), 503

        if (request.content_length or 0) > MAX_MESSAGE_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413
        body = request.get_data(cache=True)
        if len(body) > MAX_MESSAGE_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413

        if not verify(
            signing_secret,
            request.headers.get(TIMESTAMP_HEADER),
            request.headers.get(SIGNATURE_HEADER),
            body,
        ):
            logger.warning("internal message push refused: bad or stale signature")
            return jsonify({"error": "unauthorized"}), 401

        payload = request.get_json(silent=True)
        pushed = build_message_push(payload)
        # `own-message` also names the one person of that room it is for.
        only_to = None
        if pushed is not None and request.path == OWN_MESSAGE_PATH:
            only_to = [payload["userId"]] if _is_text_id(payload.get("userId")) else []
        if pushed is None or only_to == []:
            return jsonify({"error": "invalid body"}), 400
        event, room, message = pushed

        emit_in_room(socketio, V3_NAMESPACE, event, message, room, only_to)
        return jsonify({"ok": True}), 200

    @app.post(MESSAGES_DELETED_PATH)
    def broadcast_messages_deleted():
        """Messages of one chat were force-deleted (MIP-1951, "Delete all my messages"): send
        `messages.deleted` (ids only) to the channel's `/v3` room, so open chats blank those rows
        now. One post per batch instead of one `message.updated` per message."""
        if not signing_secret:
            return jsonify({"error": "internal broadcast is not configured"}), 503

        if (request.content_length or 0) > MAX_MESSAGES_DELETED_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413
        body = request.get_data(cache=True)
        if len(body) > MAX_MESSAGES_DELETED_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413

        if not verify(
            signing_secret,
            request.headers.get(TIMESTAMP_HEADER),
            request.headers.get(SIGNATURE_HEADER),
            body,
        ):
            logger.warning("internal messages-deleted push refused: bad or stale signature")
            return jsonify({"error": "unauthorized"}), 401

        pushed = build_messages_deleted(request.get_json(silent=True))
        if pushed is None:
            return jsonify({"error": "invalid body"}), 400
        event, room, data = pushed

        socketio.emit(event, data, to=room, namespace=V3_NAMESPACE)
        return jsonify({"ok": True}), 200

    @app.post(HUDDLE_PATH)
    def broadcast_huddle():
        """A huddle started, someone came or went, or it ended (MIP-3529): send that event (ids
        only) to the channel's `/v3` room, so the chat list shows "live" without a reload."""
        if not signing_secret:
            return jsonify({"error": "internal broadcast is not configured"}), 503

        if (request.content_length or 0) > MAX_HUDDLE_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413
        body = request.get_data(cache=True)
        if len(body) > MAX_HUDDLE_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413

        if not verify(
            signing_secret,
            request.headers.get(TIMESTAMP_HEADER),
            request.headers.get(SIGNATURE_HEADER),
            body,
        ):
            logger.warning("internal huddle push refused: bad or stale signature")
            return jsonify({"error": "unauthorized"}), 401

        pushed = build_huddle_push(request.get_json(silent=True))
        if pushed is None:
            return jsonify({"error": "invalid body"}), 400
        event, room, data = pushed

        socketio.emit(event, data, to=room, namespace=V3_NAMESPACE)
        return jsonify({"ok": True}), 200

    def _to_one_person(build, event: str, label: str):
        """A signed `{"userId", "huddleId"}` body, sent on to that person's own `/v3` room."""
        if not signing_secret:
            return jsonify({"error": "internal broadcast is not configured"}), 503

        if (request.content_length or 0) > MAX_HUDDLE_DISMISSED_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413
        body = request.get_data(cache=True)
        if len(body) > MAX_HUDDLE_DISMISSED_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413

        if not verify(
            signing_secret,
            request.headers.get(TIMESTAMP_HEADER),
            request.headers.get(SIGNATURE_HEADER),
            body,
        ):
            logger.warning("internal %s push refused: bad or stale signature", label)
            return jsonify({"error": "unauthorized"}), 401

        pushed = build(request.get_json(silent=True))
        if pushed is None:
            return jsonify({"error": "invalid body"}), 400
        user_id, data = pushed

        socketio.emit(event, data, to=f"user:{user_id}", namespace=V3_NAMESPACE)
        return jsonify({"ok": True}), 200

    @app.post(HUDDLE_DISMISSED_PATH)
    def broadcast_huddle_dismissed():
        """One person dismissed a huddle's ringing (MIP-3895): send `huddle.dismissed` to their
        own `/v3` room, so their other tabs and devices stop."""
        return _to_one_person(build_huddle_dismissed, "huddle.dismissed", "huddle-dismissed")

    @app.post(HUDDLE_RING_PATH)
    def broadcast_huddle_ring():
        """Somebody rings one person into a running huddle (MIP-3965): send `huddle.ring` to
        their own `/v3` room."""
        return _to_one_person(build_huddle_ring, "huddle.ring", "huddle-ring")

    @app.post(MEMBERSHIP_REMOVED_PATH)
    def membership_removed():
        """A person was removed from a team, project or chat (MIP-1371): take their open
        sockets out of its rooms now, so they stop receiving it before they reconnect."""
        if not signing_secret:
            return jsonify({"error": "internal broadcast is not configured"}), 503

        if (request.content_length or 0) > MAX_MEMBERSHIP_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413
        body = request.get_data(cache=True)
        if len(body) > MAX_MEMBERSHIP_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413

        if not verify(
            signing_secret,
            request.headers.get(TIMESTAMP_HEADER),
            request.headers.get(SIGNATURE_HEADER),
            body,
        ):
            logger.warning("internal membership push refused: bad or stale signature")
            return jsonify({"error": "unauthorized"}), 401

        removal = build_membership_removal(request.get_json(silent=True))
        if removal is None:
            return jsonify({"error": "invalid body"}), 400

        sockets = apply_membership_removal(socketio, removal)
        return jsonify({"ok": True, "sockets": sockets}), 200

    @app.post(USER_DISCONNECT_PATH)
    def user_disconnect():
        """A person's credentials ended (MIP-2241): close their open sockets now."""
        if not signing_secret:
            return jsonify({"error": "internal broadcast is not configured"}), 503

        if (request.content_length or 0) > MAX_USER_DISCONNECT_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413
        body = request.get_data(cache=True)
        if len(body) > MAX_USER_DISCONNECT_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413

        if not verify(
            signing_secret,
            request.headers.get(TIMESTAMP_HEADER),
            request.headers.get(SIGNATURE_HEADER),
            body,
        ):
            logger.warning("internal user disconnect refused: bad or stale signature")
            return jsonify({"error": "unauthorized"}), 401

        user_id = build_user_disconnect(request.get_json(silent=True))
        if user_id is None:
            return jsonify({"error": "invalid body"}), 400

        sockets = apply_user_disconnect(socketio, user_id)
        return jsonify({"ok": True, "sockets": sockets}), 200

    @app.post(CHANNEL_APPEARED_PATH)
    def broadcast_channel_appeared():
        """A chat became visible to one person with no socket handler to announce it (MIP-1719:
        a group restored by its owner, a group made over REST): send `channel.appeared` to that
        person's `/v3` user room so every tab of theirs re-reads its chat list. The mirror of
        `/internal/membership/removed`, which tells the app a chat went; genos-api sends one
        post per member. A person who is not connected is a `200` with `"sockets": 0`."""
        if not signing_secret:
            return jsonify({"error": "internal broadcast is not configured"}), 503

        if (request.content_length or 0) > MAX_CHANNEL_APPEARED_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413
        body = request.get_data(cache=True)
        if len(body) > MAX_CHANNEL_APPEARED_BODY_BYTES:
            return jsonify({"error": "body too large"}), 413

        if not verify(
            signing_secret,
            request.headers.get(TIMESTAMP_HEADER),
            request.headers.get(SIGNATURE_HEADER),
            body,
        ):
            logger.warning("internal channel push refused: bad or stale signature")
            return jsonify({"error": "unauthorized"}), 401

        appeared = build_channel_appeared(request.get_json(silent=True))
        if appeared is None:
            return jsonify({"error": "invalid body"}), 400

        from socketio_events_v3._helpers import room_for_user

        room = room_for_user(appeared["userId"])
        sockets = len(list(socketio.server.manager.get_participants(V3_NAMESPACE, room)))
        notice = {
            "teamId": appeared["teamId"],
            "channelId": appeared["channelId"],
            "kind": appeared["kind"],
        }
        socketio.emit("channel.appeared", notice, to=room, namespace=V3_NAMESPACE)
        return jsonify({"ok": True, "sockets": sockets}), 200

    # A member's to-dos changed with no socket handler to announce it (MIP-1626: a to-do written
    # over MCP, by the in-app agent or by another REST client): `todo.changed` to the OWNER's `/v3`
    # user room, so every tab they have open re-reads its list. Facts only.
    register_user_nudge(
        app,
        socketio,
        signing_secret,
        path=TODO_PATH,
        event="todo.changed",
        endpoint="broadcast_todo",
        label="todo",
        max_body_bytes=MAX_TODO_BODY_BYTES,
    )

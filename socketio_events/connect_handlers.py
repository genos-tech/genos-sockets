import sys

sys.path.append("..")

import traceback

from flask import request
from flask_socketio import ConnectionRefusedError, disconnect, emit, join_room

from django_request_handlers.main_handler import http_request_with_token, methodType
from utils import flood_limits
from utils.custom_logger import CustomLogger
from utils.room_retry import fetch_current, join_rooms_later

logger = CustomLogger.setup_logger()


def _resolve_token_user_id(access_token):
    """The user id the TOKEN belongs to, or None if it isn't valid.

    Raises the "try again" refusal when Django did not answer (timeout, 5xx, 429):
    that says nothing about the token (MIP-2883). Read timeouts are not retried
    here: the client asks again, and a slow API is not asked three times.

    `http_request_with_token` never raises — it swallows transport and
    HTTP errors into `{"error": ...}` — so a 401 arrives as a dict with an
    `error` key, not an exception. Anything that isn't a dict carrying an
    `id` is treated as failure, which keeps this fail-closed.
    """
    if flood_limits.token_recently_refused(access_token):
        return None
    me = http_request_with_token(
        access_token=access_token,
        method=methodType.GET,
        url="user/me/",
        retry_reads=False,
    )
    if isinstance(me, dict) and flood_limits.is_transient_failure(me.get("error")):
        logger.warning(f"connect: could not check the token err={me.get('error')}")
        raise flood_limits.try_again_refusal()
    if not isinstance(me, dict) or me.get("error") or not me.get("id"):
        if isinstance(me, dict) and flood_limits.is_auth_refusal(me.get("error")):
            flood_limits.remember_refused_token(access_token)
        return None
    return str(me["id"])


def _member_team_ids(access_token, user_id, retry_reads=True):
    """The caller's team ids, or None when the API did not answer."""
    teams = http_request_with_token(
        access_token=access_token,
        method=methodType.GET,
        url="team/getMyTeams/",
        queries={"user_id": user_id},
        retry_reads=retry_reads,
    )
    if not isinstance(teams, list):
        return None
    return {str(t.get("teamId")) for t in teams if isinstance(t, dict)}


PROJECT_ROOM_PREFIX = "prj-"


def project_room(project_id) -> str:
    """The room a project's task events (comments, reactions, ...) are sent to."""
    return f"{PROJECT_ROOM_PREFIX}{project_id}"


def is_joined_project(project) -> bool:
    """Whether the caller is a MEMBER of this item of `project/projects/`.

    That list is every project in the team, private ones included: it is how a
    person finds a project to ask to join, so `isJoined` is the only thing in it
    that says who may see inside. Anything other than a literal True (a missing
    key from an older API included) is "not a member": the room is withheld.
    """
    return isinstance(project, dict) and project.get("isJoined") is True


def _fetch_projects(access_token, user_id, team_id, retry_reads=True):
    """The team's project list, or None when the API did not answer."""
    response = http_request_with_token(
        access_token=access_token,
        method=methodType.GET,
        url="project/projects/",
        queries={"attendee_id": user_id, "team_id": team_id},
        retry_reads=retry_reads,
    )
    return response if isinstance(response, list) else None


def _team_rooms(member_team_ids, team_id, user_id):
    if str(team_id) in member_team_ids:
        return [team_id]
    logger.warning(
        f"connect: teamId not a member — skipping team room user={user_id} claimed_team={team_id}"
    )
    return []


def _project_rooms(projects):
    return [
        project_room(p["projectId"])
        for p in projects
        if is_joined_project(p) and p.get("projectId") is not None
    ]


def _join_team_later(socketio, sid, user_id, team_id):
    def fetch(access_token):
        member_team_ids = _member_team_ids(access_token, user_id, retry_reads=False)
        if member_team_ids is None:
            return None
        return _team_rooms(member_team_ids, team_id, user_id)

    join_rooms_later(socketio, "/", sid, "connect team", fetch)


def _join_projects_later(socketio, sid, user_id, team_id):
    def fetch(access_token):
        projects = _fetch_projects(access_token, user_id, team_id, retry_reads=False)
        return None if projects is None else _project_rooms(projects)

    join_rooms_later(socketio, "/", sid, "connect projects", fetch)


def register_connect_events(socketio):
    @socketio.on("connect")
    def handle_connect(auth=None):
        # `auth` carries the optional payload from `io.connect(..., {auth: {...}})`
        # on the FE. We don't use it today, but Flask-SocketIO 5.x passes it
        # positionally, so the handler must accept it or the connection
        # raises `TypeError: handle_connect() takes 0 positional arguments`
        # on every socket open.
        team_id = request.args.get("teamId")
        connected_user_id = request.args.get("userId")
        access_token = request.headers.get("Authorization")
        logger.info(f"connect: user={connected_user_id} team={team_id}")

        if access_token in ["", None]:
            emit(
                "auth_error",
                {"message": "Authorization token is missing or invalid"},
            )
            return

        # Bind the connection to a token-verified identity BEFORE joining
        # any room. This namespace previously checked only that the
        # Authorization header was NON-EMPTY and then joined
        # `join_room(userId)` / `join_room(teamId)` straight from the
        # query string — so `Authorization: x` was enough to:
        #
        #   * sit in any team's room and passively harvest the identity
        #     and online status of every member, because the `heartbeat`
        #     handler broadcasts each member's profile to `teamId`; and
        #   * sit in any user's room and receive their inbox traffic —
        #     eleven `send(..., to=<user_id>)` sites across the
        #     join/approve/reject/note-access/ownership-claim handlers.
        #
        # `/v3` was hardened this way (`socketio_events_v3/connect_handlers.py`);
        # this namespace was registered alongside it and missed the pass.
        #
        # Verifying `userId` once here also makes every downstream
        # `request.args.get("userId")` trustworthy — `request.args` is
        # fixed for the connection's lifetime. That matters beyond the room
        # joins: `cached_get` deliberately omits the token from its cache
        # key and relies on callers putting every authorization-relevant
        # id into `queries`, and its one caller (`heartbeat`) passes this
        # very `userId`.
        sid = request.sid
        if flood_limits.try_open(sid, "/", flood_limits.client_ip(request)):
            emit("auth_error", {"message": "Too many connections"})
            disconnect()
            return False
        try:
            auth_user_id = _resolve_token_user_id(access_token)
        except ConnectionRefusedError:
            flood_limits.release(sid, "/")
            raise
        if not auth_user_id:
            logger.warning("connect: token validation failed")
            flood_limits.release(sid, "/")
            emit("auth_error", {"message": "Authorization token is missing or invalid"})
            disconnect()
            return False
        if connected_user_id is not None and auth_user_id != str(connected_user_id):
            logger.warning(
                f"connect: userId spoof rejected claimed={connected_user_id} "
                f"token_user={auth_user_id}"
            )
            flood_limits.release(sid, "/")
            disconnect()
            return False
        if flood_limits.bind_user(sid, "/", auth_user_id):
            flood_limits.release(sid, "/")
            emit("auth_error", {"message": "Too many connections"})
            disconnect()
            return False

        try:
            # Personal room — joined with the TOKEN-derived id, never the
            # client's claim. Still used by the surviving non-chat event
            # surfaces (notifications, task events, request/approve
            # handlers). The DM/GM/MDM room joins that used to live here
            # were deleted alongside the legacy chat WS handlers in
            # Phase 4; v3 chat traffic uses the `/v3` namespace's
            # `channel.subscribe` event instead.
            join_room(auth_user_id)

            # Team room only when the authenticated user really belongs to
            # the claimed team. `getMyTeams` is asked with the
            # token-derived id so the membership set is authoritative.
            if team_id:
                member_team_ids = fetch_current(
                    lambda: _member_team_ids(access_token, auth_user_id)
                )
                if member_team_ids is None:
                    _join_team_later(socketio, sid, auth_user_id, team_id)
                else:
                    for room in _team_rooms(member_team_ids, team_id, auth_user_id):
                        join_room(room)

            # Project rooms — task_comment_handlers / task_body_mention_handlers
            # broadcast to `prj-{project_id}` for cross-pane task realtime.
            #
            # Only the projects the caller is a MEMBER of (MIP-1358). This list
            # is NOT scoped to the caller's projects: it is every project in the
            # team, private ones included, so joining a room per item put every
            # team member in every project's room. A comment written in a private
            # project reached the browser of a colleague who is not in it, comment
            # text included. Membership is what the API itself uses to decide who
            # may read a task (`can_access_task`).
            response = fetch_current(lambda: _fetch_projects(access_token, auth_user_id, team_id))
            if response is None:
                logger.warning(f"connect: project list unavailable for user={auth_user_id}")
                _join_projects_later(socketio, sid, auth_user_id, team_id)
                return
            for project in response:
                project_id = project.get("projectId")
                if project_id is None:
                    error_msg = "projectId not found in a http request of api/v2/project/projects/"
                    logger.error(error_msg)
                    emit("param_error", {"message": error_msg})
                    continue
                if not is_joined_project(project):
                    continue
                logger.debug(f"`{connected_user_id}` joins to project `{project_room(project_id)}`")
                join_room(project_room(project_id))
        except Exception:
            logger.error(traceback.format_exc())

"""Finish a connect's room joins later, when the API could not list them in time (MIP-2909).

A connect whose channel, project or team list fails still succeeds, and without this the
connection would stay in no room for as long as it lasts, hearing nothing. The socket stays
up and the list is asked again here, so the client does not reconnect and the token is not
checked again.

Bounded: one background task per missing list, at most `len(RETRY_DELAYS)` requests each.
It ends as soon as the list is read or the connection closes.
"""

import random

from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()

# Seconds before each try, each spread over 0.5x to 1.5x so the connections that failed
# together do not ask again together. About five minutes in all.
RETRY_DELAYS = (5, 10, 20, 40, 60, 60, 60, 60)

# How many membership removals this process has applied.
_removals = 0


def note_removal():
    """Someone was removed from something: a list read before now may still name it."""
    global _removals
    _removals += 1


def removal_count():
    """Compare two readings to tell whether a removal was applied in between."""
    return _removals


def fetch_current(fetch):
    """What `fetch()` answers, asked once more if a membership changed while it was asking.

    None when it has no answer, or the second answer is out of date too: join nothing from it.
    The caller joins straight away, with no I/O in between (under gevent nothing else runs then).
    """
    for _ in range(2):
        removals_before = _removals
        answer = fetch()
        if answer is None or _removals == removals_before:
            return answer
    return None


def join_rooms_later(socketio, namespace, sid, what, fetch, after_join=None):
    """Ask `fetch(access_token)` until it answers, then join what it names.

    `fetch` returns a list of room names, or None when the API did not answer. `after_join`
    runs once, after the rooms are joined. The token is read from the connection before each
    try, so a renewed one (`rebind_token`) is used.
    """
    socketio.start_background_task(_run, socketio, namespace, sid, what, fetch, after_join)


def _run(socketio, namespace, sid, what, fetch, after_join):
    server = socketio.server

    def connected():
        return server.manager.is_connected(sid, namespace)

    for delay in RETRY_DELAYS:
        socketio.sleep(delay * (0.5 + random.random()))  # nosec B311
        if not connected():
            return
        try:
            environ = server.get_environ(sid, namespace) or {}
            removals_before = _removals
            room_names = fetch(environ.get("HTTP_AUTHORIZATION"))
            # A removal applied while the API was answering found no room to leave, and
            # joining from that answer would undo it: ask again.
            if room_names is None or _removals != removals_before:
                continue
            # The connection may have closed while the API was answering.
            if not connected():
                return
            for room in room_names:
                server.enter_room(sid, room, namespace=namespace)
            logger.info(f"{what}: joined {len(room_names)} room(s) on a later try sid={sid}")
        except Exception:
            logger.exception(f"{what}: later try failed sid={sid}")
            continue
        # Outside the loop's retry: the rooms are joined, whatever happens next.
        if after_join:
            try:
                after_join(environ.get("HTTP_AUTHORIZATION"))
            except Exception:
                logger.exception(f"{what}: after joining sid={sid}")
        return
    logger.error(f"{what}: gave up after {len(RETRY_DELAYS)} tries sid={sid}")

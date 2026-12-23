"""
Helpers shared across v3 socketio handlers.

Three concerns live here:
  1. Ack envelope: every client→server emit returns a {ok, error?, code?,
     data?, correlation_id?} envelope. Handlers wrap their body in
     `with_ack()` so an unhandled exception becomes `ok=False` with the
     traceback logged — silent failures are structurally impossible.
  2. Correlation IDs: every event carries an id so a single message's
     lifecycle (send → DB write → broadcast → ack → client receive) is
     traceable via grep.
  3. Room names: `channel:{kind}:{id}` per plan §3.2. Centralized so a
     typo in one handler can't desync the rest.
"""

import functools
import traceback
import uuid

from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()


# ---- Ack envelope ----------------------------------------------------------


def ok_ack(data=None, correlation_id=None):
    """Build a success ack."""
    ack = {"ok": True}
    if data is not None:
        ack["data"] = data
    if correlation_id:
        ack["correlation_id"] = correlation_id
    return ack


def err_ack(code, message, correlation_id=None, api_refusal=None):
    """Build a failure ack.

    `code` is a short machine-readable string (e.g. "FORBIDDEN",
    "BACKEND_ERROR", "VALIDATION_FAILED"). `message` is human-readable
    detail. The frontend keys error toasts off `code`, not `message`.

    `api_refusal` is left out unless an HTTP 403 or 404 was answered (see `BackendError`).
    """
    ack = {"ok": False, "code": code, "message": message}
    if api_refusal is not None:
        ack["api_refusal"] = api_refusal
    if correlation_id:
        ack["correlation_id"] = correlation_id
    return ack


def with_ack(event_name):
    """Decorator: wrap a handler body so unhandled exceptions become an
    `err_ack("INTERNAL", ...)` instead of a silent crash.

    The wrapped handler can either (a) `return` an ack dict or
    (b) raise — exceptions are caught, logged with the correlation_id
    extracted from the payload, and converted to `err_ack`. Either way
    a well-formed ack reaches the client.

    Usage:
        @socketio.on("message.send", namespace="/v3")
        @with_ack("message.send")
        def handle_message_send(payload):
            # ... body ...
            return ok_ack(data=...)
    """

    def decorator(fn):
        @functools.wraps(fn)
        def wrapped(payload=None):
            payload = payload or {}
            corr = payload.get("correlation_id")
            try:
                ack = fn(payload)
                # If the handler forgot to return an ack, build a generic
                # success — better than the client hanging forever on the
                # callback. Log loudly so the missing return doesn't go
                # unnoticed.
                if ack is None:
                    logger.warning(
                        f"v3 handler {event_name!r} returned None — "
                        f"defaulting to ok_ack. Fix the handler."
                    )
                    return ok_ack(correlation_id=corr)
                return ack
            except BackendError as e:
                logger.warning(f"v3 {event_name} BACKEND_ERROR: {e} corr={corr}")
                return err_ack(
                    "BACKEND_ERROR",
                    str(e),
                    correlation_id=corr,
                    api_refusal=e.api_refusal,
                )
            except Exception:
                # Last-resort catch — any uncaught exception in a handler
                # becomes a structured error to the client. The full
                # traceback goes to the server log.
                logger.error(
                    f"v3 {event_name} INTERNAL error corr={corr}\n" f"{traceback.format_exc()}"
                )
                return err_ack(
                    "INTERNAL",
                    "Internal server error.",
                    correlation_id=corr,
                )

        return wrapped

    return decorator


# ---- Correlation IDs -------------------------------------------------------


def ensure_correlation_id(payload):
    """Return the correlation_id from the payload, generating one if
    missing. The id is echoed on every server event derived from this
    client emit so the full lifecycle is grep-able.
    """
    cid = (payload or {}).get("correlation_id")
    if not cid:
        cid = uuid.uuid4().hex
    return cid


# ---- Room names ------------------------------------------------------------


def public_fields(message):
    """A Django response with every internal key removed.

    Keys prefixed with `_` are the Django→Flask hop's private channel —
    `_v3_activities` is the one that exists today, carrying PER-RECIPIENT
    notification data (who was mentioned, and how). Broadcasting that to
    a channel hands everyone else's notifications to everyone in the
    room, which is a disclosure rather than a cosmetic leak.

    That key was stripped BY NAME, which enforced nothing: a test adding
    a second underscore key watched it sail into the broadcast. Stripping
    by prefix makes the convention true instead of merely documented, so
    the next internal key is safe by default rather than safe if someone
    remembers.
    """
    if not isinstance(message, dict):
        return message
    return {k: v for k, v in message.items() if not str(k).startswith("_")}


def room_for_channel(kind, channel_id):
    """`channel:{kind}:{id}` — used for broadcasting message/reaction/
    read events to all subscribers of one channel.

    `kind` is the integer ChannelKind (1=DM, 2=GM, 3=PM, 4=MDM). The
    name includes the kind so a single client browsing both a DM and
    a GM with the same numeric chat id (which won't happen with UUIDs
    but kept for parity with the legacy `dm-{id}` / `gm-{id}` naming)
    sees no ambiguity.
    """
    return f"channel:{kind}:{channel_id}"


def room_for_user(user_id):
    """`user:{user_id}` — used for cross-tab events like `read.advanced`."""
    return f"user:{user_id}"


def room_for_team(team_id):
    """`team:{team_id}` — used for team-wide events like presence."""
    return f"team:{team_id}"


# ---- Errors raised by the HTTP shim ---------------------------------------


class BackendError(Exception):
    """Raised by `_http.django_call` when the Django backend returns an
    error response. Caught by `with_ack` and surfaced as
    `err_ack("BACKEND_ERROR", ...)`.

    The legacy `http_request_with_token` swallows errors as `{"error":
    "..."}` return dicts, which handlers then mishandled as success. This
    exception type is the structural fix.

    `api_refusal` is set when the failure was an HTTP 403 or 404: True when its
    body is one genos-api writes to refuse a request, False when it is anything
    else (a proxy's or a hosting platform's answer). None for every other failure.
    """

    def __init__(self, message, api_refusal=None):
        super().__init__(message)
        self.api_refusal = api_refusal

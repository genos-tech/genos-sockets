"""`rebind_token`: a connection takes a renewed token without reconnecting (MIP-2781).

Every handler forwards the `Authorization` value of the handshake to the API. This event
replaces that value, after the same check a connect makes: the API resolves the new token's
user, and it must be the user this connection was verified as.

A token the API refuses, or one of another user, closes the connection. When the API cannot
be asked (timeout, 5xx) nothing changes and the client is told, so it can reconnect.
"""

from flask import request
from flask_socketio import disconnect

from socketio_events_v3._helpers import BackendError, logger
from socketio_events_v3._http import django_call, get
from utils import flood_limits

EVENT = "rebind_token"
MAX_TOKEN_CHARS = 8192
# Counts the rebinds of one connection, so a slow answer cannot undo a newer one.
LATEST = "genos.rebind_latest"


def register_token_rebind(socketio, namespace="/"):
    @socketio.on(EVENT, namespace=namespace)
    def handle_rebind_token(data=None):
        """Acks `{"ok": bool}`."""
        sid = request.sid
        if not flood_limits.allow_event(sid, namespace, EVENT):
            return {"ok": False}

        def refuse(reason):
            logger.warning(f"rebind_token refused sid={sid}: {reason}")
            disconnect()
            return {"ok": False}

        bound_user = flood_limits.bound_user(sid, namespace)
        if bound_user is None:
            return refuse("connection has no verified user")
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_CHARS:
            return refuse("no token")
        # The bare token, as the handshake sends it: some handlers add `Bearer` themselves.
        if not (token.isascii() and token.isprintable()) or " " in token:
            return refuse("not a token")
        if flood_limits.token_recently_refused(token):
            return refuse("token refused moments ago")
        ticket = request.environ[LATEST] = request.environ.get(LATEST, 0) + 1
        try:
            me = django_call(access_token=token, method=get, url="api/v2/user/me/")
        except BackendError as e:
            if not flood_limits.is_auth_refusal(e):
                logger.warning(f"rebind_token: could not check the token sid={sid} err={e}")
                return {"ok": False}
            flood_limits.remember_refused_token(token)
            return refuse("token not accepted")
        if str((me or {}).get("id") or "") != bound_user:
            return refuse("token of another user")

        if request.environ[LATEST] != ticket:
            return {"ok": True}  # a newer renewal is being applied
        # The environ is what `request.headers` reads for every later event. `/` and `/v3`
        # share it when they share a transport; both were verified as the same user.
        request.environ["HTTP_AUTHORIZATION"] = token
        return {"ok": True}

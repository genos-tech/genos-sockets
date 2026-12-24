"""What a handler does when genos-api refuses to answer an Inbox request (MIP-3461).

A request is answered once. An Approve or Reject from a card that is out of date gets a 409
(as does any other failure: `http_request_with_token` returns `{"error": ...}`, it does not
raise), and nothing may be built from that answer.
"""

from flask import request
from flask_socketio import emit


def is_refused(response, *required: str) -> bool:
    """Is this genos-api answer unusable: an error, or missing a field the handler reads?"""
    return (
        not isinstance(response, dict)
        or "error" in response
        or any(response.get(key) in (None, "") for key in required)
    )


def is_quiet(response) -> bool:
    """Take `_quiet` out of a genos-api answer: the new Inbox row is not shown live (MIP-3628).
    The sender is answered as ever."""
    return response.pop("_quiet", False) is True


def answered_here(response) -> bool:
    """Did this call answer the request? genos-api says `answeredNow: false` when the request
    was answered before, and the requester is then not told (again)."""
    return response.get("answeredNow") is not False


def tell_refused(item_id, message: str) -> None:
    """Tell the sender's client, and have their app read its Inbox again.

    The card that was clicked is stale, so `inbox.changed` (to the member's `/v3` user room, the
    nudge genos-api sends itself) makes the app fetch the request's real state. The user id in
    the query string is the token's own: `connect` refuses any other.
    """
    emit("request_error", {"message": message, "itemId": item_id})
    user_id = request.args.get("userId")
    if user_id:
        emit(
            "inbox.changed",
            {"teamId": request.args.get("teamId")},
            to=f"user:{user_id}",
            namespace="/v3",
        )

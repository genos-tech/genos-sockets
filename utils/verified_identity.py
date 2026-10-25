"""Who is on the other end of a socket, as the TOKEN says (MIP-732).

The frontend used to put `userName`, `userEmail` and `teamName` in the connect
URL, and the handlers copied them into inbox items and join requests that other
people read. A client can write anything there. `userId` and `teamId` are held
to the token at connect, but a name and an email are not part of what that
check compares, so a valid token with `userName=<someone else>` produced a card
that showed another person's name as the requester.

So the name and the email are asked of genos-api with the same token the
handler already holds (`user/me/`, which answers for the token's own user), and
the URL is never read for them.

**Not `cached_get`.** Its cache key leaves the token out on purpose, so two
callers asking for `user/me/` would be served the same answer: one person's
identity attached to another's event. This goes through the uncached helper.
The events that need it (join and approve requests, mentions) are rare, so the
extra call per event costs nothing that matters.

**Fail closed.** A failed lookup returns `None` and the caller decides. It must
not fall back to the URL, which would reopen the spoof whenever genos-api
hiccups.
"""

from __future__ import annotations

from dataclasses import dataclass

from django_request_handlers.main_handler import http_request_with_token, methodType


@dataclass(frozen=True)
class VerifiedUser:
    user_id: str
    name: str
    email: str


def resolve_verified_user(access_token: str | None) -> VerifiedUser | None:
    """The token's own user, or `None` if it cannot be established."""
    if not access_token:
        return None
    me = http_request_with_token(
        access_token=access_token,
        method=methodType.GET,
        url="user/me/",
    )
    # `http_request_with_token` never raises: a 401 or a transport failure comes
    # back as {"error": ...}. Anything that is not a dict carrying an id is a
    # failure.
    if not isinstance(me, dict) or me.get("error") or not me.get("id"):
        return None
    return VerifiedUser(
        user_id=str(me["id"]),
        name=str(me.get("username") or ""),
        email=str(me.get("email") or ""),
    )


def resolve_team_name(access_token: str | None, user_id: str, team_id: str | None) -> str | None:
    """The name of `team_id`, only if the token's user belongs to it.

    `getMyTeams` answers for the token's own user, so a team that is not in the
    list is one the caller is not in, and has no name to show. Asked with the
    verified `user_id`, never a claimed one. Not cached, for the reason above.
    """
    if not access_token or not user_id or not team_id:
        return None
    teams = http_request_with_token(
        access_token=access_token,
        method=methodType.GET,
        url="team/getMyTeams/",
        queries={"user_id": user_id},
    )
    if not isinstance(teams, list):
        return None
    for team in teams:
        if isinstance(team, dict) and str(team.get("teamId")) == str(team_id):
            return str(team.get("teamName") or "") or None
    return None

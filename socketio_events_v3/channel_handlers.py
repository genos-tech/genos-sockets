"""
Channel + membership mutation events:
  channel.create       — create a DM/GM/MDM, broadcast channel.created.
  channel.update       — edit title/avatar/visibility, broadcast channel.updated.
  channel.member.add   — add member(s), broadcast channel.member_added.
  channel.join         — self-join a public GM, broadcast channel.member_added.
  channel.member.remove— remove a member, broadcast channel.member_removed.

The defining concern for these events vs message-level ones: the
*newly affected user* may not be in the channel room yet. A
broadcast to `channel:{kind}:{id}` would never reach them. So the
fanout strategy is per-event:

  channel.create:
    - All members are new to this channel. Broadcast to each member's
      `user:{user_id}` room (so every active session of that user
      receives `channel.created` and can subscribe to the channel
      room). Skip the channel room itself — nobody is in it yet.

  channel.member.add:
    - Existing members already see the channel — broadcast
      `channel.member_added` to `channel:{kind}:{id}` so they update
      their member list.
    - Each newly added user gets `channel.created`-equivalent
      notification on their `user:{user_id}` room so their FE can
      pull the channel into its list and subscribe.

  channel.member.remove:
    - Existing members get `channel.member_removed` to update lists.
    - The removed user gets a separate `channel.member_removed` on
      their `user:{user_id}` room so their FE can drop the channel
      and stop expecting events. (After they reconnect, they won't
      auto-join the room since they're no longer in the membership
      list.)
"""

from flask import request
from flask_socketio import emit, join_room

from socketio_events_v3._helpers import (
    BackendError,
    ensure_correlation_id,
    err_ack,
    logger,
    ok_ack,
    room_for_channel,
    room_for_user,
    with_ack,
)
from socketio_events_v3._http import (
    RELAY_HEADER,
    RELAY_VALUE,
    delete,
    django_call,
    get,
    patch,
    post,
)
from utils.room_retry import fetch_current, removal_count


def _join_own_channel(access_token, channel, removals_before):
    """Put this session in the room of a channel it just created or joined.

    If a removal was applied since the request was sent, the API is asked first.
    """
    if removal_count() != removals_before:
        try:
            current = fetch_current(
                lambda: django_call(
                    access_token=access_token,
                    method=get,
                    url=f"api/v3/channels/{channel['id']}/",
                )
            )
        except BackendError as e:
            current = None
            logger.info(f"v3 channel room not joined channel={channel['id']} reason={e}")
        if current is None:
            return
    join_room(room_for_channel(channel["kind"], channel["id"]))


def register_channel_events(socketio, namespace):
    @socketio.on("channel.create", namespace=namespace)
    @with_ack("channel.create")
    def handle_channel_create(payload):
        """POST /api/v3/channels/ proxy.

        Payload (passes straight through to REST):
            {
              kind: 1|2|4,
              team_id: <uuid>,
              # DM-only:
              other_user_id?: <uuid>,
              # GM/MDM:
              title?: str,
              is_private?: bool,
              member_user_ids?: [<uuid>, ...],
              # GM-only, cross-team chat. `guest_team_ids` names connected
              # teams to offer the channel to; each accepts once and then
              # admits its own people. Both are forwarded untouched —
              # authorization lives entirely in Django, so this handler
              # needs no notion of grants.
              is_external?: bool,
              guest_team_ids?: [<uuid>, ...],
              correlation_id?: str,
            }

        On success, broadcasts `channel.created` to every member's
        `user:{user_id}` room (NOT the channel room — nobody is in it
        yet). The creator's own session also auto-joins the new
        channel's room so subsequent message events reach them
        without an extra subscribe roundtrip.
        """
        corr = ensure_correlation_id(payload)
        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        body = {k: v for k, v in (payload or {}).items() if k != "correlation_id"}
        removals_before = removal_count()
        result = django_call(
            access_token=access_token,
            method=post,
            url="api/v3/channels/",
            data=body,
            # This handler announces the new chat itself (`channel.created`, below), so say so:
            # genos-api announces a chat made by any OTHER caller (MIP-1719) and must not
            # announce this one a second time.
            extra_headers={RELAY_HEADER: RELAY_VALUE},
        )
        channel = result.get("channel") if isinstance(result, dict) else None
        if not channel:
            return err_ack(
                "BACKEND_ERROR",
                "Channel create returned unexpected shape.",
                correlation_id=corr,
            )

        # Fetch the member list so we know which users to notify.
        # GET /channels/{id}/ returns both channel + members.
        detail = django_call(
            access_token=access_token,
            method=get,
            url=f"api/v3/channels/{channel['id']}/",
        )
        members = detail.get("members", []) if isinstance(detail, dict) else []
        only_to = result.get("_only_to")
        if only_to is not None:
            members = [m for m in members if m["userId"] in only_to]

        notification = {**channel, "correlation_id": corr}
        for m in members:
            emit(
                "channel.created",
                notification,
                to=room_for_user(m["userId"]),
                namespace=namespace,
            )

        # The creator's session is now in `user:{creator}` already (from
        # connect-time auto-join), so they already received the broadcast.
        # Additionally auto-join the new channel room so subsequent
        # message events reach this session without a subscribe roundtrip.
        _join_own_channel(access_token, channel, removals_before)

        logger.info(
            f"v3 channel.create ok user={request.args.get('userId')} "
            f"channel={channel['id']} kind={channel['kind']} "
            f"members_notified={len(members)} corr={corr}"
        )
        return ok_ack(data=channel, correlation_id=corr)

    @socketio.on("channel.update", namespace=namespace)
    @with_ack("channel.update")
    def handle_channel_update(payload):
        """PATCH /api/v3/channels/{id}/ proxy.

        Payload: {channel_id, channel_kind, title?, description?, profile_image_url?,
                  is_private?, owner_user_id?, correlation_id?}.

        `channel_kind` is passed by the client (cheaper than a follow-up
        GET to derive the room name). The Django view enforces owner-only
        auth + per-kind rules (DM/PM rejected). `owner_user_id` triggers
        an ownership transfer to the named member; see
        `ChannelDetailView.patch` for the atomicity guarantees. On
        success, broadcasts `channel.updated` to the channel room so
        every member's FE refreshes title/avatar/owner live.
        """
        corr = ensure_correlation_id(payload)
        channel_id = payload.get("channel_id")
        channel_kind = payload.get("channel_kind")
        if not channel_id or channel_kind is None:
            return err_ack(
                "VALIDATION_FAILED",
                "channel_id and channel_kind are required.",
                correlation_id=corr,
            )

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        # Forward only the whitelisted fields to Django — defense against
        # a misbehaving client trying to set arbitrary attrs.
        patch_body = {}
        for k in (
            "title",
            "description",
            "profile_image_url",
            "is_private",
            "is_hidden",
            "owner_user_id",
        ):
            if k in payload:
                patch_body[k] = payload[k]

        result = django_call(
            access_token=access_token,
            method=patch,
            url=f"api/v3/channels/{channel_id}/",
            data=patch_body,
        )
        channel = result.get("channel") if isinstance(result, dict) else None
        if not channel:
            return err_ack(
                "BACKEND_ERROR",
                "Channel update returned unexpected shape.",
                correlation_id=corr,
            )

        emit(
            "channel.updated",
            {**channel, "correlation_id": corr},
            to=room_for_channel(channel_kind, channel_id),
            namespace=namespace,
        )

        logger.info(
            f"v3 channel.update ok user={request.args.get('userId')} "
            f"channel={channel_id} corr={corr}"
        )
        return ok_ack(data=channel, correlation_id=corr)

    @socketio.on("channel.member.add", namespace=namespace)
    @with_ack("channel.member.add")
    def handle_channel_member_add(payload):
        """POST /api/v3/channels/{id}/members/ proxy.

        Payload: {channel_id, user_ids: [<uuid>,...], correlation_id?}.

        Existing members get `channel.member_added` on the channel
        room (live member-list refresh). Each newly added user gets
        `channel.created` on their `user:{user_id}` room so their FE
        can pull the channel in.
        """
        corr = ensure_correlation_id(payload)
        access_token = request.headers.get("Authorization")
        channel_id = payload.get("channel_id")
        user_ids = payload.get("user_ids") or []

        if not channel_id or not isinstance(user_ids, list) or not user_ids:
            return err_ack(
                "VALIDATION_FAILED",
                "channel_id and a non-empty user_ids list are required.",
                correlation_id=corr,
            )
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        # Proxy to REST.
        result = django_call(
            access_token=access_token,
            method=post,
            url=f"api/v3/channels/{channel_id}/members/",
            data={"user_ids": user_ids},
            # This handler announces each added person itself (`channel.created`, below), so
            # say so: genos-api announces an add made by any OTHER caller (MIP-1722) and must
            # not announce this one a second time.
            extra_headers={RELAY_HEADER: RELAY_VALUE},
        )
        added = result.get("members", []) if isinstance(result, dict) else []

        # Fetch channel detail to figure out the kind (for room name).
        # `channel.member_added` on the channel room is for the existing
        # members; the channel.created fanout to new users needs the
        # channel payload.
        detail = django_call(
            access_token=access_token,
            method=get,
            url=f"api/v3/channels/{channel_id}/",
        )
        channel = detail.get("channel") if isinstance(detail, dict) else None
        if not channel:
            return err_ack(
                "BACKEND_ERROR",
                "Could not fetch channel detail after member add.",
                correlation_id=corr,
            )
        kind = channel["kind"]

        # Existing members: live roster refresh.
        for member in added:
            emit(
                "channel.member_added",
                {
                    "channelId": channel_id,
                    "channelKind": kind,
                    "member": member,
                    "correlation_id": corr,
                },
                to=room_for_channel(kind, channel_id),
                namespace=namespace,
            )

        # New members: the channel to their user room so their FE adds it to
        # its list. The detail was read as the person who adds: what is the
        # latest message, and how many are unread, each new member asks for
        # themselves (the FE reads the list again when there is none).
        for member in added:
            emit(
                "channel.created",
                {**channel, "latestMessage": None, "unreadCount": 0, "correlation_id": corr},
                to=room_for_user(member["userId"]),
                namespace=namespace,
            )

        logger.info(
            f"v3 channel.member.add ok user={request.args.get('userId')} "
            f"channel={channel_id} added={len(added)} corr={corr}"
        )
        return ok_ack(data={"members": added}, correlation_id=corr)

    @socketio.on("channel.join", namespace=namespace)
    @with_ack("channel.join")
    def handle_channel_join(payload):
        """POST /api/v3/channels/{id}/join/ proxy — self-join a public GM.

        Payload: {channel_id, correlation_id?}.

        Unlike `channel.member.add` (the requester adds *others*, and must
        already be a member), this is the "click an open group you're not
        in yet" path from chat-search: the requester adds *themselves* to
        a public GM. The Django view enforces the rules (team-member only,
        GM only, public only). On success:
          - existing members get `channel.member_added` on the channel
            room (live roster refresh),
          - the joiner's other sessions get `channel.created` on their
            `user:{id}` room so every tab pulls the channel into its list,
          - this session auto-joins the channel room so subsequent message
            events reach it without a separate subscribe roundtrip
            (mirrors channel.create's creator auto-join).
        """
        corr = ensure_correlation_id(payload)
        access_token = request.headers.get("Authorization")
        channel_id = payload.get("channel_id")

        if not channel_id:
            return err_ack(
                "VALIDATION_FAILED",
                "channel_id is required.",
                correlation_id=corr,
            )
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        removals_before = removal_count()
        result = django_call(
            access_token=access_token,
            method=post,
            url=f"api/v3/channels/{channel_id}/join/",
            data={},
            # This handler announces the joiner's tabs itself (`channel.created`, below): see
            # `channel.member.add` and MIP-1722.
            extra_headers={RELAY_HEADER: RELAY_VALUE},
        )
        channel = result.get("channel") if isinstance(result, dict) else None
        member = result.get("member") if isinstance(result, dict) else None
        if not channel or not member:
            return err_ack(
                "BACKEND_ERROR",
                "Channel join returned unexpected shape.",
                correlation_id=corr,
            )
        kind = channel["kind"]

        # Existing members: live roster refresh. The joiner isn't in the
        # channel room yet (we `join_room` below), so this reaches only the
        # already-present members — the joiner learns of the channel via
        # the `channel.created` emit instead.
        emit(
            "channel.member_added",
            {
                "channelId": channel["id"],
                "channelKind": kind,
                "member": member,
                "correlation_id": corr,
            },
            to=room_for_channel(kind, channel["id"]),
            namespace=namespace,
        )

        # The joiner's sessions (every tab): pull the channel into the list.
        emit(
            "channel.created",
            {**channel, "correlation_id": corr},
            to=room_for_user(member["userId"]),
            namespace=namespace,
        )

        # This session: join the channel room so messages flow immediately.
        _join_own_channel(access_token, channel, removals_before)

        logger.info(
            f"v3 channel.join ok user={request.args.get('userId')} "
            f"channel={channel['id']} kind={kind} corr={corr}"
        )
        return ok_ack(data={"channel": channel, "member": member}, correlation_id=corr)

    @socketio.on("channel.member.remove", namespace=namespace)
    @with_ack("channel.member.remove")
    def handle_channel_member_remove(payload):
        """DELETE /api/v3/channels/{id}/members/{user_id}/ proxy.

        Payload: {channel_id, channel_kind, user_id, correlation_id?}.

        `channel_kind` is passed by the client (it knows the context)
        so we don't need a follow-up GET to derive the room name.

        Broadcasts:
          - `channel.member_removed` to the channel room (existing
            members see roster shrink).
          - `channel.member_removed` to the removed user's user room
            (their FE drops the channel from its list).
        """
        corr = ensure_correlation_id(payload)
        access_token = request.headers.get("Authorization")
        channel_id = payload.get("channel_id")
        channel_kind = payload.get("channel_kind")
        user_id = payload.get("user_id")

        if not channel_id or channel_kind is None or not user_id:
            return err_ack(
                "VALIDATION_FAILED",
                "channel_id, channel_kind, and user_id are required.",
                correlation_id=corr,
            )
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        django_call(
            access_token=access_token,
            method=delete,
            url=f"api/v3/channels/{channel_id}/members/{user_id}/",
        )

        removal_payload = {
            "channelId": channel_id,
            "channelKind": channel_kind,
            "userId": user_id,
            "correlation_id": corr,
        }
        # Existing-member view.
        emit(
            "channel.member_removed",
            removal_payload,
            to=room_for_channel(channel_kind, channel_id),
            namespace=namespace,
        )
        # Removed user's own sessions.
        emit(
            "channel.member_removed",
            removal_payload,
            to=room_for_user(user_id),
            namespace=namespace,
        )

        logger.info(
            f"v3 channel.member.remove ok user={request.args.get('userId')} "
            f"channel={channel_id} removed_user={user_id} corr={corr}"
        )
        return ok_ack(correlation_id=corr)

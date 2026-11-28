"""
Message mutation events: send / edit / delete.

The common pattern: client emits → handler proxies to the matching v3
REST endpoint → on success, broadcasts the canonical event to
`channel:{kind}:{channel_id}` so every subscriber (including the sender)
gets the same payload the REST endpoint would have returned.

Broadcasts always echo back the originating `correlation_id` so the
FE can match server-confirmed events to its pending-mutation map and
collapse optimistic UI rows.

Errors: validation failures return `err_ack("VALIDATION_FAILED")`;
Django errors propagate as `BackendError → err_ack("BACKEND_ERROR")`
via the `with_ack` decorator. The broadcast is skipped on any error
so half-written state never reaches subscribers.
"""

from flask import request
from flask_socketio import emit

from socketio_events_v3._helpers import (
    BackendError,
    ensure_correlation_id,
    err_ack,
    logger,
    ok_ack,
    public_fields,
    room_for_channel,
    with_ack,
)
from socketio_events_v3._http import delete, django_call, get, patch, post


def register_message_events(socketio, namespace):
    @socketio.on("message.send", namespace=namespace)
    @with_ack("message.send")
    def handle_message_send(payload):
        corr = ensure_correlation_id(payload)
        channel_id = payload.get("channel_id")
        body = payload.get("body")
        body_text = payload.get("body_text") or ""
        parent_id = payload.get("parent_id") or None
        metadata = payload.get("metadata") or {}

        if not channel_id:
            return err_ack(
                "VALIDATION_FAILED",
                "channel_id is required.",
                correlation_id=corr,
            )
        if body is None or not isinstance(body, list):
            return err_ack(
                "VALIDATION_FAILED",
                "body must be a non-empty list of blocks.",
                correlation_id=corr,
            )

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        data = {
            "body": body,
            "body_text": body_text,
            "parent_id": parent_id,
            "metadata": metadata,
            # Forward the correlation_id so Django can dedup a
            # re-emitted send (reconnect flush after a lost ack) to
            # the existing row instead of creating a duplicate.
            "correlation_id": corr,
        }
        # "Also send to <chat>" on a thread reply (MIP-2486). Only `true` is passed on; Django
        # refuses it where it cannot apply.
        if payload.get("also_in_channel") is True:
            data["also_in_channel"] = True

        # Proxy to Django. Any error (4xx/5xx/network) raises BackendError
        # which `with_ack` converts to err_ack — the broadcast below is
        # only reached on success.
        message = django_call(
            access_token=access_token,
            method=post,
            url=f"api/v3/channels/{channel_id}/messages/",
            data=data,
        )

        # Strip the internal `_v3_activities` payload before the broadcast
        # — it's only meant for the Django→Flask hop. The activities are
        # then routed to each recipient's `user:{id}` room as
        # `activity.created` events; the per-channel `message.created`
        # broadcast stays activity-free so non-recipients don't see them.
        activities = message.pop("_v3_activities", []) or []
        # Everything else with a leading underscore goes too — see
        # `public_fields`. The named pop above stays because this handler
        # needs the value; the sweep is what makes the convention hold
        # for keys nobody remembered to pop.
        message = public_fields(message)

        # Broadcast `message.created` to every member of the channel.
        # The sender's own session is in the room too — the FE de-dupes
        # the broadcast against its pending-send map via correlation_id
        # so the optimistic message gets replaced (not duplicated) by
        # the server-confirmed copy.
        kind = message.get("channelKind")
        broadcast_payload = {
            **message,
            "correlation_id": corr,
        }
        emit(
            "message.created",
            broadcast_payload,
            to=room_for_channel(kind, channel_id),
            namespace=namespace,
        )

        # Per-recipient activity broadcast. Each `Activity` carries its
        # `recipientUserId`; we emit one `activity.created` event into
        # that user's `user:{id}` room so their sidebar updates without
        # the user having to reload the activity history endpoint.
        for activity in activities:
            recipient_id = activity.get("recipientUserId")
            if not recipient_id:
                continue
            logger.info(
                f"v3 message.send → broadcasting activity.created to user:{recipient_id} "
                f"activity_id={activity.get('id')} corr={corr}"
            )
            emit(
                "activity.created",
                {**activity, "correlation_id": corr},
                to=f"user:{recipient_id}",
                namespace=namespace,
            )

        # If this was a thread reply, the Django write atomically bumped
        # the parent's `reply_count`. Without a corresponding broadcast,
        # every OTHER viewer of the parent's channel keeps showing the
        # stale count until their next `?since=` delta sync. Emit a NARROW
        # `message.reply_count_changed` delta (id + count) so the chip
        # refreshes live. We deliberately do NOT re-broadcast the full
        # parent row via `message.updated`: that carried the parent's
        # (possibly stale) body and, applied by the FE's whole-object
        # upsert, clobbered a concurrent edit to that parent — last-write-
        # wins with no guard (and the reply bump touches ts_updated_at, so
        # a timestamp guard would invert the bug). Failures here are non-
        # fatal — the reply itself broadcast above, and the count gap
        # closes on the next sync.
        if parent_id:
            try:
                parent = django_call(
                    access_token=access_token,
                    method=get,
                    url=f"api/v3/messages/{parent_id}/",
                )
                if parent:
                    emit(
                        "message.reply_count_changed",
                        {
                            "id": parent_id,
                            "channelId": parent.get("channelId"),
                            "channelKind": parent.get("channelKind"),
                            "replyCount": parent.get("replyCount"),
                            "correlation_id": corr,
                        },
                        to=room_for_channel(kind, channel_id),
                        namespace=namespace,
                    )
            except BackendError as e:
                logger.warning(
                    f"v3 message.send parent reply-count broadcast failed "
                    f"parent={parent_id} corr={corr} err={e}"
                )

        logger.info(
            f"v3 message.send ok user={request.args.get('userId')} "
            f"channel={channel_id} msg={message.get('id')} corr={corr}"
        )
        return ok_ack(data=message, correlation_id=corr)

    @socketio.on("message.edit", namespace=namespace)
    @with_ack("message.edit")
    def handle_message_edit(payload):
        """Edit a message body. Proxies to `PATCH /api/v3/messages/{id}/`
        and broadcasts `message.updated` to the channel room.

        Payload: {message_id, body, body_text?, correlation_id}.

        Authorization (sender-only) is enforced by Django; a non-sender
        gets a 403 from the REST endpoint, which surfaces as
        `err_ack("BACKEND_ERROR", "403: ...")` via `with_ack`.
        """
        corr = ensure_correlation_id(payload)
        message_id = payload.get("message_id")
        body = payload.get("body")
        body_text = payload.get("body_text") or ""

        if not message_id:
            return err_ack(
                "VALIDATION_FAILED",
                "message_id is required.",
                correlation_id=corr,
            )
        if body is None or not isinstance(body, list):
            return err_ack(
                "VALIDATION_FAILED",
                "body must be a non-empty list of blocks.",
                correlation_id=corr,
            )

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        updated = django_call(
            access_token=access_token,
            method=patch,
            url=f"api/v3/messages/{message_id}/",
            data={"body": body, "body_text": body_text},
        )

        kind = updated.get("channelKind")
        cid = updated.get("channelId")
        emit(
            "message.updated",
            {**updated, "correlation_id": corr},
            to=room_for_channel(kind, cid),
            namespace=namespace,
        )

        logger.info(
            f"v3 message.edit ok user={request.args.get('userId')} "
            f"msg={message_id} corr={corr}"
        )
        return ok_ack(data=updated, correlation_id=corr)

    @socketio.on("task_card.updated", namespace=namespace)
    @with_ack("task_card.updated")
    def handle_task_card_updated(payload):
        """Rewrite a task's PM "card" header message after the task's
        metadata changed, and broadcast `message.updated` so every PM
        viewer's card refreshes live.

        Proxies to `PATCH /api/v3/tasks/{task_id}/card-message/` (keyed by
        task_id, not message_id, so it works even when the editor's client
        doesn't have the PM channel loaded). The card body is built
        client-side, so `body` rides in on the payload.

        Payload: {task_id, body, body_text?, metadata?, correlation_id}.

        Restores the pre-v3 `socket.emit("message", {methodType:"PUT"})`
        card-sync whose legacy handler was dropped in the v3 migration.
        Authorization (PM-channel membership) is enforced by Django.
        """
        corr = ensure_correlation_id(payload)
        task_id = payload.get("task_id")
        body = payload.get("body")
        body_text = payload.get("body_text") or ""
        metadata = payload.get("metadata") or {}

        if task_id is None:
            return err_ack(
                "VALIDATION_FAILED",
                "task_id is required.",
                correlation_id=corr,
            )
        if body is None or not isinstance(body, list):
            return err_ack(
                "VALIDATION_FAILED",
                "body must be a non-empty list of blocks.",
                correlation_id=corr,
            )

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        updated = django_call(
            access_token=access_token,
            method=patch,
            url=f"api/v3/tasks/{task_id}/card-message/",
            data={"body": body, "body_text": body_text, "metadata": metadata},
        )

        # No linked PM card message (task predates the feature, sub-task,
        # or no PM channel): Django returns `{"updated": false}` with no
        # `id`. Nothing to broadcast — ack ok so the client doesn't toast
        # a spurious error.
        if not updated or not updated.get("id"):
            return ok_ack(data=None, correlation_id=corr)

        kind = updated.get("channelKind")
        cid = updated.get("channelId")
        emit(
            "message.updated",
            {**updated, "correlation_id": corr},
            to=room_for_channel(kind, cid),
            namespace=namespace,
        )

        logger.info(
            f"v3 task_card.updated ok user={request.args.get('userId')} "
            f"task={task_id} msg={updated.get('id')} corr={corr}"
        )
        return ok_ack(data=updated, correlation_id=corr)

    @socketio.on("message.delete", namespace=namespace)
    @with_ack("message.delete")
    def handle_message_delete(payload):
        """Soft-delete a message. Proxies to `DELETE /api/v3/messages/{id}/`
        and broadcasts `message.deleted` to the channel room.

        Payload: {message_id, channel_id, channel_kind, parent_id?, correlation_id}.

        `channel_id` and `channel_kind` are passed by the client because
        Django returns 204 No Content on success — we have no payload to
        derive the room name from. The FE already knows the channel
        context since it's deleting a message that's on screen.

        `parent_id` is optional and ONLY set when the message being
        deleted is a thread reply. When present, after the deletion
        succeeds (which atomically decrements `parent.reply_count` on
        the Django side), we fetch the fresh parent and broadcast
        `message.updated` so other viewers' reply-count chips update
        live instead of waiting for the next delta sync. Symmetric to
        the send-path handling above.

        Authorization (sender or owner) is enforced by Django.
        """
        corr = ensure_correlation_id(payload)
        message_id = payload.get("message_id")
        channel_id = payload.get("channel_id")
        channel_kind = payload.get("channel_kind")
        parent_id = payload.get("parent_id")  # optional, thread reply only

        if not message_id or not channel_id or channel_kind is None:
            return err_ack(
                "VALIDATION_FAILED",
                "message_id, channel_id, and channel_kind are required.",
                correlation_id=corr,
            )

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        django_call(
            access_token=access_token,
            method=delete,
            url=f"api/v3/messages/{message_id}/",
        )

        emit(
            "message.deleted",
            {
                "id": message_id,
                "channelId": channel_id,
                "channelKind": channel_kind,
                "correlation_id": corr,
            },
            to=room_for_channel(channel_kind, channel_id),
            namespace=namespace,
        )

        # Live-update the parent's reply_count chip if this was a thread
        # reply. Narrow `message.reply_count_changed` delta — NOT a full
        # `message.updated` re-broadcast of the parent row (see the
        # send-path note: the full row carried a stale body and clobbered
        # concurrent edits). Failures here are non-fatal — the
        # message.deleted broadcast above already landed, and the count
        # gap closes on the next delta sync.
        if parent_id:
            try:
                parent = django_call(
                    access_token=access_token,
                    method=get,
                    url=f"api/v3/messages/{parent_id}/",
                )
                if parent:
                    emit(
                        "message.reply_count_changed",
                        {
                            "id": parent_id,
                            "channelId": parent.get("channelId"),
                            "channelKind": parent.get("channelKind"),
                            "replyCount": parent.get("replyCount"),
                            "correlation_id": corr,
                        },
                        to=room_for_channel(channel_kind, channel_id),
                        namespace=namespace,
                    )
            except BackendError as e:
                logger.warning(
                    f"v3 message.delete parent reply-count broadcast failed "
                    f"parent={parent_id} corr={corr} err={e}"
                )

        logger.info(
            f"v3 message.delete ok user={request.args.get('userId')} "
            f"msg={message_id} corr={corr}"
        )
        return ok_ack(correlation_id=corr)

"""Shared @mention activity emitter (v3).

Two surfaces converge here:
- Task-body mentions (`task_body_mention_handlers.py`, chat_type=5)
- Note mentions (`note_mention_handlers.py`, chat_type=6/7/8)

Both now persist to the v3 `Activity` model via
`POST /api/v3/activities/surface/` (the legacy
`PUT /api/v2/chat/activity/` ActivityFact endpoint was deleted in the v3
migration, which is why these mentions stopped producing any activity or
notification), and broadcast `activity.created` to each newly-mentioned
user's `user:{id}` room **on the /v3 namespace** — the exact room + event
the v3 frontend activity feed listens on (`socketRouter` →
`v3:activity:created`).

Delta semantics: `newly_mentioned_user_ids` get a row + a live event;
`removed_user_ids` have their row deleted server-side (so clearing a
mention from a body removes the recipient's feed entry). The v3 endpoint
keys rows on (surface, entity, recipient) so repeated body edits stay
idempotent.
"""

from flask_socketio import emit

from socketio_events_v3._http import django_call, post
from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()

# The v3 socket namespace the frontend activity feed is connected to.
V3_NAMESPACE = "/v3"

# note_type (1/2/3) ⇆ surface chat_type (6/7/8).
_NOTE_CHAT_TYPE_TO_NOTE_TYPE = {6: 1, 7: 2, 8: 3}


def _surface_entity_key(chat_type, chat_id, task_id):
    """Stable per-entity key the v3 endpoint uses to derive the
    deterministic Activity PK (so re-saves don't duplicate rows)."""
    if chat_type == 5:  # task body — keyed on the task
        key_id = task_id if task_id is not None else chat_id
        return f"task:{int(key_id)}"
    note_type = _NOTE_CHAT_TYPE_TO_NOTE_TYPE.get(chat_type)
    return f"note:{note_type}:{int(chat_id)}"


def _comment_entity_key(comment_id):
    """Per-comment entity key for @mentions left inside an inline comment.

    A comment mention rides the SAME `surface_type` as the body it hangs
    off (so it routes / deep-links to that task or note identically), but
    its rows must be keyed on the comment — not the body — so each
    comment's mentions dedupe independently and editing one comment can't
    delete another comment's (or the body's) mention rows. Distinct
    `comment:` prefix guarantees no collision with `task:` / `note:` body
    keys under the shared `surface_activity_id` uuid5."""
    return f"comment:{comment_id}"


def _comment_participant_entity_key(comment_id):
    """Per-comment entity key for the general-comment participant fan-out
    (owner + stakeholders notified of a comment even without an @-mention).

    Distinct `comment-participant:` prefix so its deterministic PK never
    collides with the same comment's mention rows (`comment:{id}`): a user
    who is both @-mentioned and a stakeholder could otherwise map to the
    same key. Different prefixes keep the two independent — the mention row
    (more specific) and the participant row are separate concerns, and
    Django excludes @-mentioned users from the participant set anyway."""
    return f"comment-participant:{comment_id}"


def _build_meta(
    *,
    chat_type,
    chat_id,
    chat_name,
    first_line_content,
    ts_mentioned_at,
    task_id,
    project_id,
    display_id,
    parent_chat_type=None,
    parent_chat_id=None,
    parent_thread_id=None,
    is_comment=False,
):
    """Routing/render fields the FE activity adapter reads off `meta`
    (it has no backing Message for these surfaces)."""
    meta = {"firstLineContent": first_line_content, "tsSent": ts_mentioned_at}
    # Marks a mention that was left inside an inline comment (vs the body).
    # Rides the host surface_type so FE routing/deep-linking is identical;
    # this flag only distinguishes the web-push wording ("in a comment").
    if is_comment:
        meta["isComment"] = True
    if chat_type == 5:  # task body
        if task_id is not None:
            meta["taskId"] = int(task_id)
        # `project_id` may be absent for a comment on the task body (that
        # editor only knows the task id); Django backfills it + the display
        # id from the task FK. `chat_id` mirrors project id on the body
        # path, so fall back to it only when it's a real project id.
        if project_id is not None:
            meta["projectId"] = int(project_id)
        elif not is_comment and chat_id is not None:
            meta["projectId"] = int(chat_id)
        if chat_name:
            meta["projectName"] = chat_name
        if display_id:
            meta["displayId"] = display_id
    else:  # 6/7/8 notes — chat_id IS the note id
        meta["noteId"] = int(chat_id)
        meta["noteType"] = _NOTE_CHAT_TYPE_TO_NOTE_TYPE.get(chat_type)
        meta["noteTitle"] = chat_name
        if task_id is not None:
            meta["taskId"] = int(task_id)
        if project_id is not None:
            meta["projectId"] = int(project_id)
        if display_id:
            meta["displayId"] = display_id
        # Chat notes (surface 8) live inside a chat — carry the parent
        # chat's routing so a clicked notification can deep-link to the
        # note. Both `chatId` and `threadId` are opaque (legacy numeric id
        # or v3 UUID) so they're stored as-is, NOT coerced — int() on a
        # thread-root UUID would raise and drop the whole block. The FE
        # reads meta.chatType/chatId/threadId and falls back to the notes
        # surface when absent.
        if chat_type == 8 and parent_chat_type is not None and parent_chat_id is not None:
            meta["chatType"] = int(parent_chat_type)
            meta["chatId"] = parent_chat_id
            meta["threadId"] = parent_thread_id if parent_thread_id is not None else 0
    return meta


def emit_mention_activity(
    *,
    access_token,
    team_id,
    sender_user_id,
    chat_type,
    chat_id,
    chat_name,
    activity_id,
    message_unique_key,
    first_line_content,
    ts_mentioned_at,
    newly_mentioned_user_ids,
    all_mentioned_user_ids,
    # NEW: recipients whose mention was removed in this edit — their row
    # is deleted. Older callers that don't pass it just won't prune.
    removed_user_ids=None,
    # Optional, only set for task-body + task-note activities.
    task_id=None,
    project_id=None,
    project_name=None,
    display_id=None,
    # Optional, only set for chat-note (surface 8) activities — the parent
    # chat the note belongs to, for notification deep-linking.
    parent_chat_type=None,
    parent_chat_id=None,
    parent_thread_id=None,
    # Optional — set when the mention was left inside an inline COMMENT
    # rather than the body. The activity still rides the host `chat_type`
    # (5/6/7/8) so it routes identically, but its rows are keyed on the
    # comment (via `comment_id`) so each comment dedupes independently, and
    # `is_comment` tags the row for the "in a comment" push wording.
    comment_id=None,
    # Ignored. Callers used to pass the name read from the connect URL (MIP-732);
    # nothing here ever used it, and accepting it keeps an older caller from
    # failing with a TypeError.
    sender_user_name=None,
):
    """Persist surface @mention activities to v3 and broadcast them live.

    `activity_id` / `message_unique_key` / `sender_user_*` /
    `all_mentioned_user_ids` are retained in the signature for caller
    compatibility but are no longer needed: the v3 endpoint derives the
    actor from the authenticated token and keys rows per-recipient, so
    the create/delete is driven purely by the `newly` / `removed` deltas.
    """
    newly = [str(u) for u in (newly_mentioned_user_ids or []) if u]
    removed = [str(u) for u in (removed_user_ids or []) if u]
    if not newly and not removed:
        return

    is_comment = comment_id is not None
    meta = _build_meta(
        chat_type=chat_type,
        chat_id=chat_id,
        chat_name=chat_name,
        first_line_content=first_line_content,
        ts_mentioned_at=ts_mentioned_at,
        task_id=task_id,
        project_id=project_id,
        display_id=display_id,
        parent_chat_type=parent_chat_type,
        parent_chat_id=parent_chat_id,
        parent_thread_id=parent_thread_id,
        is_comment=is_comment,
    )
    entity_key = (
        _comment_entity_key(comment_id)
        if is_comment
        else _surface_entity_key(chat_type, chat_id, task_id)
    )
    payload = {
        "surface_type": chat_type,
        "team_id": team_id,
        "entity_key": entity_key,
        "newly_mentioned_user_ids": newly,
        "removed_user_ids": removed,
        "meta": meta,
    }

    try:
        resp = django_call(access_token, post, "api/v3/activities/surface/", payload)
    except Exception as exc:  # BackendError / network — never crash the handler
        logger.warning("emit_mention_activity: v3 surface persist failed: %s", exc)
        return

    activities = (resp or {}).get("activities", []) if isinstance(resp, dict) else []
    # Live push to each newly-mentioned recipient. (Removals aren't
    # broadcast — the row is gone and the FE drops it on next feed load,
    # matching the legacy behaviour.)
    for activity in activities:
        recipient = activity.get("recipientUserId")
        if not recipient:
            continue
        logger.debug("activity.created → user:%s (surface=%s)", recipient, chat_type)
        emit("activity.created", activity, to=f"user:{recipient}", namespace=V3_NAMESPACE)


def emit_comment_activity(
    *,
    access_token,
    team_id,
    chat_type,
    chat_id,
    chat_name,
    comment_id,
    first_line_content,
    ts_mentioned_at,
    mentioned_user_ids,
    task_id=None,
    project_id=None,
    display_id=None,
    parent_chat_type=None,
    parent_chat_id=None,
    parent_thread_id=None,
):
    """Persist the general-comment participant fan-out and broadcast it live.

    The comment twin of `emit_mention_activity`, but for the "someone
    commented" case that has no explicit target list: the surface's owner +
    stakeholders are notified of a NEW comment even when it @-mentions no
    one. Recipients are resolved server-side by Django from the surface's
    authoritative id (`POST /api/v3/activities/surface-comment/`) — Flask
    only forwards the surface coordinates + the `mentioned_user_ids` to
    EXCLUDE (they get the more-specific mention row from
    `emit_mention_activity`).

    Fires on comment CREATE only (new thread / added comment), never on
    edit: a comment already announced its author's presence, and an edit
    that adds a stakeholder shouldn't re-page everyone.
    """
    meta = _build_meta(
        chat_type=chat_type,
        chat_id=chat_id,
        chat_name=chat_name,
        first_line_content=first_line_content,
        ts_mentioned_at=ts_mentioned_at,
        task_id=task_id,
        project_id=project_id,
        display_id=display_id,
        parent_chat_type=parent_chat_type,
        parent_chat_id=parent_chat_id,
        parent_thread_id=parent_thread_id,
        is_comment=True,
    )
    payload = {
        "surface_type": chat_type,
        "team_id": team_id,
        "entity_key": _comment_participant_entity_key(comment_id),
        "mentioned_user_ids": [str(u) for u in (mentioned_user_ids or []) if u],
        "meta": meta,
    }

    try:
        resp = django_call(access_token, post, "api/v3/activities/surface-comment/", payload)
    except Exception as exc:  # BackendError / network — never crash the handler
        logger.warning("emit_comment_activity: v3 surface-comment persist failed: %s", exc)
        return

    activities = (resp or {}).get("activities", []) if isinstance(resp, dict) else []
    for activity in activities:
        recipient = activity.get("recipientUserId")
        if not recipient:
            continue
        logger.debug("activity.created (comment) → user:%s (surface=%s)", recipient, chat_type)
        emit("activity.created", activity, to=f"user:{recipient}", namespace=V3_NAMESPACE)

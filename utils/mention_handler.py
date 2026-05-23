import sys

sys.path.append("..")

from django_request_handlers.main_handler import methodType, http_request_with_token


class extractMentions:
    """Walks a BlockNote document tree and collects two id sets:

      - `user_ids`  — direct @user mentions (`type == "mention"`)
      - `group_ids` — @group mentions (`type == "mentionGroup"`)

    Direct user mentions land as `MentionFact` rows immediately. Group
    mentions are expanded to their members via the Django resolve
    endpoint before being written, so the on-disk shape stays one row
    per user (no schema change). See `resolve_groups` below.
    """

    def __init__(self):
        self.user_ids = set()
        self.group_ids = set()

    def _check(self, content):
        for c in content:
            t = c.get("type") if isinstance(c, dict) else None
            if t == "mention":
                uid = c.get("props", {}).get("userId")
                if uid:
                    self.user_ids.add(uid)
            elif t == "mentionGroup":
                gid = c.get("props", {}).get("groupId")
                if gid is not None:
                    # Coerce to string to dedupe with whatever the
                    # frontend / resolver returns (Django gives int).
                    self.group_ids.add(str(gid))

    def extract(self, message):
        for m in message:
            if isinstance(m, dict):
                if "content" in m and isinstance(m["content"], list):
                    self._check(m["content"])
                if m.get("children"):
                    self.extract(m["children"])


# Backwards-compat alias for the old class name. Anything that still
# imports `extractMentionedUsers` keeps working; the new field
# `group_ids` is just additionally available.
extractMentionedUsers = extractMentions


def resolve_groups(access_token: str, group_ids: set) -> set:
    """POST {group_ids: [...]} → flatten the resolver response into a
    single set of user_ids. Soft-deleted / unknown groups come back with
    an empty list, so they silently drop out of the fan-out."""
    if not group_ids:
        return set()
    response = http_request_with_token(
        access_token=access_token,
        method=methodType.POST,
        url="mention-group/resolve/",
        data={"group_ids": list(group_ids)},
    )
    resolved = (response or {}).get("resolved") or {}
    out = set()
    for member_list in resolved.values():
        for uid in member_list or []:
            out.add(str(uid))
    return out


def _collect_mentions(access_token: str, body: list) -> list:
    """Run the body extractor + resolve groups + merge + dedupe.
    Returns the final list of user_ids that should receive notifications."""
    extractor = extractMentions()
    extractor.extract(body)
    user_ids = set(str(u) for u in extractor.user_ids)
    user_ids |= resolve_groups(access_token, extractor.group_ids)
    return list(user_ids)


def new_mentions(access_token: str, message_body: list, post_data: dict):
    mentioned_user_ids = _collect_mentions(access_token, message_body)

    if mentioned_user_ids:
        http_request_with_token(
            access_token=access_token,
            method=methodType.POST,
            url="chat/mention/",
            data={
                "team_id": post_data["team_id"],
                "chat_type": post_data["chat_type"],
                "chat_id": post_data["chat_id"],
                "is_thread_binary": post_data["is_thread_binary"],
                "thread_id": post_data["thread_id"],
                "message_id": post_data["message_id"],
                "mentioned_user_ids": mentioned_user_ids,
            },
        )

    return mentioned_user_ids


def update_mentions(access_token: str, message_body: list, queries: dict):
    last_mentioned_users = http_request_with_token(
        access_token=access_token,
        method=methodType.GET,
        url="chat/mention/",
        queries={
            "team_id": queries["team_id"],
            "chat_type": queries["chat_type"],
            "chat_id": queries["chat_id"],
            "is_thread_binary": queries["is_thread_binary"],
            "thread_id": queries["thread_id"],
            "message_id": queries["message_id"],
        },
    )

    latest_mentioned_users = set(_collect_mentions(access_token, message_body))

    deleted_user_ids = list(set(last_mentioned_users) - latest_mentioned_users)
    if len(deleted_user_ids) > 0:
        http_request_with_token(
            access_token=access_token,
            method=methodType.DELETE,
            url="chat/mention/",
            queries={
                "team_id": queries["team_id"],
                "chat_type": queries["chat_type"],
                "chat_id": queries["chat_id"],
                "is_thread_binary": queries["is_thread_binary"],
                "thread_id": queries["thread_id"],
                "message_id": queries["message_id"],
                "mentioned_user_ids": ",".join(deleted_user_ids),
            },
        )

    newly_added_user_ids = list(latest_mentioned_users - set(last_mentioned_users))
    if len(newly_added_user_ids) > 0:
        http_request_with_token(
            access_token=access_token,
            method=methodType.POST,
            url="chat/mention/",
            data={
                "team_id": queries["team_id"],
                "chat_type": queries["chat_type"],
                "chat_id": queries["chat_id"],
                "is_thread_binary": queries["is_thread_binary"],
                "thread_id": queries["thread_id"],
                "message_id": queries["message_id"],
                "mentioned_user_ids": newly_added_user_ids,
            },
        )
    return deleted_user_ids, newly_added_user_ids


def new_task_comment_mentions(access_token: str, comment_body: list, post_data: dict):
    mentioned_user_ids = _collect_mentions(access_token, comment_body)

    if mentioned_user_ids:
        http_request_with_token(
            access_token=access_token,
            method=methodType.POST,
            url="task/comment/mention/",
            data={
                "team_id": post_data["team_id"],
                "task_id": post_data["task_id"],
                "comment_id": post_data["comment_id"],
                "mentioned_user_ids": mentioned_user_ids,
            },
        )

    return mentioned_user_ids


def update_task_comment_mentions(access_token: str, comment_body: list, queries: dict):

    last_mentioned_users = http_request_with_token(
        access_token=access_token,
        method=methodType.GET,
        url="task/comment/mention/",
        queries={
            "team_id": queries["team_id"],
            "task_id": queries["task_id"],
            "comment_id": queries["comment_id"],
        },
    )

    latest_mentioned_users = set(_collect_mentions(access_token, comment_body))

    deleted_user_ids = list(set(last_mentioned_users) - latest_mentioned_users)
    if len(deleted_user_ids) > 0:
        http_request_with_token(
            access_token=access_token,
            method=methodType.DELETE,
            url="task/comment/mention/",
            queries={
                "team_id": queries["team_id"],
                "task_id": queries["task_id"],
                "comment_id": queries["comment_id"],
                "mentioned_user_ids": ",".join(deleted_user_ids),
            },
        )

    newly_added_user_ids = list(latest_mentioned_users - set(last_mentioned_users))
    if len(newly_added_user_ids) > 0:
        http_request_with_token(
            access_token=access_token,
            method=methodType.POST,
            url="task/comment/mention/",
            data={
                "team_id": queries["team_id"],
                "task_id": queries["task_id"],
                "comment_id": queries["comment_id"],
                "mentioned_user_ids": newly_added_user_ids,
            },
        )

    return deleted_user_ids, newly_added_user_ids

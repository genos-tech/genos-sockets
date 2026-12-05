import sys

sys.path.append("..")

from django_request_handlers.main_handler import http_request_with_token, methodType


def _table_cells(content) -> list:
    """The inline-node lists of a table block's `content`, which is an object
    (`{"rows": [{"cells": [...]}]}`; a cell is a list or a `tableCell` object).
    genos-api reads them the same way (`mention_extractor.table_cells`)."""
    rows = content.get("rows") if isinstance(content, dict) else None
    out = []
    for row in rows if isinstance(rows, list) else []:
        cells = row.get("cells") if isinstance(row, dict) else None
        for cell in cells if isinstance(cells, list) else []:
            nodes = cell.get("content") if isinstance(cell, dict) else cell
            if isinstance(nodes, list):
                out.append(nodes)
    return out


class extractMentions:
    """Walks a BlockNote document tree and collects two id sets:

      - `user_ids`  — direct @user mentions (`type == "mention"`)
      - `group_ids` — @group mentions (`type == "mentionGroup"`)

    Direct user mentions land as mention rows immediately. Group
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
                for nodes in _table_cells(m.get("content")):
                    self._check(nodes)
                if m.get("children"):
                    self.extract(m["children"])


# Backwards-compat alias for the old class name. Anything that still
# imports `extractMentionedUsers` keeps working; the new field
# `group_ids` is just additionally available.
extractMentionedUsers = extractMentions


def resolve_groups(access_token: str, group_ids: set, team_id=None) -> dict:
    """POST {group_ids: [...]} → return the resolver dict
    `{group_id_str: [user_id_str, ...]}`. Soft-deleted / unknown groups
    come back with an empty list, so they silently drop out of the
    fan-out.

    `team_id` is the team the mention was written in (MIP-1030). The API then
    resolves only that team's groups, so a caller who belongs to two teams cannot
    pull the other team's roster into this team's fan-out. Members who are no
    longer on the group's team never come back, whether or not it is passed."""
    if not group_ids:
        return {}
    data = {"group_ids": list(group_ids)}
    if team_id:
        data["team_id"] = team_id
    response = http_request_with_token(
        access_token=access_token,
        method=methodType.POST,
        url="mention-group/resolve/",
        data=data,
    )
    return (response or {}).get("resolved") or {}


def _invert_resolved(resolved: dict) -> dict:
    """Convert `{group_id_str: [user_id_str, ...]}` to
    `{user_id_str: [group_id_int, ...]}`. Powers the per-user "by group"
    activity filter — each mentioned user is mapped to the groups that
    led to their inclusion. Direct @user mentions never appear here.

    Group ids are stored as int so the frontend can compare against
    `MentionGroup.groupId` (which the REST API returns as a number)
    without per-render string coercion.
    """
    out = {}
    for gid_str, member_list in resolved.items():
        try:
            gid_int = int(gid_str)
        except (TypeError, ValueError):
            continue
        for uid in member_list or []:
            uid_str = str(uid)
            out.setdefault(uid_str, []).append(gid_int)
    return out


def _collect_mentions(access_token: str, body: list):
    """Run the body extractor + resolve groups + merge + dedupe.
    Returns `(user_ids, mentioned_via_groups)` where:
      - `user_ids` is the flat list of user_ids that should receive
        notifications (direct + group-resolved, deduped).
      - `mentioned_via_groups` is `{user_id_str: [group_id_int, ...]}`
        for users included via groups. Direct @user mentions are omitted
        from the map. Empty `{}` when no group mentions in the body.
    """
    extractor = extractMentions()
    extractor.extract(body)
    direct_user_ids = set(str(u) for u in extractor.user_ids)
    resolved = resolve_groups(access_token, extractor.group_ids)
    mentioned_via_groups = _invert_resolved(resolved)
    group_user_ids = set(mentioned_via_groups.keys())
    return list(direct_user_ids | group_user_ids), mentioned_via_groups


def new_mentions(access_token: str, message_body: list, post_data: dict):
    mentioned_user_ids, mentioned_via_groups = _collect_mentions(access_token, message_body)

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

    return mentioned_user_ids, mentioned_via_groups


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

    latest_user_id_list, mentioned_via_groups = _collect_mentions(access_token, message_body)
    latest_mentioned_users = set(latest_user_id_list)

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
    return deleted_user_ids, newly_added_user_ids, mentioned_via_groups


def new_task_comment_mentions(access_token: str, comment_body: list, post_data: dict):
    mentioned_user_ids, _mentioned_via_groups = _collect_mentions(access_token, comment_body)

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

    latest_user_id_list, _mentioned_via_groups = _collect_mentions(access_token, comment_body)
    latest_mentioned_users = set(latest_user_id_list)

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

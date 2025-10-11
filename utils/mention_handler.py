import sys

sys.path.append("..")

from django_request_handlers.main_handler import methodType, http_request_with_token


class extractMentionedUsers:
    def __init__(self):
        self.mentioned_user_ids = set()

    @staticmethod
    def _check_user(content):
        _mentioned_user_ids = set()
        for c in content:
            if "type" in c and c["type"] == "mention":
                _mentioned_user_ids.add(c["props"]["userId"])
        return _mentioned_user_ids

    def extract(self, message):
        for m in message:
            if isinstance(m, dict):
                if "content" in m:
                    self.mentioned_user_ids.update(self._check_user(m["content"]))
                if "children" in m and m["children"]:
                    self.extract(m["children"])


def new_mentions(access_token: str, message_body: list, post_data: dict):
    extract_user_handler = extractMentionedUsers()
    extract_user_handler.extract(message_body)
    mentioned_user_ids = list(extract_user_handler.mentioned_user_ids)

    if len(extract_user_handler.mentioned_user_ids) > 0:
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

    extract_user_handler = extractMentionedUsers()
    extract_user_handler.extract(message_body)
    latest_mentioned_users = extract_user_handler.mentioned_user_ids

    deleted_user_ids = list(set(last_mentioned_users) - set(latest_mentioned_users))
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

    newly_added_user_ids = list(set(latest_mentioned_users) - set(last_mentioned_users))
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
    extract_user_handler = extractMentionedUsers()
    extract_user_handler.extract(comment_body)
    mentioned_user_ids = list(extract_user_handler.mentioned_user_ids)

    if len(extract_user_handler.mentioned_user_ids) > 0:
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

    extract_user_handler = extractMentionedUsers()
    extract_user_handler.extract(comment_body)
    latest_mentioned_users = extract_user_handler.mentioned_user_ids

    deleted_user_ids = list(set(last_mentioned_users) - set(latest_mentioned_users))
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

    newly_added_user_ids = list(set(latest_mentioned_users) - set(last_mentioned_users))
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

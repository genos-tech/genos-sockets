"""Task comment and reaction broadcasts go where Django says (MIP-715).

Both handlers used to send to `prj-{data['project_id']}`, a room the
client named, and the reaction activity quoted a comment author, first
line and project name the client supplied too. The sender is a member of
every project room they connected to, so a comment on a task in one
project could be announced, marked unread and counted in another, and a
reaction notice could put any author's name over any text.

Django's comment and reaction answers now carry the task's project and
the comment's real author and body (genos-api `_comment_broadcast_context`),
and these tests pin that the handlers read those and nothing from `data`.
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO

from django_request_handlers.main_handler import methodType

COMMENT = "socketio_events.task_comment_handlers"
REACTION = "socketio_events.task_comment_reaction_handlers"

# What a client would send to aim elsewhere: another project's room, and
# someone else's name on the comment.
FORGED = {
    "project_id": 666,
    "project_name": "Somewhere Else",
    "is_private": False,
    "display_id": "ELSE-1",
    "comment_sender_id": "victim",
    "comment_body": [{"type": "paragraph", "content": [{"type": "text", "text": "forged"}]}],
}

CONTEXT = {"projectId": 7, "projectName": "Real", "isPrivate": True, "displayId": "REAL-3"}


def _body(text):
    return [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]


def _client(register):
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")
    register(sio)
    return sio.test_client(
        app,
        query_string="teamId=t1&userId=u1&userName=Alice",
        headers={"Authorization": "Bearer tok"},
    )


def _rooms(mock_send):
    return [c.kwargs["to"] for c in mock_send.call_args_list]


class TestCommentRoom(unittest.TestCase):
    def _comment(self, method, response, mock_http):
        from socketio_events.task_comment_handlers import register_task_comment_events

        mock_http.return_value = response
        client = _client(register_task_comment_events)
        client.emit(
            "task_comment",
            {
                "method_type": method.value,
                "task_id": 42,
                "comment_id": 1,
                "comment_body": _body("hi"),
                **FORGED,
            },
        )
        client.disconnect()

    def _saved(self, **extra):
        return {
            "comment_id": 1,
            "comment_body": _body("hi"),
            "ts_sent_at": "t",
            "ts_updated_at": "t",
            "sender": "u1",
            **CONTEXT,
            **extra,
        }

    @patch(f"{COMMENT}.emit")
    @patch(f"{COMMENT}.new_task_comment_mentions", return_value=[])
    @patch(f"{COMMENT}.send")
    @patch(f"{COMMENT}.http_request_with_token")
    def test_a_new_comment_goes_to_the_tasks_project(self, mock_http, mock_send, *_):
        self._comment(methodType.POST, self._saved(), mock_http)
        self.assertEqual(_rooms(mock_send), ["prj-7"])
        sent = mock_send.call_args.args[0]
        self.assertEqual(sent["projectId"], 7)
        self.assertIs(sent["isPrivate"], True)

    @patch(f"{COMMENT}.emit")
    @patch(f"{COMMENT}.update_task_comment_mentions", return_value=([], []))
    @patch(f"{COMMENT}.send")
    @patch(f"{COMMENT}.http_request_with_token")
    def test_an_edit_goes_to_the_tasks_project(self, mock_http, mock_send, *_):
        self._comment(methodType.PUT, self._saved(), mock_http)
        self.assertEqual(_rooms(mock_send), ["prj-7"])

    @patch(f"{COMMENT}.emit")
    @patch(f"{COMMENT}.send")
    @patch(f"{COMMENT}.http_request_with_token")
    def test_a_delete_goes_to_the_tasks_project(self, mock_http, mock_send, _emit):
        self._comment(methodType.DELETE, {"taskCommentCount": 0, **CONTEXT}, mock_http)
        self.assertEqual(_rooms(mock_send), ["prj-7"])
        self.assertEqual(mock_send.call_args.args[0]["taskCommentCount"], 0)

    @patch(f"{COMMENT}.emit")
    @patch(f"{COMMENT}.new_task_comment_mentions", return_value=[])
    @patch(f"{COMMENT}.send")
    @patch(f"{COMMENT}.http_request_with_token")
    def test_a_refused_comment_is_not_announced(self, mock_http, mock_send, mock_mentions, _emit):
        """The POST branch used to index into `{"error": ...}` and raise."""
        self._comment(methodType.POST, {"error": "403 Forbidden"}, mock_http)
        mock_send.assert_not_called()
        mock_mentions.assert_not_called()

    @patch(f"{COMMENT}.emit")
    @patch(f"{COMMENT}.new_task_comment_mentions", return_value=["u2"])
    @patch(f"{COMMENT}.send")
    @patch(f"{COMMENT}.http_request_with_token")
    def test_without_a_project_the_room_is_skipped_but_mentions_still_go(
        self, mock_http, mock_send, _mentions, mock_emit
    ):
        """An API without MIP-715 answers with no projectId: never guess."""
        saved = self._saved(_v3_activities=[{"recipientUserId": "u2", "id": "a1"}])
        del saved["projectId"]
        self._comment(methodType.POST, saved, mock_http)
        mock_send.assert_not_called()
        self.assertEqual([c.kwargs["to"] for c in mock_emit.call_args_list], ["user:u2"])


class TestReactionRoom(unittest.TestCase):
    def _react(self, method, response, mock_http):
        from socketio_events.task_comment_reaction_handlers import (
            register_task_comment_reaction_events,
        )

        mock_http.return_value = response
        client = _client(register_task_comment_reaction_events)
        client.emit(
            "task_comment_reaction",
            {
                "method_type": method.value,
                "team_id": "t1",
                "task_id": 42,
                "comment_id": 1,
                "reaction_emoji": "👍",
                **FORGED,
            },
        )
        client.disconnect()

    def _reacted(self, **extra):
        return {
            "reaction_id": 3,
            "comment_id": 1,
            "task": 42,
            "sender": "u1",
            "commentSenderId": "u2",
            "commentBody": _body("the real one"),
            "senderName": "Alice",
            **CONTEXT,
            **extra,
        }

    @patch(f"{REACTION}.send")
    @patch(f"{REACTION}.http_request_with_token")
    def test_a_reaction_is_announced_from_djangos_answer(self, mock_http, mock_send):
        self._react(methodType.POST, self._reacted(), mock_http)
        self.assertEqual(_rooms(mock_send), ["prj-7", "prj-7"])
        activity = mock_send.call_args_list[0].args[0]
        self.assertEqual(activity["wsType"], "activity")
        self.assertEqual(activity["senderId"], "u2")
        self.assertEqual(activity["firstLineContent"], "the real one")
        self.assertEqual(activity["projectId"], 7)
        self.assertEqual(activity["chatId"], 7)
        self.assertEqual(activity["projectName"], "Real")
        self.assertEqual(activity["chatName"], "Real")
        self.assertEqual(activity["displayId"], "REAL-3")
        self.assertEqual(activity["senderName"], "Alice")
        self.assertEqual(activity["activityId"], "2-4-7-0-421")
        self.assertEqual(activity["reactions"][0]["id"], 3)

    @patch(f"{REACTION}.emit")
    @patch(f"{REACTION}.send")
    @patch(f"{REACTION}.http_request_with_token")
    def test_the_authors_own_row_goes_to_the_author_alone(self, mock_http, mock_send, mock_emit):
        """MIP-4151: the row the API filed, in place of the older one to the whole project."""
        row = {"recipientUserId": "u2", "id": "a1"}
        self._react(methodType.POST, self._reacted(_v3_activities=[row]), mock_http)
        mock_emit.assert_called_once_with("activity.created", row, to="user:u2", namespace="/v3")
        self.assertEqual(_rooms(mock_send), ["prj-7"])
        self.assertEqual(mock_send.call_args.args[0]["wsType"], "task")

    @patch(f"{REACTION}.emit")
    @patch(f"{REACTION}.send")
    @patch(f"{REACTION}.http_request_with_token")
    def test_no_row_means_nobody_is_told(self, mock_http, mock_send, mock_emit):
        """The author reacted to their own comment, or is reading the task."""
        self._react(methodType.POST, self._reacted(_v3_activities=[]), mock_http)
        mock_emit.assert_not_called()
        self.assertEqual(_rooms(mock_send), ["prj-7"])

    @patch(f"{REACTION}.send")
    @patch(f"{REACTION}.http_request_with_token")
    def test_a_reaction_to_a_deleted_comment_names_no_author(self, mock_http, mock_send):
        self._react(methodType.POST, self._reacted(commentSenderId=None, commentBody=[]), mock_http)
        activity = mock_send.call_args_list[0].args[0]
        self.assertIsNone(activity["senderId"])
        self.assertEqual(activity["firstLineContent"], "")

    @patch(f"{REACTION}.send")
    @patch(f"{REACTION}.http_request_with_token")
    def test_an_unreact_refreshes_comments_but_is_not_news(self, mock_http, mock_send):
        """It used to crash on the 204 before sending anything. Now that it
        gets an answer, announcing it would file "X reacted to your comment"
        for a reaction that was just taken back."""
        self._react(methodType.DELETE, self._reacted(), mock_http)
        self.assertEqual(_rooms(mock_send), ["prj-7"])
        self.assertEqual(mock_send.call_args.args[0]["wsType"], "task")

    @patch(f"{REACTION}.send")
    @patch(f"{REACTION}.http_request_with_token")
    def test_a_repeat_reaction_is_not_announced_again(self, mock_http, mock_send):
        """MIP-1595: a repeat POST answers 200 with the row already there and `created: false`.
        The HTTP client returns the body of any 2xx alike, so this field is how a repeat is told
        from a new reaction: no live toast, and no room refresh (nothing changed)."""
        self._react(methodType.POST, self._reacted(created=False), mock_http)
        mock_send.assert_not_called()

    @patch(f"{REACTION}.send")
    @patch(f"{REACTION}.http_request_with_token")
    def test_a_new_reaction_that_says_created_is_announced(self, mock_http, mock_send):
        self._react(methodType.POST, self._reacted(created=True), mock_http)
        self.assertEqual(_rooms(mock_send), ["prj-7", "prj-7"])
        self.assertEqual(mock_send.call_args_list[0].args[0]["wsType"], "activity")

    @patch(f"{REACTION}.send")
    @patch(f"{REACTION}.http_request_with_token")
    def test_an_api_that_does_not_send_created_yet_is_announced_as_before(
        self, mock_http, mock_send
    ):
        """The deploy order is genos-api first, but this must not depend on it: a missing (or
        null) `created` is today's behaviour, a new reaction. Only an explicit false skips."""
        for answer in (self._reacted(), self._reacted(created=None)):
            mock_send.reset_mock()
            self._react(methodType.POST, answer, mock_http)
            self.assertEqual(_rooms(mock_send), ["prj-7", "prj-7"])

    @patch(f"{REACTION}.send")
    @patch(f"{REACTION}.http_request_with_token")
    def test_only_a_post_reads_created(self, mock_http, mock_send):
        """An unreact refreshes the comments whatever else its answer carries."""
        self._react(methodType.DELETE, self._reacted(created=False), mock_http)
        self.assertEqual(_rooms(mock_send), ["prj-7"])

    @patch(f"{REACTION}.send")
    @patch(f"{REACTION}.http_request_with_token")
    def test_a_refused_reaction_is_not_announced(self, mock_http, mock_send):
        self._react(methodType.POST, {"error": "403 Forbidden"}, mock_http)
        mock_send.assert_not_called()

    @patch(f"{REACTION}.send")
    @patch(f"{REACTION}.http_request_with_token")
    def test_a_refusal_is_not_announced_even_beside_a_project(self, mock_http, mock_send):
        """Refused is refused, whatever else the answer carries."""
        self._react(methodType.POST, {"error": "400 Bad Request", **self._reacted()}, mock_http)
        mock_send.assert_not_called()

    @patch(f"{REACTION}.send")
    @patch(f"{REACTION}.http_request_with_token")
    def test_without_a_project_nothing_is_announced(self, mock_http, mock_send):
        reacted = self._reacted()
        del reacted["projectId"]
        with self.assertLogs("my_logger", "INFO") as logs:
            self._react(methodType.POST, reacted, mock_http)
        mock_send.assert_not_called()
        # The answer it turned down holds the comment and its author's name;
        # the log says which keys were there, not what they held (MIP-622).
        # And the user is named by id, not the client-supplied userName.
        text = "\n".join(logs.output)
        self.assertIn("no projectId in keys=", text)
        self.assertIn("user=u1", text)
        self.assertNotIn("the real one", text)
        self.assertNotIn("Alice", text)

    @patch(f"{REACTION}.send")
    @patch(f"{REACTION}.http_request_with_token")
    def test_the_dead_legacy_persist_is_gone(self, mock_http, mock_send):
        """`PUT chat/activity/` no longer exists in genos-api; it only 404'd."""
        self._react(methodType.POST, self._reacted(), mock_http)
        self.assertEqual(mock_http.call_count, 1)
        self.assertEqual(mock_http.call_args.kwargs["url"], "task/comment/reaction/")


if __name__ == "__main__":
    unittest.main()

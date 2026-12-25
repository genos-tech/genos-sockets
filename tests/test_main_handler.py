"""Tests for django_request_handlers.main_handler module."""
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from django_request_handlers.main_handler import _sanitize_url, http_request_with_token, methodType


class TestSanitizeUrl(unittest.TestCase):

    def test_no_changes_needed(self):
        self.assertEqual(_sanitize_url("dm/message/"), "dm/message/")

    def test_removes_leading_slash(self):
        self.assertEqual(_sanitize_url("/dm/message/"), "dm/message/")

    def test_adds_trailing_slash(self):
        self.assertEqual(_sanitize_url("dm/message"), "dm/message/")

    def test_removes_leading_and_adds_trailing(self):
        self.assertEqual(_sanitize_url("/dm/message"), "dm/message/")

    def test_single_segment(self):
        self.assertEqual(_sanitize_url("users"), "users/")

    def test_single_segment_with_trailing_slash(self):
        self.assertEqual(_sanitize_url("users/"), "users/")

    def test_deeply_nested_path(self):
        self.assertEqual(
            _sanitize_url("/a/b/c/d/e"),
            "a/b/c/d/e/",
        )

    def test_preserves_query_like_segments(self):
        self.assertEqual(
            _sanitize_url("search/results?q=hello/"),
            "search/results?q=hello/",
        )


class TestHttpRequestWithToken(unittest.TestCase):

    @patch("django_request_handlers.main_handler._session")
    def test_get_returns_json(self, mock_session):
        mock_response = MagicMock()
        mock_response.json.return_value = {"ok": True}
        mock_response.raise_for_status = MagicMock()
        mock_session.get.return_value = mock_response

        result = http_request_with_token(
            access_token="my-token",
            method=methodType.GET,
            url="dm/ids/",
        )

        self.assertEqual(result, {"ok": True})
        mock_session.get.assert_called_once()
        call_kwargs = mock_session.get.call_args
        self.assertIn("Bearer my-token", call_kwargs[1]["headers"]["Authorization"])

    @patch("django_request_handlers.main_handler._session")
    def test_post_returns_json(self, mock_session):
        mock_response = MagicMock()
        mock_response.json.return_value = {"id": 42}
        mock_response.raise_for_status = MagicMock()
        mock_session.post.return_value = mock_response

        result = http_request_with_token(
            access_token="tok",
            method=methodType.POST,
            url="dm/message/",
            data={"body": "hello"},
        )

        self.assertEqual(result, {"id": 42})
        mock_session.post.assert_called_once()

    @patch("django_request_handlers.main_handler._session")
    def test_put_returns_json(self, mock_session):
        mock_response = MagicMock()
        mock_response.json.return_value = {"updated": True}
        mock_response.raise_for_status = MagicMock()
        mock_session.put.return_value = mock_response

        result = http_request_with_token(
            access_token="tok",
            method=methodType.PUT,
            url="dm/message/",
            data={"body": "edited"},
        )

        self.assertEqual(result, {"updated": True})
        mock_session.put.assert_called_once()

    @patch("django_request_handlers.main_handler._session")
    def test_delete_returns_json(self, mock_session):
        mock_response = MagicMock()
        mock_response.json.return_value = {"deleted": True}
        mock_response.raise_for_status = MagicMock()
        mock_session.delete.return_value = mock_response

        result = http_request_with_token(
            access_token="tok",
            method=methodType.DELETE,
            url="dm/message/",
        )

        self.assertEqual(result, {"deleted": True})
        mock_session.delete.assert_called_once()

    @patch("django_request_handlers.main_handler._session")
    def test_double_bearer_prevention(self, mock_session):
        """Token already prefixed with 'Bearer ' should still be wrapped again
        by the current implementation (no dedup logic exists)."""
        mock_response = MagicMock()
        mock_response.json.return_value = {}
        mock_response.raise_for_status = MagicMock()
        mock_session.get.return_value = mock_response

        http_request_with_token(
            access_token="Bearer already-prefixed",
            method=methodType.GET,
            url="test/",
        )

        call_kwargs = mock_session.get.call_args
        auth_header = call_kwargs[1]["headers"]["Authorization"]
        self.assertEqual(auth_header, "Bearer Bearer already-prefixed")

    @patch("django_request_handlers.main_handler._session")
    def test_mutable_default_args_safety(self, mock_session):
        """Consecutive calls must not share mutable default dicts."""
        mock_response = MagicMock()
        mock_response.json.return_value = {}
        mock_response.raise_for_status = MagicMock()
        mock_session.get.return_value = mock_response

        http_request_with_token(
            access_token="tok1",
            method=methodType.GET,
            url="first/",
        )
        http_request_with_token(
            access_token="tok2",
            method=methodType.GET,
            url="second/",
        )

        first_call_headers = mock_session.get.call_args_list[0][1]["headers"]
        second_call_headers = mock_session.get.call_args_list[1][1]["headers"]

        self.assertEqual(first_call_headers["Authorization"], "Bearer tok1")
        self.assertEqual(second_call_headers["Authorization"], "Bearer tok2")

    def test_invalid_method_raises_value_error(self):
        with self.assertRaises(ValueError):
            http_request_with_token(
                access_token="tok",
                method="INVALID",
                url="test/",
            )

    @patch("django_request_handlers.main_handler._session")
    def test_missing_access_token_sends_none_bearer(self, mock_session):
        """When access_token is None the header becomes 'Bearer None'."""
        mock_response = MagicMock()
        mock_response.json.return_value = {}
        mock_response.raise_for_status = MagicMock()
        mock_session.get.return_value = mock_response

        http_request_with_token(
            access_token=None,
            method=methodType.GET,
            url="test/",
        )

        call_kwargs = mock_session.get.call_args
        self.assertEqual(call_kwargs[1]["headers"]["Authorization"], "Bearer None")

    @patch("django_request_handlers.main_handler._session")
    def test_query_params_appended(self, mock_session):
        mock_response = MagicMock()
        mock_response.json.return_value = {}
        mock_response.raise_for_status = MagicMock()
        mock_session.get.return_value = mock_response

        http_request_with_token(
            access_token="tok",
            method=methodType.GET,
            url="dm/ids/",
            queries={"user_id": "u1", "limit": "10"},
        )

        called_url = mock_session.get.call_args[0][0]
        self.assertIn("?", called_url)
        self.assertIn("user_id=u1", called_url)
        self.assertIn("limit=10", called_url)

    @patch("django_request_handlers.main_handler._session")
    def test_request_exception_returns_error_dict(self, mock_session):
        import requests as real_requests

        mock_session.get.side_effect = real_requests.exceptions.ConnectionError("refused")
        mock_session.exceptions = real_requests.exceptions

        result = http_request_with_token(
            access_token="tok",
            method=methodType.GET,
            url="test/",
        )

        self.assertIn("error", result)

    @patch("django_request_handlers.main_handler._session")
    def test_url_construction_uses_django_baseurl(self, mock_session):
        mock_response = MagicMock()
        mock_response.json.return_value = {}
        mock_response.raise_for_status = MagicMock()
        mock_session.get.return_value = mock_response

        http_request_with_token(
            access_token="tok",
            method=methodType.GET,
            url="/chat/reaction",
        )

        called_url = mock_session.get.call_args[0][0]
        self.assertTrue(called_url.startswith("http://localhost:8890/api/v2/"))
        self.assertTrue(called_url.endswith("/"))

    @patch("django_request_handlers.main_handler._session")
    def test_a_query_value_stays_one_value(self, mock_session):
        mock_session.get.return_value = MagicMock()

        http_request_with_token(
            access_token="tok",
            method=methodType.GET,
            url="task/comment/",
            queries={"task_id": "7&user_id=9#", "n": 3},
        )

        called_url = mock_session.get.call_args[0][0]
        self.assertTrue(called_url.endswith("task/comment/?task_id=7%26user_id%3D9%23&n=3"))


if __name__ == "__main__":
    unittest.main()

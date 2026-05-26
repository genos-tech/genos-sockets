"""Tests for backend utility modules."""

import unittest
from datetime import datetime, timezone

import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from utils.common import (
    get_utc_now_millisec_str,
    get_jst_now_millisec_str,
    get_jst_now_without_millisec_str,
    get_utc_now_str,
    extract_ts_without_msec,
    extract_ts_without_date_and_seconds,
    clean_string,
    generate_chat_group_email,
    generate_first_line,
)


class TestTimestampUtils(unittest.TestCase):
    def test_get_utc_now_millisec_str_format(self):
        result = get_utc_now_millisec_str()
        self.assertTrue(result.endswith("Z"), f"Expected trailing 'Z', got: {result}")
        self.assertIn("T", result)
        self.assertIn(".", result)

    def test_get_jst_now_millisec_str_format(self):
        result = get_jst_now_millisec_str()
        self.assertRegex(result, r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+")

    def test_get_jst_now_without_millisec_str_format(self):
        result = get_jst_now_without_millisec_str()
        self.assertRegex(result, r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
        self.assertNotIn(".", result)

    def test_get_utc_now_str_format(self):
        result = get_utc_now_str()
        self.assertRegex(result, r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")

    def test_extract_ts_without_msec(self):
        self.assertEqual(
            extract_ts_without_msec("2025-01-15 10:30:45.123456"),
            "2025-01-15 10:30:45",
        )

    def test_extract_ts_without_msec_no_msec(self):
        self.assertEqual(
            extract_ts_without_msec("2025-01-15 10:30:45"),
            "2025-01-15 10:30:45",
        )

    def test_extract_ts_without_date_and_seconds(self):
        result = extract_ts_without_date_and_seconds("2025-01-15 10:30:45.123456")
        self.assertEqual(result, "10:30")

    def test_clean_string_single_quotes(self):
        self.assertEqual(clean_string("it's a test"), "it''s a test")

    def test_clean_string_no_quotes(self):
        self.assertEqual(clean_string("no quotes here"), "no quotes here")

    def test_clean_string_multiple_quotes(self):
        self.assertEqual(clean_string("it's it's"), "it''s it''s")


class TestGenerateChatGroupEmail(unittest.TestCase):
    def test_format(self):
        result = generate_chat_group_email("test-group")
        self.assertTrue(result.startswith("test-group-"))
        self.assertTrue(result.endswith("@weikiy.tech"))
        random_part = result.split("-", 1)[1].split("@")[0]
        # "group-<10chars>" -> the part after first hyphen, before @
        self.assertEqual(len(random_part.split("-")[-1]), 10)

    def test_uniqueness(self):
        results = set(generate_chat_group_email("grp") for _ in range(100))
        self.assertGreater(len(results), 90)


class TestGenerateFirstLine(unittest.TestCase):
    def test_text_only(self):
        first_line = {
            "content": [
                {"type": "text", "text": "Hello world"},
            ]
        }
        self.assertEqual(generate_first_line(first_line), "Hello world")

    def test_multiple_text(self):
        first_line = {
            "content": [
                {"type": "text", "text": "Hello"},
                {"type": "text", "text": "world"},
            ]
        }
        self.assertEqual(generate_first_line(first_line), "Hello world")

    def test_with_mention(self):
        first_line = {
            "content": [
                {"type": "text", "text": "Hello"},
                {"type": "mention", "props": {"userName": "john"}},
            ]
        }
        self.assertEqual(generate_first_line(first_line), "Hello @john")

    def test_with_mention_group(self):
        first_line = {
            "content": [
                {"type": "text", "text": "Hello"},
                {"type": "mentionGroup", "props": {"groupName": "engineering"}},
            ]
        }
        self.assertEqual(generate_first_line(first_line), "Hello @engineering")

    def test_mention_group_only(self):
        # Group-chip-only message — previously fell through to "Message #N"
        # in the history modal because the chip carries no inline text.
        first_line = {
            "content": [
                {"type": "mentionGroup", "props": {"groupName": "team"}},
            ]
        }
        self.assertEqual(generate_first_line(first_line), "@team")

    def test_with_link(self):
        first_line = {
            "content": [
                {"type": "link", "content": [{"text": "https://example.com"}]},
            ]
        }
        self.assertEqual(generate_first_line(first_line), "https://example.com")

    def test_empty_text_skipped(self):
        first_line = {
            "content": [
                {"type": "text", "text": ""},
                {"type": "text", "text": "Hello"},
                {"type": "text", "text": "  "},
            ]
        }
        self.assertEqual(generate_first_line(first_line), "Hello")

    def test_empty_content(self):
        first_line = {"content": []}
        self.assertEqual(generate_first_line(first_line), "")

    def test_malformed_input(self):
        # No "type" and no "content" — nothing to extract, return empty
        # so the caller falls back to whatever they show for empty
        # previews (instead of the old "Failed to generate..." stub).
        result = generate_first_line({"no_content_key": True})
        self.assertEqual(result, "")

    def test_none_input(self):
        result = generate_first_line(None)
        self.assertEqual(result, "")

    def test_image_block_with_name(self):
        first_line = {
            "type": "image",
            "props": {"url": "https://cdn.example.com/img.jpg", "name": "photo.jpg"},
        }
        self.assertEqual(generate_first_line(first_line), "Image: photo.jpg")

    def test_image_block_without_name(self):
        first_line = {"type": "image", "props": {"url": "https://cdn.example.com/img.jpg"}}
        self.assertEqual(generate_first_line(first_line), "Image")

    def test_file_block_with_name(self):
        first_line = {
            "type": "file",
            "props": {"url": "https://cdn.example.com/doc.pdf", "name": "q3-report.pdf"},
        }
        self.assertEqual(generate_first_line(first_line), "File: q3-report.pdf")

    def test_file_block_without_name(self):
        first_line = {"type": "file", "props": {"url": "https://cdn.example.com/doc.pdf"}}
        self.assertEqual(generate_first_line(first_line), "File")

    def test_table_block(self):
        first_line = {"type": "table", "content": {"type": "tableContent", "rows": []}}
        self.assertEqual(generate_first_line(first_line), "Table")

    def test_divider_block(self):
        first_line = {"type": "divider"}
        self.assertEqual(generate_first_line(first_line), "")

    def test_code_block_with_text(self):
        first_line = {
            "type": "codeBlock",
            "props": {"language": "python"},
            "content": [{"type": "text", "text": "print('hello')"}],
        }
        self.assertEqual(generate_first_line(first_line), "print('hello')")

    def test_code_block_empty(self):
        first_line = {"type": "codeBlock", "props": {"language": "python"}, "content": []}
        self.assertEqual(generate_first_line(first_line), "Code")

    def test_heading_block(self):
        # heading carries an inline-content array, same as paragraph.
        first_line = {
            "type": "heading",
            "props": {"level": 1},
            "content": [{"type": "text", "text": "Big title"}],
        }
        self.assertEqual(generate_first_line(first_line), "Big title")

    def test_unknown_block_with_content_extracts_text(self):
        # Future / unknown block types still degrade gracefully — if
        # they carry inline content we still pull what we can.
        first_line = {
            "type": "futureBlock",
            "content": [{"type": "text", "text": "still works"}],
        }
        self.assertEqual(generate_first_line(first_line), "still works")

    def test_unknown_block_without_content_returns_empty(self):
        first_line = {"type": "futureBlock", "props": {"foo": "bar"}}
        self.assertEqual(generate_first_line(first_line), "")

    def test_unknown_inline_type_skipped(self):
        # Unknown inline types are silently skipped; known siblings
        # still contribute.
        first_line = {
            "content": [
                {"type": "text", "text": "Hello"},
                {"type": "futureInline", "data": "ignored"},
                {"type": "text", "text": "world"},
            ]
        }
        self.assertEqual(generate_first_line(first_line), "Hello world")


class TestSanitizeUrl(unittest.TestCase):
    def test_basic_url(self):
        from django_request_handlers.main_handler import _sanitize_url

        self.assertEqual(_sanitize_url("dm/message/"), "dm/message/")

    def test_leading_slash_removed(self):
        from django_request_handlers.main_handler import _sanitize_url

        self.assertEqual(_sanitize_url("/dm/message/"), "dm/message/")

    def test_trailing_slash_added(self):
        from django_request_handlers.main_handler import _sanitize_url

        self.assertEqual(_sanitize_url("dm/message"), "dm/message/")

    def test_leading_slash_removed_and_trailing_added(self):
        from django_request_handlers.main_handler import _sanitize_url

        result = _sanitize_url("/dm/message")
        self.assertEqual(result, "dm/message/")

    def test_already_correct(self):
        from django_request_handlers.main_handler import _sanitize_url

        self.assertEqual(_sanitize_url("chat/reaction/"), "chat/reaction/")


class TestMentionHandler(unittest.TestCase):
    def test_extract_mentioned_users_basic(self):
        from utils.mention_handler import extractMentionedUsers

        handler = extractMentionedUsers()
        message = [
            {
                "content": [
                    {"type": "text", "text": "Hello"},
                    {"type": "mention", "props": {"userId": "user-1"}},
                ]
            }
        ]
        handler.extract(message)
        self.assertEqual(handler.mentioned_user_ids, {"user-1"})

    def test_extract_no_mentions(self):
        from utils.mention_handler import extractMentionedUsers

        handler = extractMentionedUsers()
        message = [{"content": [{"type": "text", "text": "Hello world"}]}]
        handler.extract(message)
        self.assertEqual(handler.mentioned_user_ids, set())

    def test_extract_multiple_mentions(self):
        from utils.mention_handler import extractMentionedUsers

        handler = extractMentionedUsers()
        message = [
            {
                "content": [
                    {"type": "mention", "props": {"userId": "user-1"}},
                    {"type": "mention", "props": {"userId": "user-2"}},
                ]
            }
        ]
        handler.extract(message)
        self.assertEqual(handler.mentioned_user_ids, {"user-1", "user-2"})

    def test_extract_nested_mentions(self):
        from utils.mention_handler import extractMentionedUsers

        handler = extractMentionedUsers()
        message = [
            {
                "content": [{"type": "text", "text": "Hello"}],
                "children": [
                    {
                        "content": [
                            {"type": "mention", "props": {"userId": "user-nested"}},
                        ]
                    }
                ],
            }
        ]
        handler.extract(message)
        self.assertEqual(handler.mentioned_user_ids, {"user-nested"})

    def test_extract_duplicate_mentions_deduplicated(self):
        from utils.mention_handler import extractMentionedUsers

        handler = extractMentionedUsers()
        message = [
            {
                "content": [
                    {"type": "mention", "props": {"userId": "user-1"}},
                    {"type": "mention", "props": {"userId": "user-1"}},
                ]
            }
        ]
        handler.extract(message)
        self.assertEqual(handler.mentioned_user_ids, {"user-1"})
        self.assertEqual(len(handler.mentioned_user_ids), 1)


class TestCallbackAck(unittest.TestCase):
    def test_acknowledge_doesnt_raise(self):
        from utils.callback_ack import acknowledge

        acknowledge({"status": "ok"})
        acknowledge(None)
        acknowledge("string response")


if __name__ == "__main__":
    unittest.main()

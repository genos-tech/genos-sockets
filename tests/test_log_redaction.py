"""Log redaction (MIP-622): secrets and emails never reach a log line.

`utils/log_redaction.py` is a copy of genos-api's; this checks it against
this repo's copy of the shared cases, and that both formatters the handler
factory can pick redact, traceback included.
"""

import json
import logging
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import utils.custom_logger as cl
from utils import log_redaction
from utils.log_redaction import redact

_CASES = json.loads(
    Path(log_redaction.__file__).with_name("log_redaction_cases.json").read_text("utf-8")
)

# Made up, like everything in the cases file.
_EMAIL = "someone@example.com"
_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyX2lkIjo0Mn0.c2lnbmF0dXJl"


def _record(msg, exc_info=None, name="my_logger"):
    return logging.LogRecord(
        name=name,
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=(),
        exc_info=exc_info,
    )


def _failed_record():
    """An ERROR record whose traceback carries an email and a JWT."""
    try:
        raise ValueError(f"no account for {_EMAIL} with token {_JWT}")
    except ValueError:
        return _record("lookup failed", exc_info=sys.exc_info())


class TestSharedCases(unittest.TestCase):
    def test_masked(self):
        for case in _CASES["masked"]:
            with self.subTest(case["in"]):
                self.assertEqual(redact(case["in"]), case["out"])

    def test_unchanged(self):
        for text in _CASES["unchanged"]:
            with self.subTest(text):
                self.assertEqual(redact(text), text)


class TestFormatters(unittest.TestCase):
    def _handler_line(self, log_format, record):
        original = cl._LOG_FORMAT
        cl._LOG_FORMAT = log_format
        try:
            return cl.make_stream_handler().format(record)
        finally:
            cl._LOG_FORMAT = original

    def test_every_format_redacts_message_and_traceback(self):
        for log_format in ("text", "json"):
            with self.subTest(log_format):
                line = self._handler_line(log_format, _failed_record())
                self.assertIn("Traceback", line)
                self.assertNotIn(_EMAIL, line)
                self.assertNotIn(_JWT, line)

    def test_json_redacts_before_encoding(self):
        # Encoded, `"password": "a b"` becomes `\"password\": \"a b\"`,
        # which the quoted-value pattern can't see.
        msg = 'payload {"password": "hunter2 with spaces"}'
        obj = json.loads(self._handler_line("json", _record(msg)))
        self.assertEqual(obj["message"], 'payload {"password": "[REDACTED]"}')

    def test_record_is_left_alone(self):
        record = _record(f"mail to {_EMAIL}")
        self._handler_line("text", record)
        self._handler_line("json", record)
        self.assertEqual(record.getMessage(), f"mail to {_EMAIL}")


class TestCost(unittest.TestCase):
    def test_long_run_without_a_match_is_linear(self):
        # A base64 blob in a logged payload. Before the email pattern was
        # anchored, 160k characters took 50 s.
        import random
        import string
        import time

        rng = random.Random(1)
        alphabet = string.ascii_letters + string.digits + "-_"
        blob = "".join(rng.choice(alphabet) for _ in range(200_000))
        for text in (blob, "a." * 100_000, "x@" + "a." * 100_000):
            started = time.perf_counter()
            redact(text)
            self.assertLess(time.perf_counter() - started, 2.0)


class TestDescribeResponse(unittest.TestCase):
    def test_body_is_reduced_to_its_keys(self):
        # A success-shaped answer the handler turned down for a missing
        # field: the comment text and author must not be logged.
        from django_request_handlers.main_handler import describe_response

        body = {"commentBody": "private", "senderEmail": _EMAIL, "id": 3}
        line = describe_response(body)
        self.assertEqual(line, "keys=['commentBody', 'id', 'senderEmail']")

    def test_error_is_kept(self):
        from django_request_handlers.main_handler import describe_response

        line = describe_response({"error": "403 Client Error: Forbidden for url: x"})
        self.assertEqual(line, "error=403 Client Error: Forbidden for url: x")

    def test_list_is_counted(self):
        from django_request_handlers.main_handler import describe_response

        self.assertEqual(describe_response([{"teamName": "acme"}]), "list of 1")
        self.assertEqual(describe_response(None), "NoneType")


class TestAcknowledge(unittest.TestCase):
    def test_ack_payload_is_not_printed(self):
        # The ack echoes the payload just sent: names, emails, comment text.
        from io import StringIO
        from unittest import mock

        from utils.callback_ack import acknowledge

        with mock.patch("sys.stdout", new=StringIO()) as out:
            acknowledge({"userEmail": _EMAIL, "commentBody": "private"})
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()

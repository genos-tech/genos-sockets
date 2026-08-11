"""RailwayJSONFormatter / make_stream_handler — structured logs for Railway.

Railway stamps every stdout line `info` unless the line is single-line JSON with
a recognised `level` field, so a plain-text `logger.error(...)` reads as INFO in
its Log Explorer. These tests pin the JSON shape, the level mapping, and that
the shared handler factory (used for werkzeug/engineio/socketio in app.py) keeps
each framework logger's name — which the plain JSTFormatter dropped.
"""

import json
import logging
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# make_stream_handler is exercised via the `cl` module reference in
# TestMakeStreamHandler (so its LOG_FORMAT can be toggled), not by name here.
from utils.custom_logger import RailwayJSONFormatter


def _record(level, msg, name="my_logger", exc_info=None):
    return logging.LogRecord(
        name=name, level=level, pathname=__file__, lineno=1,
        msg=msg, args=(), exc_info=exc_info,
    )


class TestRailwayJSONFormatter(unittest.TestCase):
    def setUp(self):
        self.fmt = RailwayJSONFormatter()

    def test_single_line_json_core_fields(self):
        line = self.fmt.format(_record(logging.INFO, "hello"))
        self.assertNotIn("\n", line)
        obj = json.loads(line)
        self.assertEqual(obj["level"], "info")
        self.assertEqual(obj["message"], "hello")
        self.assertEqual(obj["logger"], "my_logger")
        self.assertTrue(obj["timestamp"].endswith("Z"))

    def test_level_mapping(self):
        cases = {
            logging.DEBUG: "debug",
            logging.INFO: "info",
            logging.WARNING: "warn",
            logging.ERROR: "error",
            logging.CRITICAL: "error",
        }
        for level, expected in cases.items():
            obj = json.loads(self.fmt.format(_record(level, "m")))
            self.assertEqual(obj["level"], expected)

    def test_framework_logger_name_preserved(self):
        # The whole point of routing werkzeug/engineio/socketio through this:
        # their identity survives (the old JSTFormatter emitted no name).
        obj = json.loads(self.fmt.format(_record(logging.WARNING, "reconnect", name="engineio")))
        self.assertEqual(obj["logger"], "engineio")
        self.assertEqual(obj["level"], "warn")

    def test_traceback_single_line(self):
        try:
            raise RuntimeError("kaboom")
        except RuntimeError:
            line = self.fmt.format(_record(logging.ERROR, "failed", exc_info=sys.exc_info()))
        self.assertNotIn("\n", line)
        obj = json.loads(line)
        self.assertIn("kaboom", obj["message"])
        self.assertIn("Traceback", obj["message"])

    def test_non_ascii_preserved(self):
        obj = json.loads(self.fmt.format(_record(logging.INFO, "接続しました")))
        self.assertEqual(obj["message"], "接続しました")


class TestMakeStreamHandler(unittest.TestCase):
    def test_json_mode_handler_emits_json(self):
        import utils.custom_logger as cl
        original = cl._LOG_FORMAT
        cl._LOG_FORMAT = "json"
        try:
            handler = cl.make_stream_handler()
            out = handler.format(_record(logging.ERROR, "boom"))
        finally:
            cl._LOG_FORMAT = original
        self.assertEqual(json.loads(out)["level"], "error")

    def test_text_mode_handler_is_plain(self):
        import utils.custom_logger as cl
        original = cl._LOG_FORMAT
        cl._LOG_FORMAT = "text"
        try:
            handler = cl.make_stream_handler()
            out = handler.format(_record(logging.INFO, "hello"))
        finally:
            cl._LOG_FORMAT = original
        self.assertNotIn("{", out)  # JST text format, not JSON
        self.assertIn("hello", out)


if __name__ == "__main__":
    unittest.main()

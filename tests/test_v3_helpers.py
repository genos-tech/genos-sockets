"""Unit tests for `socketio_events_v3/_helpers.py`.

`_helpers` is a pure module — no Django roundtrip, no SocketIO, no I/O — so
these tests exercise the functions directly without the connect harness.

Surface under test:
  * `ok_ack` / `err_ack`        — ack envelope shapes + key-gating rules.
  * `ensure_correlation_id`     — echo a client value vs auto-generate.
  * `room_for_channel/user/team`— exact room-name string formats.
  * `with_ack`                  — pass-through; None→defaulted ok_ack+warning;
                                  BackendError→BACKEND_ERROR; generic→INTERNAL.

Subtle behaviors that are deliberately pinned here:
  * `ok_ack` includes `data` whenever it is not `None` (so `[]`/`{}`/`0`/
    `False` are kept), but drops `correlation_id` on ANY falsy value.
  * `with_ack` keys its default-ok branch on `ack is None`, NOT truthiness —
    a handler returning `{}` is passed through unchanged with no warning.
  * `INTERNAL` hides the underlying exception text; `BACKEND_ERROR` surfaces
    `str(e)`. That asymmetry is intentional (don't leak internals to clients).
"""

import os
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from socketio_events_v3._helpers import (  # noqa: E402
    BackendError,
    ensure_correlation_id,
    err_ack,
    ok_ack,
    room_for_channel,
    room_for_team,
    room_for_user,
    with_ack,
)

_HEX32 = re.compile(r"\A[0-9a-f]{32}\Z")


# ---- ok_ack ----------------------------------------------------------------


class TestOkAck(unittest.TestCase):
    def test_default_is_minimal_ok(self):
        self.assertEqual(ok_ack(), {"ok": True})

    def test_data_included_when_present(self):
        ack = ok_ack(data={"id": "m-1"})
        self.assertEqual(ack, {"ok": True, "data": {"id": "m-1"}})

    def test_correlation_id_included_when_truthy(self):
        ack = ok_ack(correlation_id="corr-9")
        self.assertEqual(ack, {"ok": True, "correlation_id": "corr-9"})

    def test_data_and_correlation_id_together(self):
        ack = ok_ack(data=[1, 2], correlation_id="corr-1")
        self.assertEqual(ack, {"ok": True, "data": [1, 2], "correlation_id": "corr-1"})

    def test_empty_collection_data_is_kept_only_none_is_dropped(self):
        # Rule is `data is not None`, not truthiness: falsy-but-not-None data
        # must survive (an empty list is a meaningful payload).
        self.assertEqual(ok_ack(data=[]), {"ok": True, "data": []})
        self.assertEqual(ok_ack(data={}), {"ok": True, "data": {}})
        self.assertEqual(ok_ack(data=0), {"ok": True, "data": 0})
        self.assertEqual(ok_ack(data=False), {"ok": True, "data": False})
        # ...but explicit None drops the key entirely.
        self.assertNotIn("data", ok_ack(data=None))

    def test_falsy_correlation_id_is_dropped(self):
        # Rule is `if correlation_id` (truthiness): empty string / None dropped.
        self.assertNotIn("correlation_id", ok_ack(correlation_id=""))
        self.assertNotIn("correlation_id", ok_ack(correlation_id=None))


# ---- err_ack ---------------------------------------------------------------


class TestErrAck(unittest.TestCase):
    def test_minimal_failure_shape(self):
        ack = err_ack("FORBIDDEN", "no access")
        self.assertEqual(ack, {"ok": False, "code": "FORBIDDEN", "message": "no access"})

    def test_correlation_id_included_when_truthy(self):
        ack = err_ack("BACKEND_ERROR", "boom", correlation_id="corr-2")
        self.assertEqual(
            ack,
            {
                "ok": False,
                "code": "BACKEND_ERROR",
                "message": "boom",
                "correlation_id": "corr-2",
            },
        )

    def test_falsy_correlation_id_is_dropped(self):
        self.assertNotIn("correlation_id", err_ack("X", "y", correlation_id=""))
        self.assertNotIn("correlation_id", err_ack("X", "y", correlation_id=None))

    def test_code_and_message_always_present(self):
        # Even with empty strings, code/message keys are present (no gating).
        ack = err_ack("", "")
        self.assertIn("code", ack)
        self.assertIn("message", ack)
        self.assertFalse(ack["ok"])


# ---- ensure_correlation_id -------------------------------------------------


class TestEnsureCorrelationId(unittest.TestCase):
    def test_echoes_client_supplied_value(self):
        self.assertEqual(ensure_correlation_id({"correlation_id": "client-7"}), "client-7")

    def test_generates_when_key_missing(self):
        cid = ensure_correlation_id({})
        self.assertIsInstance(cid, str)
        self.assertRegex(cid, _HEX32)

    def test_generates_when_value_empty_string(self):
        # `if not cid` — an empty string is treated as missing, NOT echoed.
        cid = ensure_correlation_id({"correlation_id": ""})
        self.assertNotEqual(cid, "")
        self.assertRegex(cid, _HEX32)

    def test_generates_when_value_none(self):
        cid = ensure_correlation_id({"correlation_id": None})
        self.assertRegex(cid, _HEX32)

    def test_handles_none_payload(self):
        # `(payload or {})` — None payload must not raise.
        cid = ensure_correlation_id(None)
        self.assertRegex(cid, _HEX32)

    def test_generated_ids_are_unique(self):
        self.assertNotEqual(ensure_correlation_id({}), ensure_correlation_id({}))

    def test_generate_path_uses_uuid4_hex(self):
        with patch("socketio_events_v3._helpers.uuid.uuid4") as mock_uuid:
            mock_uuid.return_value.hex = "deadbeef"
            self.assertEqual(ensure_correlation_id({}), "deadbeef")
            mock_uuid.assert_called_once()

    def test_echo_path_does_not_call_uuid(self):
        with patch("socketio_events_v3._helpers.uuid.uuid4") as mock_uuid:
            self.assertEqual(ensure_correlation_id({"correlation_id": "x"}), "x")
            mock_uuid.assert_not_called()


# ---- room name builders ----------------------------------------------------


class TestRoomNames(unittest.TestCase):
    def test_room_for_channel_format(self):
        self.assertEqual(room_for_channel(2, "c-1"), "channel:2:c-1")

    def test_room_for_channel_interpolates_kind_and_id_verbatim(self):
        # Kind is interpolated as-is (int 1=DM ... 4=MDM); no normalization.
        self.assertEqual(room_for_channel(1, "abc"), "channel:1:abc")
        self.assertEqual(room_for_channel(4, "uuid-xyz"), "channel:4:uuid-xyz")

    def test_room_for_user_format(self):
        self.assertEqual(room_for_user("u1"), "user:u1")

    def test_room_for_team_format(self):
        self.assertEqual(room_for_team("t1"), "team:t1")


# ---- with_ack decorator ----------------------------------------------------


class TestWithAck(unittest.TestCase):
    def test_passes_through_returned_ack_unchanged(self):
        sentinel = {"ok": True, "data": {"id": "m-1"}, "correlation_id": "c-9"}

        @with_ack("message.send")
        def handler(payload):
            return sentinel

        self.assertIs(handler({"correlation_id": "c-9"}), sentinel)

    def test_passes_payload_into_handler(self):
        seen = {}

        @with_ack("evt")
        def handler(payload):
            seen["payload"] = payload
            return ok_ack()

        handler({"channel_id": "c-1", "correlation_id": "z"})
        self.assertEqual(seen["payload"], {"channel_id": "c-1", "correlation_id": "z"})

    def test_none_payload_is_coerced_to_empty_dict(self):
        # `payload = payload or {}` — calling wrapped with no/None payload must
        # not raise inside the handler's `.get`.
        seen = {}

        @with_ack("evt")
        def handler(payload):
            seen["payload"] = payload
            return ok_ack()

        handler(None)
        self.assertEqual(seen["payload"], {})

    def test_wrapped_handler_callable_without_arg(self):
        # `def wrapped(payload=None)` — SocketIO may invoke with no positional.
        @with_ack("evt")
        def handler(payload):
            return ok_ack(correlation_id=payload.get("correlation_id"))

        ack = handler()
        self.assertEqual(ack, {"ok": True})

    @patch("socketio_events_v3._helpers.logger")
    def test_none_return_defaults_to_ok_ack_with_warning(self, mock_logger):
        @with_ack("message.send")
        def handler(payload):
            return None  # forgot to return an ack

        ack = handler({"correlation_id": "corr-none"})
        self.assertEqual(ack, {"ok": True, "correlation_id": "corr-none"})
        mock_logger.warning.assert_called_once()
        # The event name is named in the warning so the offending handler is
        # identifiable from the log line alone.
        self.assertIn("message.send", mock_logger.warning.call_args[0][0])
        mock_logger.error.assert_not_called()

    @patch("socketio_events_v3._helpers.logger")
    def test_none_return_without_correlation_id_still_ok(self, mock_logger):
        @with_ack("evt")
        def handler(payload):
            return None

        ack = handler({})
        # No correlation_id supplied → ok_ack drops the key.
        self.assertEqual(ack, {"ok": True})
        mock_logger.warning.assert_called_once()

    @patch("socketio_events_v3._helpers.logger")
    def test_empty_dict_return_is_passed_through_not_defaulted(self, mock_logger):
        # The default-ok branch keys on `ack is None`, NOT falsiness. A handler
        # returning `{}` (falsy, but not None) must pass through verbatim with
        # no warning.
        @with_ack("evt")
        def handler(payload):
            return {}

        ack = handler({"correlation_id": "c"})
        self.assertEqual(ack, {})
        mock_logger.warning.assert_not_called()

    @patch("socketio_events_v3._helpers.logger")
    def test_falsy_nondict_return_is_passed_through(self, mock_logger):
        # Any non-None return is passed through (here: `False`).
        @with_ack("evt")
        def handler(payload):
            return False

        self.assertIs(handler({}), False)
        mock_logger.warning.assert_not_called()

    @patch("socketio_events_v3._helpers.logger")
    def test_backend_error_becomes_backend_error_ack(self, mock_logger):
        @with_ack("message.send")
        def handler(payload):
            raise BackendError("500: boom")

        ack = handler({"correlation_id": "corr-be"})
        self.assertEqual(
            ack,
            {
                "ok": False,
                "code": "BACKEND_ERROR",
                "message": "500: boom",  # str(e) is surfaced to the client
                "correlation_id": "corr-be",
            },
        )
        mock_logger.warning.assert_called_once()
        mock_logger.error.assert_not_called()

    @patch("socketio_events_v3._helpers.logger")
    def test_backend_error_without_correlation_id(self, mock_logger):
        @with_ack("evt")
        def handler(payload):
            raise BackendError("nope")

        ack = handler({})
        self.assertEqual(ack, {"ok": False, "code": "BACKEND_ERROR", "message": "nope"})

    @patch("socketio_events_v3._helpers.logger")
    def test_backend_error_ack_says_who_refused_when_it_is_known(self, mock_logger):
        for api_refusal in (True, False):
            with self.subTest(api_refusal=api_refusal):

                @with_ack("message.send")
                def handler(payload):
                    raise BackendError("403: no", api_refusal=api_refusal)

                self.assertIs(handler({})["api_refusal"], api_refusal)

    @patch("socketio_events_v3._helpers.logger")
    def test_generic_exception_becomes_internal_ack_and_hides_detail(self, mock_logger):
        @with_ack("message.send")
        def handler(payload):
            raise ValueError("kaboom secret detail")

        ack = handler({"correlation_id": "corr-int"})
        self.assertEqual(
            ack,
            {
                "ok": False,
                "code": "INTERNAL",
                "message": "Internal server error.",
                "correlation_id": "corr-int",
            },
        )
        # Underlying exception text must NOT leak to the client.
        self.assertNotIn("kaboom", ack["message"])
        # Generic exceptions log at error level (with traceback), not warning.
        mock_logger.error.assert_called_once()
        mock_logger.warning.assert_not_called()

    @patch("socketio_events_v3._helpers.logger")
    def test_keyerror_subclass_of_exception_also_internal(self, mock_logger):
        # Anything that isn't a BackendError funnels to INTERNAL.
        @with_ack("evt")
        def handler(payload):
            raise KeyError("missing")

        ack = handler({})
        self.assertEqual(ack["code"], "INTERNAL")
        self.assertEqual(ack["message"], "Internal server error.")
        mock_logger.error.assert_called_once()

    def test_functools_wraps_preserves_handler_name(self):
        @with_ack("evt")
        def handle_message_send(payload):
            return ok_ack()

        self.assertEqual(handle_message_send.__name__, "handle_message_send")


if __name__ == "__main__":
    unittest.main()

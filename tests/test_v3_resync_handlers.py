"""Tests for the v3 `resync` reconnect-replay handler.

Two layers under test:

  1. Pure helpers (no Flask context, no mocks):
       - `_earlier(ts_a, ts_b)` — picks the lexicographically smaller ISO
         timestamp; treats falsy (None / "") as "use the other one".
       - `_merge_envelope_per_channel(messages_env, threads_env)` — folds
         the two endpoint payloads for one channel into a single resync
         envelope: server_time = earlier, force_full_reload = OR,
         deletes = set-union, and crucially the threads endpoint's
         `data.messages` is *renamed* to `data.thread_messages`.

  2. The `resync` socketio event:
       - `channel_ids` must be a list (a truthy non-list → VALIDATION_FAILED).
       - more than 200 channel_ids → VALIDATION_FAILED (cap of 200).
       - a per-channel BackendError lands in `errors` and DOES NOT fail the
         whole batch — the overall ack stays `ok=True`.

Patch rule: every v3 handler binds `django_call` into its own module, so we
patch `socketio_events_v3.resync_handlers.django_call` to drive the resync
fetches, and `socketio_events_v3.connect_handlers.django_call` (via
`connect_dispatch`) so the client can connect in the first place.
"""

import unittest
from unittest.mock import patch

from socketio_events_v3._helpers import BackendError
from socketio_events_v3.resync_handlers import (
    MAX_CHANNELS_PER_RESYNC,
    _earlier,
    _merge_envelope_per_channel,
)

from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect


# ---- Pure helper: _earlier -------------------------------------------------


class TestEarlier(unittest.TestCase):
    """`_earlier` returns the lexicographically smaller of two ISO strings,
    treating a falsy value as "the other one wins"."""

    def test_a_before_b_returns_a(self):
        a = "2026-05-29T09:00:00Z"
        b = "2026-05-29T10:00:00Z"
        self.assertEqual(_earlier(a, b), a)

    def test_b_before_a_returns_b(self):
        a = "2026-05-29T10:00:00Z"
        b = "2026-05-29T09:00:00Z"
        self.assertEqual(_earlier(a, b), b)

    def test_equal_returns_that_value(self):
        ts = "2026-05-29T10:00:00Z"
        self.assertEqual(_earlier(ts, ts), ts)

    def test_a_none_returns_b(self):
        b = "2026-05-29T10:00:00Z"
        self.assertEqual(_earlier(None, b), b)

    def test_b_none_returns_a(self):
        a = "2026-05-29T10:00:00Z"
        self.assertEqual(_earlier(a, None), a)

    def test_both_none_returns_none(self):
        self.assertIsNone(_earlier(None, None))

    def test_empty_string_is_falsy_other_wins(self):
        # "" is falsy → the `if not ts_a` branch fires and returns ts_b
        # WITHOUT doing a lexicographic compare (an empty string would
        # otherwise sort *before* any real timestamp).
        b = "2026-05-29T10:00:00Z"
        self.assertEqual(_earlier("", b), b)
        self.assertEqual(_earlier(b, ""), b)


# ---- Pure helper: _merge_envelope_per_channel ------------------------------


class TestMergeEnvelopePerChannel(unittest.TestCase):
    """Folds the `/messages/` and `/threads/` envelopes for one channel into
    a single resync envelope the client unpacks in `applyResyncBatch`."""

    def test_server_time_is_earlier_of_the_two(self):
        merged = _merge_envelope_per_channel(
            {"server_time": "2026-05-29T10:00:00Z", "data": {}},
            {"server_time": "2026-05-29T09:00:00Z", "data": {}},
        )
        self.assertEqual(merged["server_time"], "2026-05-29T09:00:00Z")

    def test_force_full_reload_is_or_true_when_messages_true(self):
        merged = _merge_envelope_per_channel(
            {"server_time": "t", "force_full_reload": True, "data": {}},
            {"server_time": "t", "force_full_reload": False, "data": {}},
        )
        self.assertTrue(merged["force_full_reload"])

    def test_force_full_reload_is_or_true_when_threads_true(self):
        merged = _merge_envelope_per_channel(
            {"server_time": "t", "force_full_reload": False, "data": {}},
            {"server_time": "t", "force_full_reload": True, "data": {}},
        )
        self.assertTrue(merged["force_full_reload"])

    def test_force_full_reload_is_false_when_both_false(self):
        merged = _merge_envelope_per_channel(
            {"server_time": "t", "force_full_reload": False, "data": {}},
            {"server_time": "t", "force_full_reload": False, "data": {}},
        )
        self.assertFalse(merged["force_full_reload"])

    def test_messages_and_threads_keys_are_remapped(self):
        # The threads endpoint returns its replies under `data.messages`;
        # the merge RENAMES them to `data.thread_messages`. The top-level
        # `/messages/` payload stays under `data.messages`. This remap is
        # the most error-prone part of the merge.
        msgs = [{"id": "top-1"}, {"id": "top-2"}]
        thrd = [{"id": "reply-1"}]
        merged = _merge_envelope_per_channel(
            {"server_time": "t", "data": {"messages": msgs}},
            {"server_time": "t", "data": {"messages": thrd}},
        )
        self.assertEqual(merged["data"]["messages"], msgs)
        self.assertEqual(merged["data"]["thread_messages"], thrd)

    def test_deletes_is_union_of_both(self):
        # deletes is `list({set-union})`, so order is NON-deterministic —
        # assert on the set, never on a fixed list order.
        merged = _merge_envelope_per_channel(
            {"server_time": "t", "data": {"deletes": ["d-1", "d-2"]}},
            {"server_time": "t", "data": {"deletes": ["d-2", "d-3"]}},
        )
        self.assertEqual(set(merged["data"]["deletes"]), {"d-1", "d-2", "d-3"})

    def test_both_none_yields_empty_envelope(self):
        merged = _merge_envelope_per_channel(None, None)
        self.assertIsNone(merged["server_time"])
        self.assertFalse(merged["force_full_reload"])
        self.assertEqual(merged["data"]["messages"], [])
        self.assertEqual(merged["data"]["thread_messages"], [])
        self.assertEqual(merged["data"]["deletes"], [])

    def test_missing_data_keys_default_to_empty_lists(self):
        # Envelopes present but their `data` dicts lack the list keys.
        merged = _merge_envelope_per_channel(
            {"server_time": "t", "data": {}},
            {"server_time": "t", "data": {}},
        )
        self.assertEqual(merged["data"]["messages"], [])
        self.assertEqual(merged["data"]["thread_messages"], [])
        self.assertEqual(merged["data"]["deletes"], [])


# ---- The `resync` socketio event -------------------------------------------


def _resync_dispatch(*, messages_by_channel=None, threads_by_channel=None):
    """Build a `django_call` side_effect for the resync handler that
    dispatches on `/messages/` vs `/threads/` and keys on the channel id.

    Maps default to an empty delta envelope; map a channel id to a
    `BackendError` to simulate a per-channel fetch failure.
    """
    messages_by_channel = messages_by_channel or {}
    threads_by_channel = threads_by_channel or {}
    _empty = {"server_time": "2026-05-29T10:00:00Z", "data": {"messages": [], "deletes": []}}

    def _call(access_token=None, method=None, url=None, data=None, queries=None):
        u = url or ""
        cid = u.split("/channels/")[1].split("/")[0]
        table = messages_by_channel if "/messages/" in u else threads_by_channel
        val = table.get(cid, _empty)
        if isinstance(val, Exception):
            raise val
        return val

    return _call


class TestResyncEvent(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.resync_handlers.django_call")
    def test_happy_path_merges_per_channel_into_ack(self, mock_resync, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        mock_resync.side_effect = _resync_dispatch(
            messages_by_channel={
                "c-1": {
                    "server_time": "2026-05-29T10:00:00Z",
                    "data": {"messages": [{"id": "top-1"}], "deletes": []},
                }
            },
            threads_by_channel={
                "c-1": {
                    "server_time": "2026-05-29T09:30:00Z",
                    "data": {"messages": [{"id": "reply-1"}], "deletes": []},
                }
            },
        )
        client = v3_connect(self.sio, self.app)
        self.assertTrue(client.is_connected("/v3"))

        ack = client.emit(
            "resync",
            {
                "channel_ids": ["c-1"],
                "since": "2026-05-29T09:00:00Z",
                "correlation_id": "rs-1",
            },
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "rs-1")
        self.assertEqual(ack["data"]["errors"], [])
        channels = ack["data"]["channels"]
        self.assertEqual(len(channels), 1)
        self.assertEqual(channels[0]["channel_id"], "c-1")
        env = channels[0]["envelope"]
        # server_time = earlier of the two endpoint times.
        self.assertEqual(env["server_time"], "2026-05-29T09:30:00Z")
        self.assertEqual(env["data"]["messages"], [{"id": "top-1"}])
        self.assertEqual(env["data"]["thread_messages"], [{"id": "reply-1"}])
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.resync_handlers.django_call")
    def test_channel_ids_not_a_list_is_validation_failed(self, mock_resync, mock_connect):
        # `payload.get("channel_ids") or []` collapses falsy values to [],
        # so the only way to hit the not-a-list branch is a TRUTHY non-list.
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "resync",
            {"channel_ids": "c-1", "correlation_id": "rs-bad"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("channel_ids", ack["message"])
        self.assertIn("list", ack["message"])
        self.assertEqual(ack["correlation_id"], "rs-bad")
        # Validation runs before any fetch — Django was never touched.
        mock_resync.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.resync_handlers.django_call")
    def test_empty_channel_ids_passes_validation(self, mock_resync, mock_connect):
        # Falsy channel_ids ([] / missing) collapse to [] and PASS — they
        # are not "not a list". The ack is a clean empty success.
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "resync",
            {"channel_ids": [], "correlation_id": "rs-empty"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["data"]["channels"], [])
        self.assertEqual(ack["data"]["errors"], [])
        mock_resync.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.resync_handlers.django_call")
    def test_over_cap_is_validation_failed(self, mock_resync, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        client = v3_connect(self.sio, self.app)

        too_many = [f"c-{i}" for i in range(MAX_CHANNELS_PER_RESYNC + 1)]
        ack = client.emit(
            "resync",
            {"channel_ids": too_many, "correlation_id": "rs-cap"},
            namespace="/v3",
            callback=True,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["code"], "VALIDATION_FAILED")
        self.assertIn("cap of 200", ack["message"])
        self.assertEqual(ack["correlation_id"], "rs-cap")
        # Cap check is before any fetch.
        mock_resync.assert_not_called()
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.resync_handlers.django_call")
    def test_exactly_at_cap_is_allowed(self, mock_resync, mock_connect):
        # The cap is `> 200`, so exactly 200 ids is allowed and fetched.
        mock_connect.side_effect = connect_dispatch(channels=[])
        mock_resync.side_effect = _resync_dispatch()
        client = v3_connect(self.sio, self.app)

        at_cap = [f"c-{i}" for i in range(MAX_CHANNELS_PER_RESYNC)]
        ack = client.emit(
            "resync",
            {"channel_ids": at_cap, "correlation_id": "rs-atcap"},
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(len(ack["data"]["channels"]), MAX_CHANNELS_PER_RESYNC)
        self.assertEqual(ack["data"]["errors"], [])
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.resync_handlers.django_call")
    def test_per_channel_backend_error_lands_in_errors_not_crash(self, mock_resync, mock_connect):
        # c-1 fetches fine; c-2's `/messages/` fetch raises BackendError.
        # The handler catches it per-channel: overall ack stays ok=True,
        # c-1 is in `channels`, c-2 is in `errors`. NEVER a BACKEND_ERROR ack.
        mock_connect.side_effect = connect_dispatch(channels=[])
        mock_resync.side_effect = _resync_dispatch(
            messages_by_channel={
                "c-1": {
                    "server_time": "2026-05-29T10:00:00Z",
                    "data": {"messages": [{"id": "m-1"}], "deletes": []},
                },
                "c-2": BackendError("500: c-2 broke"),
            },
        )
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "resync",
            {
                "channel_ids": ["c-1", "c-2"],
                "since": "2026-05-29T09:00:00Z",
                "correlation_id": "rs-partial",
            },
            namespace="/v3",
            callback=True,
        )
        # Partial failure does NOT fail the batch.
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["correlation_id"], "rs-partial")

        channels = ack["data"]["channels"]
        errors = ack["data"]["errors"]
        self.assertEqual([c["channel_id"] for c in channels], ["c-1"])
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["channel_id"], "c-2")
        self.assertIn("c-2 broke", errors[0]["error"])
        client.disconnect(namespace="/v3")

    @patch("socketio_events_v3.connect_handlers.django_call")
    @patch("socketio_events_v3.resync_handlers.django_call")
    def test_correlation_id_autogenerated_when_omitted(self, mock_resync, mock_connect):
        mock_connect.side_effect = connect_dispatch(channels=[])
        mock_resync.side_effect = _resync_dispatch()
        client = v3_connect(self.sio, self.app)

        ack = client.emit(
            "resync",
            {"channel_ids": ["c-1"]},  # no correlation_id supplied
            namespace="/v3",
            callback=True,
        )
        self.assertTrue(ack["ok"])
        # A correlation_id is auto-generated and echoed so the FE can track it.
        self.assertIn("correlation_id", ack)
        self.assertTrue(ack["correlation_id"])
        client.disconnect(namespace="/v3")


if __name__ == "__main__":
    unittest.main()

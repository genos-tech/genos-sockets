"""A reconnect asks the API about the chats that changed, not about every chat (MIP-2734).

Before: every reconnect (and every `resync` event) made two calls per chat, one chat after another, to find
that most of them had nothing. Now one `GET api/v3/channels/changed/?since=` names the chats with anything
newer, and only those are asked about. The rule that keeps this safe is the other half of these tests: if
the answer is odd, "all", or an older API that has no such endpoint (404), EVERY chat is asked about, as
before; if the call FAILS (timeout, 5xx, 429) none is, and the client asks again later (MIP-2888); and a chat the API does not list as the caller's still goes to its own view (whose 404 is the answer).
"""

import unittest
from unittest.mock import patch

from socketio_events_v3._helpers import BackendError
from tests._v3_harness import create_v3_app, v3_connect

SINCE = "2026-05-29T09:00:00Z"
AS_OF = "2026-05-29T10:00:00Z"
EMPTY = {"server_time": AS_OF, "data": {"messages": [], "deletes": []}}
FAILURES = (
    "Network error contacting Django: Read timed out. (read timeout=10)",
    "500: boom",
    "503: unavailable",
    "429: Request was throttled.",
)
CHANGED_URL = "api/v3/channels/changed/"


def dispatcher(*, changed, channels=(), messages=None, log=None):
    """A `django_call` double. `changed` is the answer to channels/changed (a dict, or an Exception to raise);
    `log` collects the URLs asked about, so a test can say which chats were fetched."""
    messages = messages or {}

    def _call(access_token=None, method=None, url=None, data=None, queries=None):
        u = url or ""
        if log is not None:
            log.append(u)
        if "user/me" in u:
            return {"id": "u1"}
        if "getMyTeams" in u:
            return [{"teamId": "t1"}]
        if u == CHANGED_URL:
            if isinstance(changed, Exception):
                raise changed
            return changed
        if "/messages/" in u or "/threads/" in u:
            cid = u.split("/channels/")[1].split("/")[0]
            return messages.get(cid, EMPTY) if "/messages/" in u else EMPTY
        return {"channels": [{"id": c, "kind": 2} for c in channels]}

    return _call


def fetched(log):
    """Channel ids whose delta was fetched, in order, once per chat."""
    seen = []
    for u in log:
        if "/messages/" in u:
            seen.append(u.split("/channels/")[1].split("/")[0])
    return seen


def answer(changed, known, server_time=AS_OF, all_=False):
    return {
        "server_time": server_time,
        "all": all_,
        "channel_ids": list(changed),
        "known_ids": list(known),
    }


class ConnectReplaysOnlyChangedChats(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()
        self.chats = ["c-1", "c-2", "c-3", "c-4"]

    def _connect(self, **kw):
        log = []
        with patch("socketio_events_v3.connect_handlers.django_call") as call:
            call.side_effect = dispatcher(channels=self.chats, log=log, **kw)
            client = v3_connect(self.sio, self.app, query=f"userId=u1&teamId=t1&since={SINCE}")
            received = client.get_received(namespace="/v3")
            client.disconnect(namespace="/v3")
        return log, received

    def test_only_the_changed_chat_is_fetched_and_replayed(self):
        log, received = self._connect(
            changed=answer(["c-3"], self.chats),
            messages={
                "c-3": {"server_time": AS_OF, "data": {"messages": [{"id": "m"}], "deletes": []}}
            },
        )
        self.assertEqual(fetched(log), ["c-3"])
        batches = [m["args"][0]["channel_id"] for m in received if m["name"] == "resync.batch"]
        self.assertEqual(batches, ["c-3"])

    def test_nothing_changed_means_no_per_chat_call_at_all(self):
        log, _ = self._connect(changed=answer([], self.chats))
        self.assertEqual(fetched(log), [])
        self.assertEqual(log.count(CHANGED_URL), 1)

    def test_a_chat_the_api_does_not_know_is_still_asked_about(self):
        # c-4 is joined (the list says so) but absent from known_ids: not trusted to be unchanged.
        log, _ = self._connect(changed=answer([], ["c-1", "c-2", "c-3"]))
        self.assertEqual(fetched(log), ["c-4"])

    def test_every_chat_is_fetched_when_the_answer_cannot_be_used(self):
        for name, changed in {
            "all": answer([], self.chats, all_=True),  # trusted, it would skip every chat
            "no endpoint (older API)": BackendError("404: not found"),
            "an odd shape": {"channels": []},
            "no server_time": answer(["c-1"], self.chats, server_time=""),
            "not a dict": ["c-1"],
        }.items():
            with self.subTest(case=name):
                log, _ = self._connect(changed=changed)
                self.assertEqual(fetched(log), self.chats)


    def test_a_failing_api_is_not_asked_about_every_chat(self):
        for err in FAILURES:
            with self.subTest(err=err):
                log, received = self._connect(changed=BackendError(err))
                self.assertEqual(fetched(log), [])
                stale = [m["args"][0]["channel_id"] for m in received if m["name"] == "resync.error"]
                self.assertEqual(stale, self.chats)


class ResyncEventSkipsUnchangedChats(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

    def _resync(self, ids, *, changed, messages=None):
        log = []
        with (
            patch("socketio_events_v3.connect_handlers.django_call") as connect,
            patch("socketio_events_v3.resync_handlers.django_call") as call,
        ):
            connect.side_effect = dispatcher(changed=EMPTY, channels=[])
            call.side_effect = dispatcher(changed=changed, messages=messages, log=log)
            client = v3_connect(self.sio, self.app)
            ack = client.emit(
                "resync",
                {"channel_ids": ids, "since": SINCE, "correlation_id": "rs"},
                namespace="/v3",
                callback=True,
            )
            client.disconnect(namespace="/v3")
        return log, ack

    def test_an_unchanged_chat_gets_an_empty_envelope_without_a_call(self):
        log, ack = self._resync(
            ["c-1", "c-2"],
            changed=answer(["c-2"], ["c-1", "c-2"]),
            messages={
                "c-2": {"server_time": AS_OF, "data": {"messages": [{"id": "m"}], "deletes": []}}
            },
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(fetched(log), ["c-2"])
        by_id = {c["channel_id"]: c["envelope"] for c in ack["data"]["channels"]}
        self.assertEqual(
            by_id["c-1"],
            {
                "server_time": AS_OF,
                "force_full_reload": False,
                "data": {"messages": [], "thread_messages": [], "deletes": []},
            },
        )
        self.assertEqual(by_id["c-2"]["data"]["messages"], [{"id": "m"}])
        self.assertEqual(ack["data"]["errors"], [])

    def test_a_failing_api_gets_one_call_and_an_error_ack(self):
        for err in FAILURES:
            with self.subTest(err=err):
                log, ack = self._resync(["c-1", "c-2"], changed=BackendError(err))
                self.assertEqual(log, [CHANGED_URL])
                self.assertFalse(ack["ok"])
                self.assertEqual(ack["code"], "BACKEND_ERROR")

    def test_a_missing_endpoint_still_asks_about_every_chat(self):
        log, ack = self._resync(["c-1", "c-2"], changed=BackendError("404: Not found."))
        self.assertEqual(fetched(log), ["c-1", "c-2"])
        self.assertTrue(ack["ok"])

    def test_a_chat_that_is_not_the_callers_still_reaches_its_own_404(self):
        # The per-chat view is asked, so its error lands in `errors` exactly as it did before.
        log = []
        with (
            patch("socketio_events_v3.connect_handlers.django_call") as connect,
            patch("socketio_events_v3.resync_handlers.django_call") as call,
        ):
            connect.side_effect = dispatcher(changed=EMPTY, channels=[])

            def _call(access_token=None, method=None, url=None, data=None, queries=None):
                log.append(url)
                if url == CHANGED_URL:
                    return answer([], ["c-1"])
                raise BackendError("404: Channel not found.")

            call.side_effect = _call
            client = v3_connect(self.sio, self.app)
            ack = client.emit(
                "resync",
                {"channel_ids": ["gone"], "since": SINCE, "correlation_id": "rs"},
                namespace="/v3",
                callback=True,
            )
            client.disconnect(namespace="/v3")
        self.assertTrue(ack["ok"])
        self.assertEqual([e["channel_id"] for e in ack["data"]["errors"]], ["gone"])
        self.assertEqual(ack["data"]["channels"], [])

    def test_no_since_means_no_changed_call_and_every_chat_is_fetched(self):
        log = []
        with (
            patch("socketio_events_v3.connect_handlers.django_call") as connect,
            patch("socketio_events_v3.resync_handlers.django_call") as call,
        ):
            connect.side_effect = dispatcher(changed=EMPTY, channels=[])
            call.side_effect = dispatcher(changed=answer([], ["c-1"]), log=log)
            client = v3_connect(self.sio, self.app)
            client.emit(
                "resync",
                {"channel_ids": ["c-1"], "correlation_id": "rs"},
                namespace="/v3",
                callback=True,
            )
            client.disconnect(namespace="/v3")
        self.assertNotIn(CHANGED_URL, log)
        self.assertEqual(fetched(log), ["c-1"])

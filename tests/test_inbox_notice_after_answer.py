"""The requester's notice after an Approve or Reject (MIP-3473).

genos-api says `answeredNow: false` when the call did not answer the request (it was answered
before), and the requester is then not told. The requester's live notice goes under the notice's
own Inbox id, the one their next sync reads. A notice that genos-api does not take does not stop
the handler: the approver gets the answered card, and their client is told.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from socketio_events.reject_request_handlers import register_reject_request_events
from tests.test_inbox_refused_update import (
    APPROVALS,
    NOTICE,
    REFUSED,
    REJECTIONS,
    run_inbox_event,
)

REJECT_MODULE = "socketio_events.reject_request_handlers"


def card(status, **extra):
    return {
        "item_body": [],
        "item_type": 1,
        "is_read": True,
        "request_status": status,
        "ts_created_at": "t",
        "sender": "requester",
        **extra,
    }


def recipients(send):
    return [c.kwargs["to"] for c in send.call_args_list]


def sent_ids(send):
    return {c.kwargs["to"]: c.args[0]["data"]["itemId"] for c in send.call_args_list}


def calls(http):
    return [(c.kwargs["method"].value, c.kwargs["url"]) for c in http.call_args_list]


class NoticeAfterAnswerTest(unittest.TestCase):
    def _assert_told(self, received, nudged):
        self.assertEqual([m["name"] for m in received], ["request_error"])
        self.assertEqual(received[0]["args"][0]["itemId"], 7)
        self.assertEqual([m["name"] for m in nudged], ["inbox.changed"])

    def test_an_approval_that_answered_nothing_tells_nobody_else(self):
        for event, module, register, approved in APPROVALS:
            with self.subTest(event=event):
                send, http, received, nudged = run_inbox_event(
                    event, module, register, [{**approved, "answeredNow": False}, card("approved")]
                )

                self.assertEqual(recipients(send), ["u1"])
                self.assertNotIn(("POST", "inbox/"), calls(http))
                self.assertEqual((received, nudged), ([], []))

    def test_an_approval_of_a_rejected_request_sends_no_notice(self):
        for event, module, register, approved in APPROVALS:
            with self.subTest(event=event):
                send, http, received, nudged = run_inbox_event(
                    event, module, register, [{**approved, "answeredNow": False}, REFUSED]
                )

                send.assert_not_called()
                self.assertNotIn(("POST", "inbox/"), calls(http))
                self._assert_told(received, nudged)

    def test_an_approval_that_answered_the_request_tells_the_requester(self):
        for event, module, register, approved in APPROVALS:
            with self.subTest(event=event):
                send, _, received, _ = run_inbox_event(
                    event,
                    module,
                    register,
                    [{**approved, "answeredNow": True}, NOTICE, card("approved")],
                )

                self.assertEqual(recipients(send), ["requester", "u1"])
                self.assertEqual(received, [])

    def test_the_requesters_notice_goes_under_its_own_id(self):
        for event, module, register, approved in APPROVALS:
            with self.subTest(event=event):
                send, _, _, _ = run_inbox_event(
                    event, module, register, [approved, NOTICE, card("approved")]
                )

                self.assertEqual(sent_ids(send), {"requester": 99, "u1": 7})
        for event in REJECTIONS:
            with self.subTest(event=event):
                send, _, _, _ = run_inbox_event(
                    event,
                    REJECT_MODULE,
                    register_reject_request_events,
                    [card("rejected"), NOTICE],
                )

                self.assertEqual(sent_ids(send), {"requester": 99, "u1": 7})

    def test_a_failed_notice_after_an_approval_still_sends_the_card(self):
        for event, module, register, approved in APPROVALS:
            with self.subTest(event=event):
                send, http, received, nudged = run_inbox_event(
                    event, module, register, [approved, REFUSED, card("approved")]
                )

                self.assertEqual(recipients(send), ["u1"])
                self.assertEqual(send.call_args.args[0]["data"]["requestStatus"], "approved")
                self.assertEqual(calls(http)[-1], ("PUT", "inbox/"))
                self._assert_told(received, nudged)

    def test_a_rejection_that_answered_nothing_sends_the_card_and_no_notice(self):
        for event in REJECTIONS:
            with self.subTest(event=event):
                send, http, received, _ = run_inbox_event(
                    event,
                    REJECT_MODULE,
                    register_reject_request_events,
                    [card("rejected", answeredNow=False)],
                )

                self.assertEqual(recipients(send), ["u1"])
                self.assertEqual(calls(http), [("PUT", "inbox/")])
                self.assertEqual(received, [])

    def test_a_rejection_that_answered_the_request_tells_the_requester(self):
        for event in REJECTIONS:
            with self.subTest(event=event):
                send, _, received, _ = run_inbox_event(
                    event,
                    REJECT_MODULE,
                    register_reject_request_events,
                    [card("rejected", answeredNow=True), NOTICE],
                )

                self.assertEqual(recipients(send), ["u1", "requester"])
                self.assertEqual(received, [])

    def test_a_failed_notice_after_a_rejection_does_not_raise(self):
        for event in REJECTIONS:
            with self.subTest(event=event):
                send, _, received, nudged = run_inbox_event(
                    event,
                    REJECT_MODULE,
                    register_reject_request_events,
                    [card("rejected"), REFUSED],
                )

                self.assertEqual(recipients(send), ["u1"])
                self._assert_told(received, nudged)


if __name__ == "__main__":
    unittest.main()

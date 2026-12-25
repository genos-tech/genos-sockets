"""Ids in event payloads: what is accepted and what is refused.

The transport is replaced, not `django_call`, so the address is the one `requests` really builds.
"""

import io
import json
import os
import re
import unittest
from unittest import mock
from urllib.parse import urlsplit

from requests.adapters import BaseAdapter
from requests.models import Response

import socketio_events_v3._http as _http
from socketio_events_v3._helpers import BackendError
from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect

CHANNEL = "11111111-1111-4111-8111-111111111111"
OTHER = "99999999-9999-4999-8999-999999999999"
ONE_LEVEL_DOWN = f"{CHANNEL}/members"
NOT_IDS = (
    "../../v2/user/me",
    "../../../elsewhere/file.json?x=",
    "..",
    ".",
    f"{CHANNEL}/../{OTHER}",
    ONE_LEVEL_DOWN,
    f"{CHANNEL}?a=1",
    f"{CHANNEL}#a",
    f"{CHANNEL}\\..",
    "%2e%2e",
    f"{CHANNEL}\n",
    " ",
    "",
    {"a": 1},
    ["a"],
)


class Answers(BaseAdapter):
    """Plays genos-api: `answer(path)` gives the JSON body, or None for a 404."""

    def __init__(self, answer):
        super().__init__()
        self.answer = answer
        self.asked = []

    def send(self, request, **kwargs):
        path = urlsplit(request.url).path
        self.asked.append(path)
        body = self.answer(path)
        response = Response()
        response.request, response.url = request, request.url
        response.status_code = 404 if body is None else 200
        response.raw = io.BytesIO(json.dumps({"detail": "Not found."} if body is None else body).encode())
        return response

    def close(self):
        pass


def _with_answers(test, answer):
    adapter = Answers(answer)
    session = _http.requests.Session()
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    patcher = mock.patch.object(_http, "_session", session)
    patcher.start()
    test.addCleanup(patcher.stop)
    return adapter


def _connected(test):
    app, sio = create_v3_app()
    with mock.patch("socketio_events_v3.connect_handlers.django_call", side_effect=connect_dispatch()):
        client = v3_connect(sio, app)
    test.addCleanup(client.disconnect, namespace="/v3")
    return sio, client


class TheAddressIsTheOneMeant(unittest.TestCase):
    def test_an_id_that_is_not_one_is_never_sent(self):
        adapter = _with_answers(self, lambda path: {"ok": True})
        for value in NOT_IDS:
            if value == ONE_LEVEL_DOWN:
                continue  # a well-formed address: the event itself is refused, below
            for url in (f"api/v3/channels/{value}/", f"api/v3/messages/{value}/reactions/"):
                for verb in (_http.get, _http.post, _http.patch, _http.delete):
                    with self.subTest(url=url, verb=verb), self.assertRaises(BackendError):
                        _http.django_call("t", verb, url)
        self.assertEqual(adapter.asked, [])

    def test_the_addresses_in_use_still_go_out(self):
        adapter = _with_answers(self, lambda path: {"ok": True})
        for url in ("api/v3/channels/", "/api/v3/channels/ids/", f"api/v3/channels/{CHANNEL}/read_cursor/"):
            self.assertEqual(_http.django_call("t", _http.get, url), {"ok": True})
        self.assertEqual(len(adapter.asked), 3)

    def test_every_address_in_the_handlers_has_the_allowed_shape(self):
        folder = os.path.dirname(_http.__file__)
        found = 0
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                for url in re.findall(r'url=f?"(api/[^"]*)"', f.read()):
                    found += 1
                    with self.subTest(file=name, url=url):
                        self.assertRegex(re.sub(r"\{[^}]*\}", CHANNEL, url), rf"\A{_http._PATH_RE.pattern}\Z")
        self.assertGreater(found, 20)


class EveryEventRefusesABrokenId(unittest.TestCase):
    def test_nothing_is_asked_and_nothing_is_announced(self):
        sio, client = _connected(self)
        adapter = _with_answers(self, lambda path: {"channel": {"kind": 2, "id": OTHER}})
        client.get_received(namespace="/v3")
        good = {"channel_id": CHANNEL, "message_id": CHANNEL, "parent_id": CHANNEL, "user_id": CHANNEL}
        good |= {"kind": 2, "emoji": "x", "text": "x", "last_read_message_id": CHANNEL}
        # `presence.ping` reads no id and answers nothing.
        events = [e for e in sio.server.handlers["/v3"] if "." in e and e != "presence.ping"]
        self.assertGreater(len(events), 15)
        for event in events:
            for name in ("channel_id", "message_id", "parent_id", "user_id"):
                with self.subTest(event=event, name=name):
                    payload = {**good, name: ONE_LEVEL_DOWN}
                    ack = client.emit(event, payload, namespace="/v3", callback=True)
                    self.assertEqual((ack or {}).get("code"), "VALIDATION_FAILED", ack)
        self.assertEqual(adapter.asked, [])
        self.assertEqual(client.get_received(namespace="/v3"), [])


class SubscribeJoinsWhatWasAskedFor(unittest.TestCase):
    def _subscribe(self, channel_id, answer):
        _, client = _connected(self)
        _with_answers(self, answer)
        with mock.patch("socketio_events_v3.subscribe_handlers.join_room") as join:
            ack = client.emit("channel.subscribe", {"channel_id": channel_id}, namespace="/v3", callback=True)
        return ack, join

    def test_a_member_joins(self):
        ack, join = self._subscribe(CHANNEL, lambda path: {"channel": {"kind": 2, "id": CHANNEL}})
        self.assertTrue(ack["ok"], ack)
        join.assert_called_once_with(f"channel:2:{CHANNEL}")

    def test_nothing_is_joined_for_an_id_that_is_not_one(self):
        for value in NOT_IDS:
            with self.subTest(value=value):
                ack, join = self._subscribe(value, lambda path: {"channel": {"kind": 2, "id": OTHER}})
                self.assertFalse(ack["ok"], ack)
                join.assert_not_called()

    def test_nothing_is_joined_when_the_answer_names_another_channel(self):
        ack, join = self._subscribe(CHANNEL, lambda path: {"channel": {"kind": 2, "id": OTHER}})
        self.assertFalse(ack["ok"], ack)
        join.assert_not_called()


if __name__ == "__main__":
    unittest.main()

"""A send's activity rows arrive compact from genos-api (MIP-2896); browsers see no change."""

from unittest.mock import patch

from socketio_events_v3.message_handlers import take_activities
from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect

SHARED = {"id": "a1", "recipientUserId": "u1", "message": {"id": "m1"}, "isRead": False}
WHOLE = [SHARED, {**SHARED, "id": "a2", "recipientUserId": "u2"}]


def test_compact_rows_are_rebuilt_whole():
    response = {
        "id": "m1",
        "_v3_activity_batch": {
            "shared": SHARED,
            "rows": [{}, {"id": "a2", "recipientUserId": "u2"}],
        },
    }
    assert take_activities(response) == WHOLE
    assert response == {"id": "m1"}


def test_an_older_api_still_works():
    response = {"id": "m1", "_v3_activities": WHOLE}
    assert take_activities(response) == WHOLE
    assert response == {"id": "m1"}


def test_nobody_to_notify():
    assert take_activities({"_v3_activity_batch": {"shared": {}, "rows": []}}) == []
    assert take_activities({}) == []


def test_a_send_asks_for_the_compact_rows_and_emits_them_whole():
    app, sio = create_v3_app()
    sent = {}

    def call(**kwargs):
        url = kwargs["url"]
        if url.endswith("/messages/"):
            sent.update(kwargs["data"])
            return {
                "id": "m1",
                "channelKind": 2,
                "_v3_activity_batch": {"shared": SHARED, "rows": [{}]},
            }
        return connect_dispatch()(**kwargs)

    with (
        patch("socketio_events_v3.connect_handlers.django_call", side_effect=call),
        patch("socketio_events_v3.message_handlers.django_call", side_effect=call),
    ):
        client = v3_connect(sio, app)
        client.get_received("/v3")
        client.emit("message.send", {"channel_id": "c1", "body": []}, namespace="/v3")
        events = client.get_received("/v3")

    assert sent["compact_activities"] is True
    created = [e["args"][0] for e in events if e["name"] == "activity.created"]
    assert [{k: v for k, v in a.items() if k != "correlation_id"} for a in created] == [SHARED]

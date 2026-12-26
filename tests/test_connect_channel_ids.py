"""The `/v3` connect asks for channel ids only (MIP-2884), and still works with an older API."""

from unittest.mock import patch

import pytest

from socketio_events_v3._helpers import BackendError
from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect

V3_CALL = "socketio_events_v3.connect_handlers.django_call"
IDS = "api/v3/channels/ids/"
FULL = "api/v3/channels/"


def connect(ids_error=None):
    """Connect once; returns the channel-list urls asked for and the rooms joined."""
    app, sio = create_v3_app()
    base = connect_dispatch(channels=[{"kind": 2, "id": "c1"}])
    asked = []

    def call(**kwargs):
        if kwargs["url"] in (IDS, FULL):
            asked.append(kwargs["url"])
        if kwargs["url"] == IDS and ids_error:
            raise ids_error
        return base(**kwargs)

    with patch(V3_CALL, side_effect=call), patch.object(sio, "start_background_task"):
        client = v3_connect(sio, app)
        sid = sio.server.manager.sid_from_eio_sid(client.eio_sid, "/v3")
        return asked, set(sio.server.rooms(sid, namespace="/v3"))


def test_only_the_ids_are_asked_for():
    asked, rooms = connect()
    assert asked == [IDS]
    assert "channel:2:c1" in rooms


def test_an_older_api_is_asked_for_the_full_list():
    asked, rooms = connect(BackendError("404: HTTP 404"))
    assert asked == [IDS, FULL]
    assert "channel:2:c1" in rooms


@pytest.mark.parametrize(
    "error", ["503: busy", "429: slow down", "Network error contacting Django"]
)
def test_a_struggling_api_is_not_asked_for_the_full_list(error):
    asked, rooms = connect(BackendError(error))
    assert asked == [IDS]
    assert "channel:2:c1" not in rooms


def test_a_socket_is_told_what_this_server_sends():
    """So that the phone app stops asking for task comments every so often (MIP-3740)."""
    app, sio = create_v3_app()
    with patch(V3_CALL, side_effect=connect_dispatch(channels=[])), patch.object(
        sio, "start_background_task"
    ):
        client = v3_connect(sio, app)
        got = client.get_received("/v3")
    assert [e["args"][0] for e in got if e["name"] == "server.features"] == [{"taskComments": True}]

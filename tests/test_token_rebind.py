"""MIP-2781: `rebind_token` swaps the token a connection forwards, for the same user only."""

from unittest.mock import patch

import pytest

from socketio_events_v3._helpers import BackendError
from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect
from utils.token_rebind import register_token_rebind

NS = "/v3"


@pytest.fixture
def connected():
    app, sio = create_v3_app()
    register_token_rebind(sio, NS)
    with patch(
        "socketio_events_v3.connect_handlers.django_call",
        side_effect=connect_dispatch(channels=[]),
    ):
        client = v3_connect(sio, app, token="old-token")
    yield client, sio
    if client.is_connected(NS):
        client.disconnect(namespace=NS)


def rebind(client, answer, data=None):
    behaviour = (
        {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}
    )
    with patch("utils.token_rebind.django_call", **behaviour) as call:
        ack = client.emit(
            "rebind_token",
            {"token": "new-token"} if data is None else data,
            namespace=NS,
            callback=True,
        )
    return ack, call


def forwarded_token(client, sio):
    return sio.server.environ[client.eio_sid]["HTTP_AUTHORIZATION"]


def test_the_same_users_token_replaces_the_old_one(connected):
    client, sio = connected
    ack, call = rebind(client, {"id": "u1"})
    assert ack == {"ok": True}
    assert call.call_args.kwargs["access_token"] == "new-token"
    assert client.is_connected(NS)
    assert forwarded_token(client, sio) == "new-token"


def test_a_later_event_forwards_the_new_token(connected):
    client, _sio = connected
    rebind(client, {"id": "u1"})
    with patch("socketio_events_v3.read_handlers.django_call", return_value={}) as call:
        client.emit(
            "read.advance",
            {"channel_id": "c1", "last_read_message_id": "m1"},
            namespace=NS,
            callback=True,
        )
    assert call.call_args.kwargs["access_token"] == "new-token"


@pytest.mark.parametrize(
    "answer",
    [{"id": "someone-else"}, BackendError("401 Client Error: Unauthorized"), BackendError("403")],
    ids=["another-user", "expired-or-revoked", "forbidden"],
)
def test_a_token_that_is_not_this_users_valid_one_closes_the_connection(connected, answer):
    client, _sio = connected
    rebind(client, answer)
    assert not client.is_connected(NS)


@pytest.mark.parametrize(
    "data", [{}, {"token": 5}, {"token": "a\r\nb"}, {"token": "Bearer new-token"}, "new-token"]
)
def test_a_malformed_payload_closes_the_connection_without_asking_the_api(connected, data):
    client, _sio = connected
    _ack, call = rebind(client, {"id": "u1"}, data=data)
    assert not call.called
    assert not client.is_connected(NS)


def test_an_api_that_cannot_answer_changes_nothing(connected):
    client, sio = connected
    ack, _call = rebind(client, BackendError("502 Server Error"))
    assert ack == {"ok": False}
    assert client.is_connected(NS)
    assert forwarded_token(client, sio) == "old-token"


def test_it_is_rate_limited(connected, monkeypatch):
    client, _sio = connected
    monkeypatch.setenv("SOCKETS_RATE_REBIND_TOKEN", "1:0")
    assert rebind(client, {"id": "u1"})[0] == {"ok": True}
    ack, call = rebind(client, {"id": "u1"})
    assert ack == {"ok": False}
    assert not call.called


def test_a_slower_older_rebind_does_not_replace_a_newer_token(connected):
    client, sio = connected

    def answer(**kwargs):
        environ = sio.server.environ[client.eio_sid]
        environ["genos.rebind_latest"] += 1  # a newer rebind arrived while this one waited
        return {"id": "u1"}

    with patch("utils.token_rebind.django_call", side_effect=answer):
        client.emit("rebind_token", {"token": "new-token"}, namespace=NS, callback=True)
    assert forwarded_token(client, sio) == "old-token"

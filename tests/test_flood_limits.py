"""MIP-2233: server-side flood limits (token buckets, connection caps, bad-token cache)."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from socketio_events_v3._helpers import BackendError
from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect
from utils import flood_limits


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    flood_limits.reset_for_tests()
    for name in list(__import__("os").environ):
        if name.startswith("SOCKETS_"):
            monkeypatch.delenv(name, raising=False)
    yield
    flood_limits.reset_for_tests()


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_bucket_allows_burst_then_drops_then_refills(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(flood_limits, "_now", clock)
    monkeypatch.setenv("SOCKETS_RATE_TYPING", "3:1")
    assert [flood_limits.allow_event("s1", "/v3", "typing") for _ in range(4)] == [
        True,
        True,
        True,
        False,
    ]
    clock.t += 2
    assert flood_limits.allow_event("s1", "/v3", "typing") is True
    assert flood_limits.allow_event("s1", "/v3", "typing") is True
    assert flood_limits.allow_event("s1", "/v3", "typing") is False


def test_buckets_are_per_socket_and_per_event(monkeypatch):
    monkeypatch.setenv("SOCKETS_RATE_TYPING", "1:0")
    assert flood_limits.allow_event("s1", "/v3", "typing") is True
    assert flood_limits.allow_event("s1", "/v3", "typing") is False
    assert flood_limits.allow_event("s2", "/v3", "typing") is True
    assert flood_limits.allow_event("s1", "/v3", "presence.ping") is True


def test_bad_env_rate_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("SOCKETS_RATE_TYPING", "nonsense")
    assert flood_limits.allow_event("s1", "/v3", "typing") is True


def test_ip_cap_and_release():
    with patch.dict("os.environ", {"SOCKETS_MAX_CONNECTIONS_PER_IP": "2"}):
        assert flood_limits.try_open("a", "/", "1.1.1.1") is None
        assert flood_limits.try_open("b", "/", "1.1.1.1") is None
        assert flood_limits.try_open("c", "/", "1.1.1.1")  # refused: a reason string
        assert flood_limits.try_open("d", "/", "2.2.2.2") is None
        flood_limits.release("a", "/")
        flood_limits.release("a", "/")  # idempotent
        assert flood_limits.try_open("c", "/", "1.1.1.1") is None


def test_user_cap_counts_both_namespaces():
    with patch.dict("os.environ", {"SOCKETS_MAX_CONNECTIONS_PER_USER": "2"}):
        flood_limits.try_open("a", "/", "ip")
        flood_limits.try_open("b", "/v3", "ip")
        flood_limits.try_open("c", "/v3", "ip")
        assert flood_limits.bind_user("a", "/", "u1") is None
        assert flood_limits.bind_user("b", "/v3", "u1") is None
        assert flood_limits.bind_user("c", "/v3", "u1")  # third one refused
        assert flood_limits.bind_user("c", "/v3", "u2") is None


def test_client_ip_uses_the_trusted_hop_not_the_spoofable_front():
    req = SimpleNamespace(headers={"X-Forwarded-For": "6.6.6.6, 9.9.9.9"}, remote_addr="10.0.0.1")
    assert flood_limits.client_ip(req) == "9.9.9.9"
    with patch.dict("os.environ", {"SOCKETS_TRUSTED_PROXY_HOPS": "0"}):
        assert flood_limits.client_ip(req) == "10.0.0.1"
    no_header = SimpleNamespace(headers={}, remote_addr="10.0.0.1")
    assert flood_limits.client_ip(no_header) == "10.0.0.1"


def test_refused_token_cache_expires(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(flood_limits, "_now", clock)
    flood_limits.remember_refused_token("junk")
    assert flood_limits.token_recently_refused("junk") is True
    assert flood_limits.token_recently_refused("other") is False
    clock.t += 31
    assert flood_limits.token_recently_refused("junk") is False


def test_only_auth_refusals_are_cached():
    assert flood_limits.is_auth_refusal("401: Invalid token")
    assert flood_limits.is_auth_refusal("401 Client Error: Unauthorized for url: x")
    assert not flood_limits.is_auth_refusal("503 Server Error")
    assert not flood_limits.is_auth_refusal("HTTPConnectionPool timed out")


# --- v3 wiring -------------------------------------------------------------


def _connect(sio, app, query, channels=(), user_id="u1", team_ids=("t1",)):
    with patch(
        "socketio_events_v3.connect_handlers.django_call",
        side_effect=connect_dispatch(channels=list(channels), user_id=user_id, team_ids=team_ids),
    ):
        return v3_connect(sio, app, query=query)


def _heard(client, event):
    return [m for m in client.get_received(namespace="/v3") if m["name"] == event]


def test_typing_flood_is_dropped_before_it_reaches_the_room(monkeypatch):
    monkeypatch.setenv("SOCKETS_RATE_TYPING", "2:0")
    app, sio = create_v3_app()
    ch = [{"kind": 2, "id": "c-1"}]
    listener = _connect(sio, app, "userId=u1&teamId=t1", ch)
    sender = _connect(sio, app, "userId=u2&teamId=t1", ch, user_id="u2")
    listener.get_received(namespace="/v3")
    for _ in range(10):
        sender.emit("typing", {"channel_id": "c-1", "channel_kind": 2}, namespace="/v3")
    assert len(_heard(listener, "typing")) == 2


def test_presence_flood_is_dropped_before_it_reaches_the_team(monkeypatch):
    monkeypatch.setenv("SOCKETS_RATE_PRESENCE_PING", "1:0")
    app, sio = create_v3_app()
    listener = _connect(sio, app, "userId=u1&teamId=t1")
    sender = _connect(sio, app, "userId=u2&teamId=t1", user_id="u2")
    listener.get_received(namespace="/v3")
    with (
        patch("socketio_events_v3.presence_handlers.django_call", return_value={"id": "u2"}),
        patch("socketio_events.heartbeat_handlers.cached_get", return_value={"teamIds": ["t1"]}),
    ):
        for _ in range(8):
            sender.emit("presence.ping", {}, namespace="/v3")
    assert len(_heard(listener, "presence.changed")) == 1


def test_typing_with_a_non_object_payload_is_ignored():
    app, sio = create_v3_app()
    client = _connect(sio, app, "userId=u1&teamId=t1")
    client.emit("typing", "not-a-dict", namespace="/v3")  # must not raise
    assert client.is_connected("/v3")


def test_v3_connection_cap_per_user_and_slot_freed_on_disconnect(monkeypatch):
    monkeypatch.setenv("SOCKETS_MAX_CONNECTIONS_PER_USER", "2")
    app, sio = create_v3_app()
    first = _connect(sio, app, "userId=u1&teamId=t1")
    second = _connect(sio, app, "userId=u1&teamId=t1")
    third = _connect(sio, app, "userId=u1&teamId=t1")
    assert first.is_connected("/v3") and second.is_connected("/v3")
    assert not third.is_connected("/v3")
    first.disconnect(namespace="/v3")
    fourth = _connect(sio, app, "userId=u1&teamId=t1")
    assert fourth.is_connected("/v3")


def test_v3_connection_cap_per_ip(monkeypatch):
    monkeypatch.setenv("SOCKETS_MAX_CONNECTIONS_PER_IP", "1")
    app, sio = create_v3_app()
    first = _connect(sio, app, "userId=u1&teamId=t1")
    second = _connect(sio, app, "userId=u2&teamId=t1", user_id="u2")
    assert first.is_connected("/v3")
    assert not second.is_connected("/v3")


def test_v3_refused_token_is_not_sent_to_django_again():
    app, sio = create_v3_app()
    with patch(
        "socketio_events_v3.connect_handlers.django_call",
        side_effect=BackendError("401: Invalid token"),
    ) as call:
        for _ in range(5):
            c = v3_connect(sio, app, token="Bearer junk")
            assert not c.is_connected("/v3")
        assert call.call_count == 1


def test_v3_django_outage_is_not_cached_as_a_bad_token():
    app, sio = create_v3_app()
    with patch(
        "socketio_events_v3.connect_handlers.django_call",
        side_effect=BackendError("503: unavailable"),
    ) as call:
        for _ in range(3):
            v3_connect(sio, app, token="Bearer fine")
        assert call.call_count == 3


# --- legacy namespace wiring ---------------------------------------------------


def _legacy_client(app, sio, token="Bearer tok", qs="userId=u1&teamId=t1"):
    return sio.test_client(app, query_string=qs, headers={"Authorization": token})


def _legacy_app():
    from socketio_events.connect_handlers import register_connect_events
    from socketio_events.disconnect_handlers import register_disconnect_events
    from tests._v3_harness import make_legacy_app

    return make_legacy_app(register_connect_events, register_disconnect_events)


def _legacy_http(url_map):
    def _call(access_token=None, method=None, url=None, queries=None, **_):
        return url_map(url)

    return _call


def test_legacy_refused_token_is_not_sent_to_django_again():
    app, sio = _legacy_app()
    with patch(
        "socketio_events.connect_handlers.http_request_with_token",
        return_value={"error": "401 Client Error: Unauthorized for url: x"},
    ) as call:
        for _ in range(4):
            c = _legacy_client(app, sio, token="Bearer junk")
            assert not c.is_connected()
        assert call.call_count == 1


def test_legacy_connection_cap_per_user_and_release(monkeypatch):
    monkeypatch.setenv("SOCKETS_MAX_CONNECTIONS_PER_USER", "1")
    app, sio = _legacy_app()

    def answer(url):
        return {"id": "u1"} if "user/me" in url else []

    with patch(
        "socketio_events.connect_handlers.http_request_with_token",
        side_effect=_legacy_http(answer),
    ):
        first = _legacy_client(app, sio)
        second = _legacy_client(app, sio)
        assert first.is_connected() and not second.is_connected()
        first.disconnect()
        third = _legacy_client(app, sio)
        assert third.is_connected()

"""The per-address connection limit counts the visitor when Cloudflare is in front (MIP-3088).

Same rules as genos-api's `origin/middleware/real_client_ip.py`.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tests._v3_harness import connect_dispatch, create_v3_app
from utils import cloudflare, flood_limits

CF_EDGE = "172.69.10.20"  # inside 172.64.0.0/13
CF_EDGE_V6 = "2606:4700:10::1"
NOT_CF = "198.51.100.7"
VISITOR = "203.0.113.9"


@pytest.fixture(autouse=True)
def behind_our_zone(monkeypatch):
    monkeypatch.setenv("TRUST_CLOUDFLARE_IP", "1")


def _request(forwarded, cf=None, remote="10.0.0.1"):
    headers = {}
    if forwarded is not None:
        headers["X-Forwarded-For"] = forwarded
    if cf is not None:
        headers["CF-Connecting-IP"] = cf
    return SimpleNamespace(headers=headers, remote_addr=remote)


@pytest.mark.parametrize(
    "forwarded,cf,expected",
    [
        (CF_EDGE, VISITOR, VISITOR),
        (f"1.2.3.4, {CF_EDGE}", VISITOR, VISITOR),
        (CF_EDGE_V6, "2001:db8::5", "2001:db8::5"),
        # Not through Cloudflare: the header is ignored.
        (NOT_CF, "9.9.9.9", NOT_CF),
        # Only the entry the proxy wrote (the last) counts.
        (f"{CF_EDGE}, {NOT_CF}", "9.9.9.9", NOT_CF),
        # No proxy in front of us yet, or a value that is not one plain address.
        (NOT_CF, None, NOT_CF),
        (CF_EDGE, None, CF_EDGE),
        (CF_EDGE, "not-an-ip", CF_EDGE),
        (CF_EDGE, f"{VISITOR}, 1.1.1.1", CF_EDGE),
    ],
)
def test_client_ip(forwarded, cf, expected):
    assert flood_limits.client_ip(_request(forwarded, cf)) == expected


def test_the_header_is_ignored_with_no_forwarded_for():
    assert flood_limits.client_ip(_request(None, VISITOR, remote=CF_EDGE)) == CF_EDGE


def test_the_header_is_ignored_with_no_trusted_proxy(monkeypatch):
    monkeypatch.setenv("SOCKETS_TRUSTED_PROXY_HOPS", "0")
    assert flood_limits.client_ip(_request(CF_EDGE, VISITOR)) == "10.0.0.1"


def test_off_unless_asked_for(monkeypatch):
    monkeypatch.delenv("TRUST_CLOUDFLARE_IP")
    assert flood_limits.client_ip(_request(CF_EDGE, VISITOR)) == CF_EDGE


def test_range_boundaries():
    assert cloudflare.is_cloudflare_address("104.16.0.1")
    assert cloudflare.is_cloudflare_address("104.23.255.254")
    assert not cloudflare.is_cloudflare_address("104.15.255.255")
    assert cloudflare.is_cloudflare_address("::ffff:172.64.0.1")
    assert not cloudflare.is_cloudflare_address("")


def test_two_visitors_behind_one_edge_have_separate_connection_caps(monkeypatch):
    monkeypatch.setenv("SOCKETS_MAX_CONNECTIONS_PER_IP", "1")
    app, sio = create_v3_app()

    def connect(visitor, user):
        dispatch = connect_dispatch(channels=[], user_id=user, team_ids=("t1",))
        with patch("socketio_events_v3.connect_handlers.django_call", side_effect=dispatch):
            return sio.test_client(
                app,
                namespace="/v3",
                query_string=f"userId={user}&teamId=t1",
                headers={
                    "Authorization": "Bearer tok",
                    "X-Forwarded-For": CF_EDGE,
                    "CF-Connecting-IP": visitor,
                },
            )

    assert connect("203.0.113.1", "u1").is_connected("/v3")
    assert connect("203.0.113.2", "u2").is_connected("/v3")
    assert not connect("203.0.113.1", "u3").is_connected("/v3")

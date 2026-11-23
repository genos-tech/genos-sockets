"""Shared pytest fixtures for the Flask backend suite.

Thin wrappers over tests/_v3_harness.py so tests can take a fixture instead
of building the app by hand. Importable helpers still live in
tests._v3_harness for tests that need custom connect wiring.
"""

from unittest.mock import patch

import pytest

from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect


@pytest.fixture(autouse=True)
def _reset_flood_limits():
    """Test clients are never always disconnected; keep one test's open
    connections and buckets from counting against the next (MIP-2233)."""
    from utils import flood_limits

    flood_limits.reset_for_tests()
    yield
    flood_limits.reset_for_tests()


@pytest.fixture
def v3_app():
    """A fresh (app, sio) with the /v3 namespace registered."""
    return create_v3_app()


@pytest.fixture
def v3_client(v3_app):
    """A connected /v3 test client. The connect handler's django_call is
    patched to return an empty channel list (no auto-resync). Yields
    (client, app, sio). Use the _v3_harness helpers directly when a test
    needs the connection to model specific channel membership.
    """
    app, sio = v3_app
    with patch(
        "socketio_events_v3.connect_handlers.django_call",
        side_effect=connect_dispatch(channels=[]),
    ):
        client = v3_connect(sio, app)
        yield client, app, sio
        if client.is_connected("/v3"):
            client.disconnect(namespace="/v3")

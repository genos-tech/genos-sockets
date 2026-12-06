"""A write the API may have received is not sent to it again (MIP-2908)."""

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest
from urllib3.exceptions import NewConnectionError

from django_request_handlers import main_handler
from django_request_handlers.main_handler import http_request_with_token, methodType

WRITES = [methodType.POST, methodType.PUT, methodType.DELETE]


@pytest.fixture
def api():
    """A stub API: `/slow/` answers after the client gave up, anything else with a 503."""
    received = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def answer(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            received.append(self.command)
            if "/slow/" in self.path:
                time.sleep(0.5)
            try:
                self.send_response(200 if "/slow/" in self.path else 503)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
            except OSError:
                pass

        do_GET = do_POST = do_PUT = do_DELETE = answer

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    with (
        patch.object(main_handler, "DJANGO_BASEURL", base),
        patch.object(main_handler, "DEFAULT_TIMEOUT", (1, 0.2)),
    ):
        yield received
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("path", ["slow", "unavailable"])
@pytest.mark.parametrize("method", WRITES)
def test_a_write_reaches_the_api_once(api, method, path):
    result = http_request_with_token("tok", method, path, data={"a": 1})

    assert "error" in result
    assert api == [method.value]


@pytest.mark.parametrize("path", ["slow", "unavailable"])
def test_a_read_is_still_retried(api, path):
    http_request_with_token("tok", methodType.GET, path)

    assert api == ["GET"] * 3


@pytest.mark.parametrize("method", WRITES)
def test_a_write_that_never_connected_is_tried_again(method):
    attempts = []

    def refuse(self):
        attempts.append(1)
        raise NewConnectionError(self, "refused")

    with patch("urllib3.connection.HTTPConnection.connect", refuse):
        with patch.object(main_handler, "DJANGO_BASEURL", "http://127.0.0.1:9"):
            result = http_request_with_token("tok", method, "x", data={"a": 1})

    assert "error" in result
    assert len(attempts) == 3

"""Unit tests for `socketio_events_v3/_http.py`.

These are pure-function tests of `django_call` and `_derive_django_host`.
There is no SocketIO app, no test client, and no connect harness here —
`django_call` is exercised directly with the pooled `requests.Session`
(`socketio_events_v3._http._session`) mocked out, and
`_derive_django_host` is exercised by manipulating the environment.

Key branches covered (each maps to a real branch in the source):
  * non-2xx response            -> BackendError with `"{status}: {detail}"`
  * non-2xx with non-JSON body  -> the status alone; the page is logged
  * a text that is not a string -> the status alone
  * `api_refusal`               -> on a 403 / 404, whether the API wrote the answer
  * 204 / empty 2xx body        -> None
  * non-JSON 2xx body           -> BackendError "Django returned non-JSON 2xx"
  * sole `{"error": ...}` 2xx   -> BackendError (str(error), no status prefix)
  * `{"error":..., other}` 2xx  -> returned as-is (the len==1 discriminator)
  * network exception           -> BackendError "Network error contacting Django"
  * bearer-prefix idempotence   -> "Bearer x" kept, raw "x" prefixed
  * PATCH dispatch              -> routed through `_session.request("PATCH", ...)`
  * `_derive_django_host`       -> strips /api/v{1,2,3}; DJANGO_HOST wins.

Footgun avoided: the module exports a verb named `patch` that would shadow
`unittest.mock.patch`, so we import the module as `_http` and reference
`_http.get`/`_http.patch` etc. rather than `from ... import patch`.
"""

import os
import unittest
from unittest import mock

import requests

import socketio_events_v3._http as _http
from socketio_events_v3._helpers import BackendError
from utils import flood_limits


def _make_response(*, ok=True, status_code=200, content=b"{}", json_value=None, json_error=False, text=""):
    """Build a fake `requests.Response`-like object with every branch-
    relevant attribute set explicitly. Mock defaults are truthy, so we
    never leave `.ok` / `.content` / `.status_code` unset."""
    resp = mock.Mock()
    resp.ok = ok
    resp.status_code = status_code
    resp.content = content
    resp.text = text
    if json_error:
        resp.json.side_effect = ValueError("no json")
    else:
        resp.json.return_value = json_value
    return resp


class TestDjangoCallErrors(unittest.TestCase):
    """Non-2xx and malformed-body branches all raise BackendError."""

    def test_non_2xx_raises_backend_error_with_status_and_detail(self):
        resp = _make_response(ok=False, status_code=400, content=b'{"detail":"bad"}',
                              json_value={"detail": "bad"})
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            with self.assertRaises(BackendError) as cm:
                _http.django_call("tok", _http.get, "api/v3/channels/")
        # Format is "{status}: {msg}", msg pulled from detail.
        self.assertEqual(str(cm.exception), "400: bad")

    def test_non_2xx_prefers_error_key_over_detail(self):
        # `body.get("error") or body.get("detail")` — error wins.
        resp = _make_response(ok=False, status_code=422, content=b"{...}",
                              json_value={"error": "nope", "detail": "ignored"})
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            with self.assertRaises(BackendError) as cm:
                _http.django_call("tok", _http.get, "api/v3/x/")
        self.assertEqual(str(cm.exception), "422: nope")

    def test_non_2xx_falls_back_to_status_when_no_error_or_detail(self):
        resp = _make_response(ok=False, status_code=503, content=b"{}",
                              json_value={"something": "else"})
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            with self.assertRaises(BackendError) as cm:
                _http.django_call("tok", _http.get, "api/v3/x/")
        self.assertEqual(str(cm.exception), "503: HTTP 503")

    def test_non_2xx_non_json_body_gives_the_status_and_logs_the_page(self):
        page = "<html>boom at http://api.internal:8000/</html>"
        resp = _make_response(ok=False, status_code=500, content=page.encode(),
                              json_error=True, text=page)
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            with self.assertLogs(_http.logger, "WARNING") as logs:
                with self.assertRaises(BackendError) as cm:
                    _http.django_call("tok", _http.get, "api/v3/x/")
        self.assertEqual(str(cm.exception), "500: HTTP 500")
        self.assertIn("boom", "\n".join(logs.output))

    def test_a_long_page_is_logged_in_part(self):
        resp = _make_response(ok=False, status_code=502, content=b"x",
                              json_error=True, text="x" * 100_000)
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            with self.assertLogs(_http.logger, "WARNING") as logs:
                with self.assertRaises(BackendError):
                    _http.django_call("tok", _http.get, "api/v3/x/")
        self.assertLess(len("\n".join(logs.output)), 1000)

    def test_only_a_text_the_api_wrote_is_passed_on(self):
        for body, message in (
            ({"error": {"trace": "boom"}}, "400: HTTP 400"),
            ({"detail": ["boom"]}, "400: HTTP 400"),
            (["Name is taken.", "Try another."], "400: Name is taken. Try another."),
            ([{"trace": "boom"}], "400: HTTP 400"),
            ([], "400: HTTP 400"),
            ("boom", "400: HTTP 400"),
        ):
            with self.subTest(body=body):
                resp = _make_response(ok=False, status_code=400, content=b"x", json_value=body)
                with mock.patch.object(_http, "_session") as sess:
                    sess.get.return_value = resp
                    with self.assertRaises(BackendError) as cm:
                        _http.django_call("tok", _http.get, "api/v3/x/")
                self.assertEqual(str(cm.exception), message)

    def test_a_2xx_that_is_not_json_gives_a_fixed_sentence(self):
        resp = _make_response(ok=True, status_code=200, content=b"<html>", json_error=True)
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            with self.assertRaises(BackendError) as cm:
                _http.django_call("tok", _http.get, "api/v3/x/")
        self.assertEqual(str(cm.exception), "Django returned non-JSON 2xx")

    def test_network_error_gives_a_fixed_sentence_and_logs_the_cause(self):
        cause = "HTTPConnectionPool(host='api.internal', port=8000): Max retries exceeded"
        with mock.patch.object(_http, "_session") as sess:
            sess.get.side_effect = requests.exceptions.ConnectionError(cause)
            with self.assertLogs(_http.logger, "WARNING") as logs:
                with self.assertRaises(BackendError) as cm:
                    _http.django_call("tok", _http.get, "api/v3/x/")
        self.assertEqual(str(cm.exception), "Network error contacting Django")
        self.assertTrue(flood_limits.is_transient_failure(cm.exception))
        self.assertIn("api.internal", "\n".join(logs.output))


class TestDjangoCallApiRefusal(unittest.TestCase):
    """`api_refusal` says whether a 403 or 404 is one the API writes."""

    def _refused(self, status_code, *, json_value=None, json_error=False, text=""):
        resp = _make_response(
            ok=False,
            status_code=status_code,
            content=b"x",
            json_value=json_value,
            json_error=json_error,
            text=text,
        )
        with mock.patch.object(_http, "_session") as sess:
            sess.request.return_value = resp
            with self.assertRaises(BackendError) as cm:
                _http.django_call("tok", _http.post, "api/v3/channels/c-1/messages/")
        return cm.exception

    def test_the_api_refusal_shapes(self):
        for status_code, body in (
            (404, {"detail": "Channel not found."}),
            (403, {"error": "Only the sender can edit a message."}),
            (403, {"error": "You can only view this project.", "code": "view_only"}),
            (403, {"error": "Enter your password to continue.", "code": "c", "window_seconds": 1}),
        ):
            with self.subTest(body=body):
                self.assertIs(self._refused(status_code, json_value=body).api_refusal, True)

    def test_json_of_another_shape(self):
        for body in (
            {"status": "error", "code": 404, "message": "Application not found"},
            {"detail": "This address does not accept requests.", "code": "edge_required"},
            {"error": {"code": 403, "message": "Forbidden"}},
            {"detail": ["a", "b"]},
            {"message": "Not Found"},
            {},
            ["Not Found"],
            "Not Found",
            None,
        ):
            with self.subTest(body=body):
                self.assertIs(self._refused(403, json_value=body).api_refusal, False)

    def test_a_page(self):
        error = self._refused(404, json_error=True, text="<html>Not Found</html>")
        self.assertIs(error.api_refusal, False)
        self.assertEqual(str(error), "404: HTTP 404")

    def test_a_json_list_is_still_a_backend_error(self):
        error = self._refused(400, json_value=["Too long."], text='["Too long."]')
        self.assertEqual(str(error), "400: Too long.")

    def test_other_statuses_say_nothing(self):
        for status_code in (400, 401, 409, 429, 500, 502):
            with self.subTest(status_code=status_code):
                error = self._refused(status_code, json_value={"error": "no"})
                self.assertIsNone(error.api_refusal)

    def test_no_answer_says_nothing(self):
        with mock.patch.object(_http, "_session") as sess:
            sess.get.side_effect = requests.exceptions.ConnectionError("refused")
            with self.assertRaises(BackendError) as cm:
                _http.django_call("tok", _http.get, "api/v3/x/")
        self.assertIsNone(cm.exception.api_refusal)


class TestDjangoCallEmptyBodies(unittest.TestCase):
    """204 and empty-content 2xx are valid successes returning None."""

    def test_204_returns_none(self):
        # status 204 short-circuits even before checking content.
        resp = _make_response(ok=True, status_code=204, content=b"")
        with mock.patch.object(_http, "_session") as sess:
            sess.request.return_value = resp
            result = _http.django_call("tok", _http.delete, "api/v3/messages/m-1/")
        self.assertIsNone(result)
        # json() must never be consulted on a 204.
        resp.json.assert_not_called()

    def test_empty_200_body_returns_none(self):
        # 200 but no content -> `not response.content` branch (distinct
        # from the 204 branch). Explicit empty bytes is essential here.
        resp = _make_response(ok=True, status_code=200, content=b"")
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            result = _http.django_call("tok", _http.get, "api/v3/x/")
        self.assertIsNone(result)
        resp.json.assert_not_called()


class TestDjangoCallExtraHeaders(unittest.TestCase):
    """`extra_headers` (MIP-1719): the relay marker rides next to the auth headers and cannot
    replace them; a call that passes none sends exactly what it always did."""

    def _sent_headers(self, **kwargs):
        resp = _make_response(ok=True, status_code=200, content=b'{"a":1}', json_value={"a": 1})
        with mock.patch.object(_http, "_session") as sess:
            sess.request.return_value = resp
            _http.django_call("tok", _http.post, "api/v3/channels/", data={"x": 1}, **kwargs)
        return sess.request.call_args.kwargs["headers"]

    def test_a_call_with_none_sends_only_the_usual_headers(self):
        self.assertEqual(
            self._sent_headers(),
            {"Authorization": "Bearer tok", "Content-Type": "application/json"},
        )

    def test_the_relay_marker_is_sent_with_the_usual_headers(self):
        headers = self._sent_headers(extra_headers={_http.RELAY_HEADER: _http.RELAY_VALUE})
        self.assertEqual(headers["X-Genos-Relay"], "sockets")
        self.assertEqual(headers["Authorization"], "Bearer tok")
        self.assertEqual(headers["Content-Type"], "application/json")


class TestDjangoCall2xxBodies(unittest.TestCase):
    """2xx-with-body branches: parse, non-JSON, and the sole-error shape."""

    def test_happy_path_returns_parsed_json(self):
        resp = _make_response(ok=True, status_code=200, content=b'{"id":"m-1"}',
                              json_value={"id": "m-1", "channelId": "c-1"})
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            result = _http.django_call("tok", _http.get, "api/v3/x/")
        self.assertEqual(result, {"id": "m-1", "channelId": "c-1"})

    def test_list_body_returned_as_is(self):
        # A list payload is not a dict, so the sole-error check is skipped.
        resp = _make_response(ok=True, status_code=200, content=b"[]",
                              json_value=[{"a": 1}, {"b": 2}])
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            result = _http.django_call("tok", _http.get, "api/v3/x/")
        self.assertEqual(result, [{"a": 1}, {"b": 2}])

    def test_non_json_2xx_raises_backend_error(self):
        resp = _make_response(ok=True, status_code=200, content=b"<html>",
                              json_error=True)
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            with self.assertRaises(BackendError) as cm:
                _http.django_call("tok", _http.get, "api/v3/x/")
        self.assertIn("Django returned non-JSON 2xx", str(cm.exception))

    def test_sole_error_key_2xx_raises_backend_error_without_status_prefix(self):
        # `{"error": ...}` as the ONLY key -> BackendError(str(error)).
        # Note: no "HTTP nnn:" prefix here, unlike the non-2xx branch.
        resp = _make_response(ok=True, status_code=200, content=b'{"error":"validation blew up"}',
                              json_value={"error": "validation blew up"})
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            with self.assertRaises(BackendError) as cm:
                _http.django_call("tok", _http.get, "api/v3/x/")
        self.assertEqual(str(cm.exception), "validation blew up")

    def test_error_key_plus_other_keys_is_returned_not_raised(self):
        # len(payload) != 1 -> the discriminator does NOT fire; the dict
        # is returned as a normal success body.
        body = {"error": "field issue", "data": {"ok": 1}}
        resp = _make_response(ok=True, status_code=200, content=b"{...}",
                              json_value=body)
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            result = _http.django_call("tok", _http.get, "api/v3/x/")
        self.assertEqual(result, body)


class TestDjangoCallDispatchAndHeaders(unittest.TestCase):
    """Header construction, URL building, and verb dispatch."""

    def _ok_resp(self):
        return _make_response(ok=True, status_code=200, content=b"{}", json_value={})

    def test_bearer_prefix_is_idempotent(self):
        resp = self._ok_resp()
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            _http.django_call("Bearer tok", _http.get, "api/v3/x/")
        headers = sess.get.call_args.kwargs["headers"]
        # Already prefixed -> not doubled.
        self.assertEqual(headers["Authorization"], "Bearer tok")
        self.assertEqual(headers["Content-Type"], "application/json")

    def test_raw_token_gets_bearer_prefix(self):
        resp = self._ok_resp()
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            _http.django_call("rawtoken", _http.get, "api/v3/x/")
        headers = sess.get.call_args.kwargs["headers"]
        self.assertEqual(headers["Authorization"], "Bearer rawtoken")

    def test_leading_slash_in_url_is_stripped(self):
        resp = self._ok_resp()
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            _http.django_call("tok", _http.get, "/api/v3/channels/")
        called_url = sess.get.call_args.args[0]
        # Exactly one slash between host and path.
        self.assertEqual(called_url, f"{_http.DJANGO_HOST}/api/v3/channels/")

    def test_get_passes_queries_as_params(self):
        resp = self._ok_resp()
        with mock.patch.object(_http, "_session") as sess:
            sess.get.return_value = resp
            _http.django_call("tok", _http.get, "api/v3/x/", queries={"since": "t0"})
        self.assertEqual(sess.get.call_args.kwargs["params"], {"since": "t0"})
        # GET goes through `.get`, never `.request`.
        sess.request.assert_not_called()

    def test_patch_dispatches_through_session_request(self):
        resp = _make_response(ok=True, status_code=200, content=b"{}", json_value={"ok": 1})
        with mock.patch.object(_http, "_session") as sess:
            sess.request.return_value = resp
            result = _http.django_call("tok", _http.patch, "api/v3/messages/m-1/",
                                       data={"body": "edited"})
        # PATCH is the verb the legacy methodType enum lacks; it must route
        # through `_session.request("PATCH", ...)`, not `_session.get`.
        self.assertEqual(result, {"ok": 1})
        sess.get.assert_not_called()
        verb = sess.request.call_args.args[0]
        self.assertEqual(verb, "PATCH")
        self.assertEqual(sess.request.call_args.kwargs["json"], {"body": "edited"})

    def test_post_dispatches_through_session_request(self):
        resp = _make_response(ok=True, status_code=201, content=b'{"id":"m-1"}',
                              json_value={"id": "m-1"})
        with mock.patch.object(_http, "_session") as sess:
            sess.request.return_value = resp
            _http.django_call("tok", _http.post, "api/v3/messages/", data={"body": "hi"})
        self.assertEqual(sess.request.call_args.args[0], "POST")

    def test_post_with_no_data_sends_empty_json_dict(self):
        # `json=data or {}` — None data becomes {}.
        resp = _make_response(ok=True, status_code=200, content=b"{}", json_value={})
        with mock.patch.object(_http, "_session") as sess:
            sess.request.return_value = resp
            _http.django_call("tok", _http.post, "api/v3/x/")
        self.assertEqual(sess.request.call_args.kwargs["json"], {})

    def test_unsupported_method_raises_backend_error(self):
        # A verb the dispatcher doesn't know about -> BackendError before
        # any session call.
        bogus = _http._Verb("OPTIONS")
        with mock.patch.object(_http, "_session") as sess:
            with self.assertRaises(BackendError) as cm:
                _http.django_call("tok", bogus, "api/v3/x/")
        self.assertIn("Unsupported method", str(cm.exception))
        sess.get.assert_not_called()
        sess.request.assert_not_called()


class TestDeriveDjangoHost(unittest.TestCase):
    """`_derive_django_host` env-based host resolution. Reads env at call
    time; the module-level DJANGO_HOST constant is frozen at import and is
    not what we exercise here."""

    def test_explicit_django_host_wins_and_is_rstripped(self):
        with mock.patch.dict(os.environ, {"DJANGO_HOST": "http://host:9000/"}, clear=False):
            self.assertEqual(_http._derive_django_host(), "http://host:9000")

    def test_explicit_django_host_short_circuits_baseurl(self):
        with mock.patch.dict(
            os.environ,
            {"DJANGO_HOST": "http://explicit:1/", "DJANGO_BASEURL": "http://other:2/api/v2"},
            clear=False,
        ):
            self.assertEqual(_http._derive_django_host(), "http://explicit:1")

    def _without_django_host(self, baseurl):
        env = dict(os.environ)
        env.pop("DJANGO_HOST", None)
        env["DJANGO_BASEURL"] = baseurl
        return mock.patch.dict(os.environ, env, clear=True)

    def test_strips_api_v2_suffix(self):
        with self._without_django_host("http://localhost:8890/api/v2"):
            self.assertEqual(_http._derive_django_host(), "http://localhost:8890")

    def test_strips_api_v3_suffix(self):
        with self._without_django_host("http://localhost:8890/api/v3"):
            self.assertEqual(_http._derive_django_host(), "http://localhost:8890")

    def test_strips_api_v1_suffix(self):
        with self._without_django_host("http://localhost:8890/api/v1"):
            self.assertEqual(_http._derive_django_host(), "http://localhost:8890")

    def test_no_suffix_baseurl_falls_through_with_rstrip(self):
        with self._without_django_host("http://localhost:8890/"):
            self.assertEqual(_http._derive_django_host(), "http://localhost:8890")

    def test_default_baseurl_used_when_nothing_set(self):
        # Neither env var set -> default "http://localhost:8890/api/v2",
        # then /api/v2 stripped.
        env = dict(os.environ)
        env.pop("DJANGO_HOST", None)
        env.pop("DJANGO_BASEURL", None)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(_http._derive_django_host(), "http://localhost:8890")

    def test_trailing_slash_defeats_suffix_strip(self):
        # `/api/v2/` (trailing slash) does NOT match the bare `/api/v2`
        # suffix, so the strip loop misses and rstrip("/") is applied.
        with self._without_django_host("http://localhost:8890/api/v2/"):
            self.assertEqual(_http._derive_django_host(), "http://localhost:8890/api/v2")


if __name__ == "__main__":
    unittest.main()

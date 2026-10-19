"""Boot refusals outside FLASK_DEBUG (MIP-621).

Things this service used to only warn about now stop the boot unless
FLASK_DEBUG=true:

  * CORS_ORIGINS unset or blank -- the localhost fallback refuses every real
    browser origin;
  * a CORS_ORIGINS entry containing `*` -- `*` alone is allow-all for both
    consumers, and flask-cors compiles any other `*` entry as an unanchored
    regex with credentials allowed (utils/cors_boot_log.py);
  * gevent missing -- Flask-SocketIO would fall back to the Werkzeug dev
    server.

The app.py cases run `import app` in a fresh interpreter, the same way the CI
import smoke does: app.py patches gevent at import and is not importable under
pytest (.coveragerc omits it).
"""

import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config.config import _parse_cors_origins, validate_cors_origins  # noqa: E402

_ROOT = os.path.join(os.path.dirname(__file__), "..")

# `sys.modules["gevent"] = None` makes `from gevent import monkey` raise
# ImportError, as a missing package would.
_WITHOUT_GEVENT = 'import sys; sys.modules["gevent"] = None; import app'


def _validate(raw, *, debug=False):
    """validate_cors_origins on a raw CORS_ORIGINS value, via the real parser."""
    validate_cors_origins(raw, _parse_cors_origins(raw), debug=debug)


def _import_app(code="import app", **env):
    """Run `code` in a fresh interpreter. CORS_ORIGINS and FLASK_DEBUG come only
    from `env`, and one passed as None stays unset."""
    base = {k: v for k, v in os.environ.items() if k not in ("CORS_ORIGINS", "FLASK_DEBUG")}
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=_ROOT,
        env={**base, "LOG_LEVEL": "WARNING", **{k: v for k, v in env.items() if v is not None}},
        capture_output=True,
        text=True,
        timeout=60,
    )


class TestValidateCorsOrigins(unittest.TestCase):
    def test_exact_origins_pass(self):
        for raw in (
            "https://genosai.dev",
            "https://genosai.dev,https://app.genosai.dev",
            # Explicit, as the compose stack sets it: a choice, not a fallback.
            "http://localhost:3000",
        ):
            with self.subTest(raw=raw):
                _validate(raw)

    def test_unset_or_blank_is_refused(self):
        for raw in (None, "", "  ", ",", " , "):
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(RuntimeError, "unset or blank"):
                    _validate(raw)

    def test_a_wildcard_is_refused(self):
        for raw in (
            "*",
            " * ",
            "https://genosai.dev,*",
            "https://*.genosai.dev",
            "https://genosai.dev,https://*.example.com",
        ):
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(RuntimeError, "wildcard"):
                    _validate(raw)

    def test_the_refusal_names_the_entry(self):
        with self.assertRaisesRegex(RuntimeError, r"'https://\*\.example\.com'"):
            _validate("https://genosai.dev,https://*.example.com")

    def test_debug_allows_a_wildcard_or_nothing(self):
        for raw in ("*", "https://*.genosai.dev", None, "  "):
            with self.subTest(raw=raw):
                _validate(raw, debug=True)


class TestAppBoot(unittest.TestCase):
    def test_exact_origins_import(self):
        result = _import_app(CORS_ORIGINS="https://genosai.dev")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_unset_stops_the_import(self):
        result = _import_app(CORS_ORIGINS=None)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("RuntimeError: CORS_ORIGINS is unset or blank", result.stderr)

    def test_unset_imports_with_flask_debug(self):
        result = _import_app(CORS_ORIGINS=None, FLASK_DEBUG="true")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_wildcard_stops_the_import(self):
        for raw in ("*", "https://*.genosai.dev"):
            with self.subTest(raw=raw):
                result = _import_app(CORS_ORIGINS=raw)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("RuntimeError: CORS_ORIGINS contains a wildcard", result.stderr)

    def test_a_wildcard_imports_with_flask_debug(self):
        result = _import_app(CORS_ORIGINS="*", FLASK_DEBUG="true")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_no_gevent_stops_the_import(self):
        result = _import_app(_WITHOUT_GEVENT, CORS_ORIGINS="https://genosai.dev")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("FATAL: gevent is not installed", result.stderr)

    def test_no_gevent_falls_back_with_flask_debug(self):
        result = _import_app(
            _WITHOUT_GEVENT + '; assert app._ASYNC_MODE == "threading"',
            CORS_ORIGINS="https://genosai.dev",
            FLASK_DEBUG="true",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("falling back to threading", result.stderr)


if __name__ == "__main__":
    unittest.main()

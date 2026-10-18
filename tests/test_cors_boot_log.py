"""describe_cors_allow_list — the one boot line that makes the CORS allow-list
legible instead of an invisible outage.

A wrong or too-narrow allow-list fails with NO Access-Control-* headers at all
(engineio's origin guard returns a bare 400 before any header is attached), so
the browser reports only "No 'Access-Control-Allow-Origin' header is present"
— indistinguishable from the service being down. app.py logs this line once at
import; these tests pin the parts an operator depends on.

Pinned here on purpose:
  * LEVELS. INFO only when nothing is wrong. WARNING for the shapes that are
    outages-in-waiting, so they still print on a service running
    LOG_LEVEL=WARNING (which is exactly what CI sets, and what
    CustomLogger.setup_logger applies to both the logger and its handler).
  * The raw env string AND the parsed list both appear as `repr`, so stray
    whitespace / quotes / trailing slashes are visible on sight.
  * BOTH consumer names appear: one list feeds engineio and flask-cors, and
    they do not agree on what matches — so a message must not report a flagged
    entry as dead everywhere when flask-cors is still answering /health on it.
  * Exactly ONE physical line per case — RailwayJSONFormatter emits one JSON
    object per line.
  * app.py calls it at MODULE level, not inside `if __name__ == "__main__"`, so
    the CI import smoke exercises it. Asserted against app.py's source because
    app.py cannot be imported here (.coveragerc omits it: its module level runs
    only in a fresh import-smoke process).

Raw values are pushed through the real config parser rather than hand-built
lists, so the parse -> describe path is covered end to end.
"""

import logging
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config.config import _parse_cors_origins  # noqa: E402
from utils.cors_boot_log import describe_cors_allow_list  # noqa: E402

_APP_PY = os.path.join(os.path.dirname(__file__), "..", "app.py")


def _describe(raw):
    """(level, message) for a raw CORS_ORIGINS value, via the real parser."""
    return describe_cors_allow_list(raw, _parse_cors_origins(raw))


class TestDescribeCorsAllowList(unittest.TestCase):
    def test_healthy_list_is_info_and_names_both_consumers(self):
        level, msg = _describe("https://genosai.dev,https://app.genosai.dev")
        self.assertEqual(level, logging.INFO)
        self.assertIn("['https://genosai.dev', 'https://app.genosai.dev']", msg)
        self.assertIn("engineio", msg)
        self.assertIn("flask-cors", msg)
        self.assertIn("EXACT STRING", msg)

    def test_unset_falls_back_to_localhost_and_warns(self):
        # In production this is a total outage that is silent today.
        for raw in (None, ""):
            with self.subTest(raw=raw):
                level, msg = _describe(raw)
                self.assertEqual(level, logging.WARNING)
                self.assertIn("CORS_ORIGINS is unset", msg)
                self.assertIn("['http://localhost:3000']", msg)

    def test_wildcard_warns(self):
        level, msg = _describe("*")
        self.assertEqual(level, logging.WARNING)
        self.assertIn("WIDE OPEN", msg)

    def test_wildcard_entry_inside_a_list_warns(self):
        # engineio treats any list containing "*" as allow-all, not just the
        # bare "*" value, so this is just as wide open.
        level, msg = _describe("https://genosai.dev,*")
        self.assertEqual(level, logging.WARNING)
        self.assertIn("WIDE OPEN", msg)

    def test_whitespace_only_value_fails_closed_like_unset(self):
        # "  " and "," survive `if not raw` and used to split to [], which is
        # engineio's "CORS handling completely disabled" value — verified
        # against the pinned 4.13.3, /socket.io/ then answered 200 to any
        # origin. The parser now gives them the unset fallback (MIP-719), so
        # they fail closed, and the warning still quotes the bad value.
        for raw in ("  ", ",", " , "):
            with self.subTest(raw=raw):
                self.assertEqual(_parse_cors_origins(raw), ["http://localhost:3000"])
                level, msg = _describe(raw)
                self.assertEqual(level, logging.WARNING)
                self.assertIn(f"CORS_ORIGINS is blank ({raw!r})", msg)

    def test_an_empty_list_is_still_reported_as_wide_open(self):
        # The parser can no longer produce [], but the diagnostic must not
        # go quiet if some future caller hands it one.
        level, msg = describe_cors_allow_list("x", [])
        self.assertEqual(level, logging.WARNING)
        self.assertIn("EMPTY allow-list", msg)

    def test_unmatchable_entries_warn_and_are_quoted(self):
        # Measured against the pinned flask-cors 6.0.5 / engineio 4.13.3:
        # engineio refuses all of these (exact-string compare), and flask-cors
        # also refuses the first three. The uppercase one is the trap the
        # message has to name: flask-cors matches literals case-insensitively,
        # so /health keeps answering with an ACAO while /socket.io/ is dead.
        for raw in (
            "https://genosai.dev/",  # trailing slash
            "genosai.dev",  # no scheme
            "https://genosai.dev/app",  # path
            "https://GENOSAI.dev",  # uppercase host
        ):
            with self.subTest(raw=raw):
                level, msg = _describe(raw)
                self.assertEqual(level, logging.WARNING)
                self.assertIn(repr([raw]), msg)
                self.assertIn("/socket.io/", msg)
        # The uppercase case must not be reported as dead everywhere.
        _, msg = _describe("https://GENOSAI.dev")
        self.assertIn("case-insensitively", msg)

    def test_pattern_entries_are_reported_as_a_hole_not_as_inert(self):
        # A '*' inside an entry is the one flagged shape that makes something
        # MORE permissive, so it gets its own branch. Measured on the pinned
        # stack: engineio never expands it (every origin refused at
        # /socket.io/), while flask-cors compiles it as an UNANCHORED regex --
        # origins=['https://*.genosai.dev'] answers /health 200 with
        # Access-Control-Allow-Origin: https://xgenosai.dev.evil.example and
        # allow-credentials: true. Reporting that as "cannot match" would tell
        # an operator to stop looking at a live credentialed-CORS hole.
        for raw in ("https://*.genosai.dev", "https://genosai.dev,https://*.example.com"):
            with self.subTest(raw=raw):
                level, msg = _describe(raw)
                self.assertEqual(level, logging.WARNING)
                self.assertIn("UNANCHORED", msg)
                self.assertIn("EXACT STRING", msg)
                self.assertNotIn("WIDE OPEN", msg)  # that is the bare "*" case

    def test_raw_value_is_shown_verbatim(self):
        raw = " https://genosai.dev , https://app.genosai.dev "
        level, msg = _describe(raw)
        self.assertEqual(level, logging.INFO)
        self.assertIn(f"CORS_ORIGINS={raw!r}", msg)

    def test_every_case_is_one_physical_ascii_line(self):
        # One line because RailwayJSONFormatter emits one JSON object per line.
        # ASCII because this runs at import, before anything has established
        # that stdout is UTF-8; a UnicodeEncodeError here would replace the
        # diagnostic with a logging traceback on stderr.
        for raw in (
            None,
            "*",
            "  ",
            "https://genosai.dev",
            "https://genosai.dev/",
            "https://*.genosai.dev",
            " a , b ",
        ):
            with self.subTest(raw=raw):
                _, msg = _describe(raw)
                self.assertNotIn("\n", msg)
                msg.encode("ascii")  # raises UnicodeEncodeError if not ASCII


class TestAppLogsItAtImport(unittest.TestCase):
    def test_called_at_module_level_not_in_main_block(self):
        # app.py is not importable here (gevent patch + .coveragerc omit), so
        # pin the placement from its source: the call must precede the
        # __main__ guard, or the CI import smoke stops exercising it and the
        # line disappears under any non-`python app.py` entrypoint.
        with open(_APP_PY, encoding="utf-8") as fh:
            source = fh.read()
        call = source.find("describe_cors_allow_list(Config.CORS_ORIGINS_RAW")
        main_guard = source.find('if __name__ == "__main__":')
        self.assertNotEqual(call, -1, "app.py no longer logs the CORS allow-list at boot")
        self.assertNotEqual(main_guard, -1)
        self.assertLess(call, main_guard)
        # ...and unindented, or it would be inside some function defined above
        # the guard and never run on import at all.
        calling_line = source[source.rfind("\n", 0, call) + 1 : call]
        self.assertEqual(
            calling_line, calling_line.lstrip(), "the call is nested, not module level"
        )


if __name__ == "__main__":
    unittest.main()

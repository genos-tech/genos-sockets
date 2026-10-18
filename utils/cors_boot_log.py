"""One-line boot diagnostic for the effective CORS allow-list.

Why this module exists at all: when the allow-list is wrong or too narrow the
failure produces NO ``Access-Control-*`` headers whatsoever. python-engineio's
origin guard (``Server.handle_request``) answers a bare
``400 Not an accepted origin.`` *before* method dispatch and before any CORS
header is attached, so it blocks plain GET/POST polls and WebSocket upgrades as
well as preflights, and the browser can only report it as "No
'Access-Control-Allow-Origin' header is present" + ``net::ERR_FAILED`` -- the
same shape a browser shows when the service is simply unreachable.

engineio is not silent about the rejection, but it is close: ``_log_error_once``
logs ``<origin> is not an accepted origin.`` at ERROR for the FIRST rejection in
the process and drops every later one to INFO -- including a rejection of a
*different* origin, because all of them share the one ``bad-origin`` message key
(verified against the pinned 4.13.3). So a service running ``LOG_LEVEL=WARNING``
shows nothing at all, and even at INFO the line names one origin that was
refused rather than the list that was in force. This line names what IS allowed,
once, before any client has tried.

Why the text (and not just the call) lives here: ``app.py``'s module level is
never executed under pytest -- see ``.coveragerc``, which omits ``app.py``
because it is "exercised by the CI import-smoke step in a fresh process". A
pure function is testable; an f-string inside app.py is not. Stdlib-only imports
so this cannot pull un-monkey-patched blocking I/O into app.py's import chain.
ASCII-only text: this runs before anything has established that stdout is UTF-8,
and a UnicodeEncodeError inside a boot log would replace the diagnostic with a
logging traceback.

Both consumers in ``app.py`` are handed the *same* ``Config.CORS_ORIGINS``
object (``SocketIO(cors_allowed_origins=...)`` for engineio and
``CORS(resources={... 'origins' ...})`` for flask-cors), and they do NOT match it
identically. Measured against the pinned flask-cors 6.0.5 / python-engineio
4.13.3, for an entry this module flags:

* engineio refuses it for every origin -- it compares by exact string.
* flask-cors still answers ``/health`` and ``/`` for an uppercase host (it
  matches literals case-insensitively) and for an entry containing ``*`` (any
  ``*`` makes it compile the entry as an UNANCHORED regex, so
  ``https://*.genosai.dev`` also matches ``https://xgenosai.dev.evil.example``,
  and ``supports_credentials=True`` sends allow-credentials with it).

So a flagged entry means "sockets dead, HTTP still answering" -- and for a ``*``
entry it is a live credentialed-CORS hole, not an inert one. Both halves are
said out loud in the messages below, because an operator who reads "cannot
match" stops looking.
"""

import logging
import re

# A browser Origin header is always scheme + host[:port] -- lowercase, no path,
# no trailing slash -- so an entry not shaped like this can never match one.
_ORIGIN_SHAPE = re.compile(r"\Ahttps?://[^/\s]+\Z")

_BOTH = "BOTH engineio (/socket.io/) and flask-cors (/health, /)"

# Said in every message that reports a problem: it is the single fact that
# turns "no Access-Control-Allow-Origin" in a browser console into a config fix.
_EXACT = "engineio compares by EXACT STRING"


def _suspect(entry):
    """True for an entry engineio can never match against an Origin header.

    A trailing slash, a path, a missing scheme, or an uppercase host. Entries
    containing ``*`` are handled by their own branch below -- they are not
    merely dead, they widen flask-cors.
    """
    return not _ORIGIN_SHAPE.match(entry) or entry != entry.lower()


def describe_cors_allow_list(raw, parsed):
    """Return ``(log level, one-line message)`` for the effective allow-list.

    ``raw`` is the unparsed ``CORS_ORIGINS`` env value (``None`` when unset) and
    ``parsed`` is ``Config.CORS_ORIGINS``. Both are rendered with ``repr`` so
    stray whitespace, quotes and trailing slashes are visible on sight.

    Level policy: INFO only when nothing is wrong. WARNING for the shapes that
    are outages-in-waiting (localhost-only fallback, wildcard, an empty list,
    entries engineio cannot match) so they survive a service configured with
    ``LOG_LEVEL=WARNING``. The message is always a single physical line --
    RailwayJSONFormatter needs one JSON object per line.
    """
    # engineio treats the string "*" AND any list containing "*" as allow-all.
    if parsed == "*" or (isinstance(parsed, list) and "*" in parsed):
        return (
            logging.WARNING,
            f"CORS allow-list is WIDE OPEN for {_BOTH}: CORS_ORIGINS={raw!r} -> {parsed!r}. "
            "supports_credentials=True is also set, so any third-party page can open a "
            "credentialed connection; outside local dev list the exact origins instead.",
        )
    # A whitespace/comma-only value now parses to the same fallback as unset
    # (config._parse_cors_origins, MIP-719); say which one it was.
    if not raw or not raw.replace(",", "").strip():
        what = "unset" if not raw else f"blank ({raw!r})"
        return (
            logging.WARNING,
            f"CORS_ORIGINS is {what}: {_BOTH} fall back to the dev-only allow-list {parsed!r}. "
            "In a deployed environment EVERY browser origin is then refused with a header-less "
            '400 ("Not an accepted origin.") that the browser can only report as a missing '
            "Access-Control-Allow-Origin. Set CORS_ORIGINS to the exact scheme://host the app "
            "is served from (comma-separated, no trailing slash).",
        )
    # A value that is only whitespace/commas survives the `if not raw` guard but
    # splits to [], and [] is python-engineio's magic "CORS handling is
    # completely disabled" value: the origin guard is skipped and _cors_headers
    # returns early, so /socket.io/ answers 200 to ANY origin (verified against
    # the pinned 4.13.3). Browsers still block for lack of an ACAO header, but
    # non-browser clients are unrestricted -- the one shape here that fails open.
    if parsed == []:
        return (
            logging.WARNING,
            f"CORS_ORIGINS={raw!r} parsed to an EMPTY allow-list {parsed!r}, which engineio "
            "treats as CORS handling being disabled entirely: /socket.io/ then accepts any "
            "origin (no Access-Control-Allow-Origin is emitted, so browsers still fail). This "
            "is almost certainly a whitespace- or comma-only value; set CORS_ORIGINS to the "
            "exact scheme://host the app is served from.",
        )
    # Kept ahead of the shape scan and worded separately: a pattern entry is the
    # only flagged shape that makes something MORE permissive, so calling it
    # unmatchable (true of engineio) would bury a live hole in flask-cors.
    patterns = [o for o in parsed if "*" in o]
    if patterns:
        return (
            logging.WARNING,
            f"CORS allow-list {parsed!r} (CORS_ORIGINS={raw!r}) contains pattern entries "
            f"{patterns!r}, which the two consumers read differently: {_EXACT} and never "
            "expands them, so /socket.io/ refuses every origin they were meant to cover, while "
            "flask-cors compiles any entry containing '*' as an UNANCHORED regex, so /health "
            "and / can echo Access-Control-Allow-Origin (plus allow-credentials) to unintended "
            "origins such as https://sub.example.evil.example. List the exact origins instead.",
        )
    suspect = [o for o in parsed if _suspect(o)]
    if suspect:
        return (
            logging.WARNING,
            f"CORS allow-list {parsed!r} (CORS_ORIGINS={raw!r}) contains entries {suspect!r} "
            f"that /socket.io/ can never match, because {_EXACT}: a trailing slash, a path, a "
            "missing scheme or an uppercase host is refused with a header-less 400 the browser "
            "reports as a missing Access-Control-Allow-Origin. flask-cors matches literals "
            "case-insensitively, so an uppercase host keeps answering /health and / -- HTTP "
            "looks healthy while every socket is dead.",
        )
    return (
        logging.INFO,
        f"CORS allow-list for {_BOTH}: {parsed!r} (CORS_ORIGINS={raw!r}) -- {_EXACT}, so a "
        "trailing slash or a scheme/host typo is refused with a header-less 400 the browser "
        "reports as a missing Access-Control-Allow-Origin.",
    )

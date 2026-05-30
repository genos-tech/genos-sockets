"""Observability for the (intended-to-be-retired) legacy chat WS
handlers on the `/` namespace.

Pairs with `origin.middleware.legacy_chat_traffic` (the Django side).
After the chat v3 cutover, every chat WS event flows through the `/v3`
namespace handlers in `backend/socketio_events_v3/`. The legacy `/`
namespace events `message`, `thread_message`, `message_reaction` are
still registered but no longer expected to fire.

Before the cleanup tracks delete them, we need confidence nothing is
still emitting on the legacy events. This module gives each legacy
handler a one-line entry log + an in-memory counter so the deletion
gate can confirm zero traffic before the irreversible delete.

Counters are per-process and reset on restart — the log stream is the
source of truth for cross-restart aggregation.
"""

import threading
from collections import defaultdict

from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()


_lock = threading.Lock()
_counters = defaultdict(int)  # event-name -> hit count
_first_seen = {}  # event-name -> ISO timestamp
_last_seen = {}  # event-name -> ISO timestamp


# Events that should have zero traffic on the legacy `/` namespace
# post-v3. Anything outside this list (heartbeat, team-join, etc.) is
# unrelated and not part of the chat retirement.
LEGACY_CHAT_EVENTS = (
    "message",
    "thread_message",
    "message_reaction",
)


def record_legacy_chat_event(event_name, user_name=None, user_id=None):
    """Log + count a hit on a legacy chat WS event.

    Call this at the top of each legacy chat handler. The deletion gate
    reads either the log stream (for cross-restart aggregation) or the
    `/api/admin/legacy-chat-ws-traffic` Django endpoint (one-shot
    snapshot per worker process).
    """

    from datetime import datetime, timezone

    ts = datetime.now(timezone.utc).isoformat()
    with _lock:
        _counters[event_name] += 1
        _first_seen.setdefault(event_name, ts)
        _last_seen[event_name] = ts
    # WARN (not INFO) so the deletion gate's log query can be specific:
    # any hit at all is alert-worthy.
    logger.warning(
        "[legacy-chat-ws-traffic] event=%s user=%s id=%s",
        event_name,
        user_name,
        user_id,
    )


def get_counters_snapshot():
    """Read-only snapshot of the in-process counters."""
    with _lock:
        return {
            "counters": dict(_counters),
            "first_seen": dict(_first_seen),
            "last_seen": dict(_last_seen),
        }


def reset_counters():
    """Drop all accumulated state. Useful when starting a fresh
    observation window without restarting the Flask process."""
    with _lock:
        _counters.clear()
        _first_seen.clear()
        _last_seen.clear()

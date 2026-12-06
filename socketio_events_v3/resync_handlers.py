"""
Reconnect resync event: `resync`.

Replays events the client missed while disconnected. Without this, a
client that drops its socket (mobile network blip, laptop sleep,
backgrounded tab) has no way to catch up except a full delta refetch
for every channel — which is expensive and loses correlation IDs.

Protocol:

  Client emits:
      "resync", {
        "channel_ids": ["<uuid>", "<uuid>", ...],
        "since": "<ISO timestamp>",   // last server_time the client has
        "correlation_id": "<str>"
      }

  If `channels/changed` fails with anything but a 404, nothing is fetched and
  the ack is `{ok: false, code: "BACKEND_ERROR"}`: the client retries later.

  Handler calls, for each channel_id, BOTH:
      GET /api/v3/channels/{id}/messages/?since=<since>   (top-level)
      GET /api/v3/channels/{id}/threads/?since=<since>    (thread replies)

  And merges them into a single envelope per channel.

  Returns:
      ok_ack(data={
        "channels": [
          {
            "channel_id": "<uuid>",
            "envelope": {
              "server_time": "<iso>",      // earlier of the two server_times
              "force_full_reload": <bool>, // OR of the two endpoint signals
              "data": {
                "messages": [<top-level Message>, ...],
                "thread_messages": [<reply Message>, ...],
                "deletes": [<message_uuid>, ...]
              }
            }
          },
          ...
        ],
        "errors": [{ "channel_id": "<uuid>", "error": "<str>" }]
      })

Why the EARLIER server_time for the envelope: the `/messages/` and
`/threads/` calls are sequential, so they capture different points in
time. If a top-level message is created between the two calls, it
might be returned by neither (the `/messages/` call's since-window
already passed). Using the earlier server_time as the next-sync
watermark means we'll re-fetch a small overlap window on the next
sync — the store-level upsert is idempotent so dupes are harmless, but
the alternative (using the later time) risks SKIPPING that interleaved
write entirely.

The client applies each envelope to its IDB like a normal delta sync,
then advances BOTH per-channel checkpoints (`v3:msgs:<id>` and
`v3:thrd:<id>`) to `envelope.server_time` so subsequent `syncChannel`
calls fetch only newer rows.

Per-channel failures become an entry in `errors` rather than killing
the whole batch — one stale/deleted channel id shouldn't block resync
for the rest.
"""

from flask import request

from socketio_events_v3._helpers import (
    BackendError,
    ensure_correlation_id,
    err_ack,
    logger,
    ok_ack,
    with_ack,
)
from socketio_events_v3._http import django_call, get

MAX_CHANNELS_PER_RESYNC = 200


def _earlier(ts_a, ts_b):
    """Pick the lexicographically smaller ISO 8601 timestamp.

    `server_time` is always an ISO string from DRF, so a string compare
    is a valid temporal compare for the same timezone (always UTC `Z`
    here). Safer than parsing into datetimes (avoids tz-aware vs naive
    drift, no datetime allocation in a hot path).
    """
    if not ts_a:
        return ts_b
    if not ts_b:
        return ts_a
    return ts_a if ts_a < ts_b else ts_b


def _merge_envelope_per_channel(messages_env, threads_env):
    """Combine the two endpoint envelopes for one channel into a single
    resync envelope. Returns the dict the client unpacks in
    `applyResyncBatch`.

    - `server_time`: earlier of the two (see module docstring).
    - `force_full_reload`: OR of the two. Forcing a full reload on
      EITHER stream blows away the whole channel locally, which is
      what we want — a stale top-level checkpoint usually means the
      thread checkpoint is stale too.
    - `data.messages` / `data.thread_messages`: pass-through from the
      respective endpoint payloads.
    - `data.deletes`: union of any reported by either endpoint. The
      current backend always returns empty here; the union is
      future-proofing for when purge / GDPR scrubbing populates it.
    """
    m_data = (messages_env or {}).get("data") or {}
    t_data = (threads_env or {}).get("data") or {}
    return {
        "server_time": _earlier(
            (messages_env or {}).get("server_time"),
            (threads_env or {}).get("server_time"),
        ),
        "force_full_reload": bool(
            (messages_env or {}).get("force_full_reload")
            or (threads_env or {}).get("force_full_reload")
        ),
        "data": {
            "messages": m_data.get("messages") or [],
            "thread_messages": t_data.get("messages") or [],
            "deletes": list({*(m_data.get("deletes") or []), *(t_data.get("deletes") or [])}),
        },
    }


def changed_channel_ids(call, access_token, since):
    """Ask the API which of the caller's chats have anything newer than `since` (MIP-2734).

    Returns `(changed, known, server_time)`: the chat ids to ask about, every chat id the caller is in, and
    the instant the answer is as of. Returns None whenever the answer can't be trusted (no `since`, the API
    answers "all", the endpoint doesn't exist yet in an older deploy (404), an odd shape): the caller
    then asks about every chat, exactly as before. Any other failure is raised (a timeout, 5xx or 429 in practice): the API
    is struggling, and two calls for every chat would multiply its load (MIP-2888). `call` is the caller module's own `django_call`, so a test
    that patches it there patches this too.

    Skipping is safe because the answer only ever removes a call whose result would be empty: the
    per-chat delta views still do every membership and retention check for any chat that is asked about.
    """
    if not since:
        return None
    try:
        resp = call(
            access_token=access_token,
            method=get,
            url="api/v3/channels/changed/",
            queries={"since": since},
        )
    except BackendError as e:
        if not str(e).startswith("404"):
            logger.warning(f"v3 resync: channels/changed failed, not replaying err={e}")
            raise
        logger.warning(f"v3 resync: channels/changed missing, asking about every chat err={e}")
        return None
    if (
        not isinstance(resp, dict)
        or resp.get("all") is not False
        or not isinstance(resp.get("channel_ids"), list)
        or not isinstance(resp.get("known_ids"), list)
        or not resp.get("server_time")
    ):
        return None
    return (
        {str(c) for c in resp["channel_ids"]},
        {str(c) for c in resp["known_ids"]},
        resp["server_time"],
    )


def unchanged_envelope(server_time):
    """The resync envelope for a chat nothing happened in: what the two per-chat views would have said."""
    return {
        "server_time": server_time,
        "force_full_reload": False,
        "data": {"messages": [], "thread_messages": [], "deletes": []},
    }


def register_resync_events(socketio, namespace):
    @socketio.on("resync", namespace=namespace)
    @with_ack("resync")
    def handle_resync(payload):
        corr = ensure_correlation_id(payload)
        channel_ids = payload.get("channel_ids") or []
        since = payload.get("since")

        if not isinstance(channel_ids, list):
            return err_ack(
                "VALIDATION_FAILED",
                "channel_ids must be a list.",
                correlation_id=corr,
            )
        if len(channel_ids) > MAX_CHANNELS_PER_RESYNC:
            return err_ack(
                "VALIDATION_FAILED",
                f"channel_ids exceeds cap of {MAX_CHANNELS_PER_RESYNC}.",
                correlation_id=corr,
            )

        access_token = request.headers.get("Authorization")
        if not access_token:
            return err_ack(
                "UNAUTHENTICATED",
                "Missing access token.",
                correlation_id=corr,
            )

        # Per-channel delta fetch. Membership / authz is enforced by
        # the REST endpoint (404 on non-member). We collect successes;
        # per-channel failures become an entry in `errors` rather than
        # killing the whole batch.
        results = []
        errors = []
        queries = {"since": since} if since else {}
        # One call says which chats changed; the rest get an empty envelope without a call each (MIP-2734).
        # A chat the API does not list as the caller's still goes to its own view, whose 404 is the answer.
        # A BackendError here becomes a BACKEND_ERROR ack, and the client asks again later.
        verdict = changed_channel_ids(django_call, access_token, since)
        for channel_id in channel_ids:
            if verdict is not None:
                changed, known, as_of = verdict
                if str(channel_id) in known and str(channel_id) not in changed:
                    results.append(
                        {"channel_id": channel_id, "envelope": unchanged_envelope(as_of)}
                    )
                    continue
            try:
                messages_env = django_call(
                    access_token=access_token,
                    method=get,
                    url=f"api/v3/channels/{channel_id}/messages/",
                    queries=queries,
                )
                threads_env = django_call(
                    access_token=access_token,
                    method=get,
                    url=f"api/v3/channels/{channel_id}/threads/",
                    queries=queries,
                )
                envelope = _merge_envelope_per_channel(messages_env, threads_env)
                results.append({"channel_id": channel_id, "envelope": envelope})
            except BackendError as e:
                logger.warning(
                    f"v3 resync partial failure channel={channel_id} err={e} corr={corr}"
                )
                errors.append({"channel_id": channel_id, "error": str(e)})

        logger.info(
            f"v3 resync ok user={request.args.get('userId')} "
            f"channels={len(channel_ids)} success={len(results)} "
            f"errors={len(errors)} corr={corr}"
        )
        return ok_ack(
            data={"channels": results, "errors": errors},
            correlation_id=corr,
        )

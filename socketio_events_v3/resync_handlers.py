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

  Handler calls, for each channel_id:
      GET /api/v3/channels/{id}/messages/?since=<since>

  Returns:
      ok_ack(data={
        "channels": [
          {
            "channel_id": "<uuid>",
            "envelope": <DeltaEnvelope>    // {server_time, messages, deletes, ...}
          },
          ...
        ]
      })

The client applies each envelope to its IDB like a normal delta sync,
then stores the max `server_time` across all envelopes as its new
checkpoint.

Future extensions (not in this commit):
  - Include thread-delta + reaction-changed sub-deltas in each envelope.
  - Bound the result size: if `total messages > N`, set
    `force_full_reload=true` on the channel and let the client drop
    its IDB for that channel before applying.
  - Cap the `channel_ids` list length (e.g. 200) to avoid a malicious
    client requesting a giant batch.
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
        for channel_id in channel_ids:
            try:
                envelope = django_call(
                    access_token=access_token,
                    method=get,
                    url=f"api/v3/channels/{channel_id}/messages/",
                    queries=queries,
                )
                results.append({"channel_id": channel_id, "envelope": envelope})
            except BackendError as e:
                logger.warning(
                    f"v3 resync partial failure channel={channel_id} err={e} " f"corr={corr}"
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

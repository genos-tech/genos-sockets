# genos-sockets

The real-time messaging backend for Genos: a Flask + Socket.IO server that
handles chat delivery, join/approve/reject flows, mentions, reactions, and
heartbeats. It authenticates clients with JWT and calls the Django backend
([genos-api](https://github.com/genos-tech/genos-api)) for the actual data
operations, then broadcasts the results over Socket.IO rooms.

- **Runtime:** Python 3.13, Flask, Flask-SocketIO
- **Concurrency:** gevent (`monkey.patch_all()` at the very top of `app.py`);
  falls back to threading async mode if gevent isn't installed
- **AuthN:** JWT (Flask-JWT-Extended), shared secret with genos-api
- **Server:** `python app.py` (`socketio.run`), **not** gunicorn
- **Deps:** `Pipfile` / `Pipfile.lock` (pipenv)

## Layout

| Path                       | What it is                                                       |
| -------------------------- | ---------------------------------------------------------------- |
| `app.py`                   | Entry point — gevent patch, Flask app, `/health`, handler wiring |
| `config/config.py`         | Env-driven config (secrets, CORS, Django base URL)               |
| `socketio_events/`         | Socket.IO event handlers (join, approve, mention, reaction…)     |
| `socketio_events_v3/`      | v3 channel/subscribe/resync handlers                             |
| `django_request_handlers/` | HTTP client to genos-api (token-forwarding, caching, retries)    |
| `utils/`                   | Logging, mention resolution, ack helpers                         |
| `tests/`                   | pytest suite (`pytest.ini`)                                      |
| `WEBSOCKET_EVENTS.md`      | Event reference — every event and the room it goes to            |

## Environment variables

Read in `config/config.py` and `app.py`:

| Variable           | Default                        | Notes                                                |
| ------------------ | ------------------------------ | ---------------------------------------------------- |
| `PORT`             | `8889`                         | Listen port (Railway injects this).                  |
| `DJANGO_BASEURL`   | `http://localhost:8890/api/v2` | Base URL of genos-api. Set to the real host in prod. |
| `FLASK_SECRET_KEY` | `dev-only-change-me`           | Flask session secret.                                |
| `CORS_ORIGINS`     | `http://localhost:3000`        | Comma-separated exact origins. Required (below).     |
| `FLASK_DEBUG`      | `false`                        | Local debugging only (below).                        |
| `SOCKETS_INTERNAL_SECRET` | _(empty)_               | Signs genos-api's calls to `/internal/*` (below). Unset = those routes answer 503. |
| `SOCKETS_RATE_TYPING` | `6:1` | Token bucket per socket, `burst:per_second`. `typing` events over it are dropped, not relayed. |
| `SOCKETS_RATE_PRESENCE_PING` | `3:0.1` | Same, for `presence.ping` (the phone app sends one about every 55 s). |
| `SOCKETS_RATE_HEARTBEAT` | `5:0.2` | Same, for the legacy `heartbeat`. |
| `SOCKETS_MAX_CONNECTIONS_PER_USER` | `20` | Open sockets per verified user (both namespaces together); the next connect is refused. `0` = off. |
| `SOCKETS_MAX_CONNECTIONS_PER_IP` | `100` | Open sockets per client address, counted before the token is checked. `0` = off. |
| `SOCKETS_BAD_TOKEN_TTL_SECONDS` | `30` | How long a token genos-api answered 401/403 for is refused without asking again (only its hash is kept). `0` = off. |
| `SOCKETS_TRUSTED_PROXY_HOPS` | `1` | Proxies in front of this service; the client address is the `X-Forwarded-For` entry that many places from the right. |
| `TRUST_CLOUDFLARE_IP` | off | `1` = when the last `X-Forwarded-For` entry is a Cloudflare address, the per-address limit counts `CF-Connecting-IP` instead. Only for a service whose every connection comes through our own Cloudflare zone; `app.genosai.dev` does not. The range list is in `utils/cloudflare.py`; compare it monthly with `python scripts/check_cloudflare_ranges.py`. |

There is no JWT key: this service never verifies a token itself. Every event
forwards the client's bearer token to genos-api, which does.

Outside `FLASK_DEBUG=true` the server refuses to start if `CORS_ORIGINS` is
unset or blank (every browser origin would be refused), if an entry contains
`*` (allow-all, or an unanchored pattern, both with credentials), or if gevent
isn't installed (it would serve on the Werkzeug dev server).

## Calls to genos-api

Every call carries the person's own token, and with `SOCKETS_INTERNAL_SECRET` set also
`X-Genos-Timestamp` and `X-Genos-Signature` over `"<timestamp>." + "relay:" + <token>` (MIP-3628).
The signature says the call was made here and gives no extra rights. genos-api then adds private
keys to its answer, all starting with `_`: who in a room an event is for (`_only_to`,
`_reply_counts`, `_copies`) and whether a new Inbox row is shown live (`_quiet`). They are taken out before
anything is sent on. Without the secret, or with a genos-api that does not know it, nothing changes.

## Internal routes (genos-api → this service)

`POST /internal/broadcast/task-comment` re-sends a task-comment change to the
project room `prj-<projectId>` as the `wsType: "task"` event the app already
handles. genos-api calls it after it commits a comment written **outside** the
`task_comment` socket handler (the agent's and MCP's comment tools, undo, plain
REST), which nothing announced before (MIP-1336). It also sends `task.comment_changed` on `/v3`,
for the phone app (MIP-3740; see [WEBSOCKET_EVENTS.md](WEBSOCKET_EVENTS.md)).

- Body: `{"projectId", "taskId", "commentId", "action": "created"|"edited"|"deleted",
  "taskCommentCount"?, "isPrivate"?, "channelId"?, "readerIds"?}`. Facts only; no comment text is
  relayed. `channelId` is the project's chat and `readerIds` the readers of the task outside it.
- Auth: `X-Genos-Timestamp` (unix seconds, ±60 s) and
  `X-Genos-Signature: sha256=HMAC_SHA256(SOCKETS_INTERNAL_SECRET, "<timestamp>.<raw body>")`.
  The service is public, so this is the only gate. Give it its own secret, not the
  user-token key and not genos-collab's.
- Answers: `200` sent, `400` malformed body, `401` bad/stale/missing signature,
  `413` body over 4 KB, `503` `SOCKETS_INTERNAL_SECRET` unset.
- This service keeps no message queue, so the broadcast only reaches sockets held
  by **this** process: run a single instance.

`POST /internal/broadcast/todo` (MIP-1626) tells a person's open apps that their to-dos changed.
A to-do written over MCP, by the in-app agent or by another REST client was saved and announced to
nobody, so the To-do page showed it only after a reload. genos-api calls this after the write
commits.

- Body: `{"userId", "teamId"?}`, nothing else (max 1 KB). It sends `todo.changed` with
  `{teamId}` to that person's `user:<userId>` room on `/v3`, so every tab of the OWNER hears it
  and nobody else does. No to-do content is relayed; the app re-reads its list with its own
  token. Same auth as above; `413` over 1 KB.

`POST /internal/broadcast/own-message` (MIP-3628) is `/internal/broadcast/message` with a `"userId"`
beside the message: it goes to that person's sockets in the chat's room only.

`POST /internal/broadcast/blocks` (MIP-3628), `{"userId"}`, sends `blocks.changed` to that person's
own devices, which read their list again. Same auth and limits as `/internal/broadcast/todo`.

`POST /internal/broadcast/huddle-ring` (MIP-3965), `{"userId", "huddleId"}`, sends
`huddle.ring` to that person's own devices when somebody rings them into a running huddle.

`POST /internal/broadcast/huddle-dismissed` (MIP-3895), `{"userId", "huddleId"}`, sends
`huddle.dismissed` to that person's own devices, so a ringing huddle they declined on one stops on
the others. Same auth as the rest.

`POST /internal/broadcast/activity-read` (MIP-3926), `{"userId", "activityIds", "isRead"}`, sends
`activity.read_changed` to that person's own devices, so an activity marked done or not done on one
shows so on the others. Same auth as the rest. An older sockets answers 404, which genos-api only
logs.

`POST /internal/membership/removed` (MIP-1371) takes a person's open sockets out of the
rooms of what they lost (`WEBSOCKET_EVENTS.md` lists the cases). Removing a row in genos-api does not end a socket
that has already joined a room, so the person kept receiving a project's task events and a
chat's messages until their browser reconnected.

- Body: `{"userId", "scope": "team"|"project"|"channel", "teamId", "projectIds": [int],
  "channels": [{"kind": 1-4, "id"}], "leaveTeamRoom"?: true}`, at most 500 of each. A team
  removal also leaves the team's own room. So does `"leaveTeamRoom": true` (MIP-2684), which
  genos-api sends for a person from another team who has nothing left in this one, so they stop
  hearing its members' presence; the notice to their app keeps its `project` or `channel`
  scope. Their own user rooms are never left.
- It sends `membership.removed` to the person's user room (`/v3`) so the app can update its
  lists. Same auth as above; `413` over 64 KB. A person who is not connected is a `200`
  with `"sockets": 0`.

`POST /internal/user/disconnect` (MIP-2241) closes every open socket of a person (both
namespaces) when their credentials end: password reset, deactivation, account deletion or an
operator cutoff. The token is only checked at connect, so a stolen session kept receiving
pushes until it dropped. Body: `{"userId"}`, nothing else (max 1 KB). Same auth as above; `413`
over 1 KB; a person who is not connected is a `200` with `"sockets": 0`. Deploy this BEFORE the
genos-api change that calls it (an older sockets answers 404, which genos-api only logs).

`POST /internal/broadcast/channel` (MIP-1719) tells a person's open apps that a chat APPEARED for
them: a group its owner restored, a group made over REST. The app's own `channel.created` is
emitted by the `channel.create` handler for a chat made in the app, and a delete already reaches
every member (`/internal/membership/removed`), but nothing announced the undo or a chat made by
another client, so it showed up only at the next chat-list refresh. genos-api calls this after the
write commits, once per member.

- Body: `{"userId", "teamId", "channelId", "kind": 1-4}`, nothing else (max 1 KB). It sends
  `channel.appeared` with `{teamId, channelId, kind}` to that person's `user:<userId>` room on
  `/v3`, so every tab of THAT person hears it and nobody else does. No title, member list or
  message is relayed; the app re-reads its chat list with its own token, so what it may see is
  still decided by genos-api. Same auth as above; `413` over 1 KB. A person who is not connected
  is a `200` with `"sockets": 0`.
- The `channel.create` socket handler sends `X-Genos-Relay: sockets` on its create call to
  genos-api, which tells it that this service announces that chat itself (`channel.created`) and
  must not be told again. Deploy this service BEFORE genos-api: an older one sends no such header.

`POST /internal/broadcast/huddle` (MIP-3529) tells a chat's members that a huddle (a call inside the
chat) started, that someone came or went, or that it ended, so the chat list shows it live without
a reload. genos-api calls this after the change commits.

- Body: `{"event": "huddle.started"|"huddle.updated"|"huddle.ended", "huddleId", "channelId",
  "channelKind": 1-4, "participants": [{"id", "userId"}]}` (max 8 KB, 50 people; empty for
  `huddle.ended`). It sends that event with the other four fields to the `channel:<kind>:<id>` room
  on `/v3`. Ids only: anything else in the body is dropped. Same auth as above; `413` over 8 KB.
- Nothing calls it until genos-api has huddles switched on, so it can be deployed first.

## Running locally

```bash
pipenv sync
pipenv run pip install -r requirements-dev.txt   # test tooling

export DJANGO_BASEURL=http://localhost:8890/api/v2
export CORS_ORIGINS=http://localhost:3000

pipenv run python app.py
```

The server listens on `0.0.0.0:$PORT` (default `8889`) and exposes a `/health`
endpoint. `pipenv run pytest` runs the test suite.

## Deployment (Railway)

Configured on the Railway service (declared in genos-platform `.railway/railway.ts`):

- **Builder:** the [`Dockerfile`](Dockerfile), base image pinned by digest.
  Railway uses it although `.railway/railway.ts` names Nixpacks (MIP-2635)
- **Start:** `python app.py`
- **Health check:** `/health` (30s timeout)
- **Restart policy:** `ON_FAILURE`

Set `DJANGO_BASEURL`, `FLASK_SECRET_KEY` and `CORS_ORIGINS` as service
variables. Add `SOCKETS_INTERNAL_SECRET` (the same value genos-api signs with)
to turn on the genos-api → sockets task-comment push.

## CI

`.github/workflows/ci.yml` runs two jobs on push / PR:

- **backend-flask** (required) — `import app` smoke check (verifies the gevent
  monkey-patch + full handler wiring) and `pytest`.
- **backend-flask-lint** (report-only) — `ruff check .`.

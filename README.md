# genos-sockets

The real-time messaging backend for Genos: a Flask + Socket.IO server that
handles chat delivery, join/approve/reject flows, mentions, reactions, and
heartbeats. It authenticates clients with JWT and calls the Django backend
([genos-api](https://github.com/genos-tech/genos-api)) for the actual data
operations, then broadcasts the results over Socket.IO rooms.

- **Runtime:** Python 3.11, Flask, Flask-SocketIO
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

There is no JWT key: this service never verifies a token itself. Every event
forwards the client's bearer token to genos-api, which does.

Outside `FLASK_DEBUG=true` the server refuses to start if `CORS_ORIGINS` is
unset or blank (every browser origin would be refused), if an entry contains
`*` (allow-all, or an unanchored pattern, both with credentials), or if gevent
isn't installed (it would serve on the Werkzeug dev server).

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

Configured by `railway.toml`:

- **Builder:** Nixpacks
- **Start:** `python app.py`
- **Health check:** `/health` (30s timeout)
- **Restart policy:** `ON_FAILURE`

Set `DJANGO_BASEURL`, `FLASK_SECRET_KEY` and `CORS_ORIGINS` as service
variables.

## CI

`.github/workflows/ci.yml` runs two jobs on push / PR:

- **backend-flask** (required) — `import app` smoke check (verifies the gevent
  monkey-patch + full handler wiring) and `pytest`.
- **backend-flask-lint** (report-only) — `ruff check .`.

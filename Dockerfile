# Production image for genos-sockets (Flask + Socket.IO, gevent).
#
# THIS IS WHAT PRODUCTION RUNS: Railway finds a file named `Dockerfile` and
# builds from it, whatever builder the service settings name (build logs and
# deployment records read 2026-11-29, MIP-2635). It mirrors genos-api/Dockerfile
# (python:3.13-slim + pipenv sync) but runs `python app.py` (socketio.run +
# gevent), NOT gunicorn. app.py reads $PORT, binds 0.0.0.0, and exposes a
# /health route.
# python:3.13-slim, pinned by digest (MIP-2269): a re-tagged image cannot change
# what we build on. Dependabot (docker) moves the digest when the tag is rebuilt.
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIPENV_VENV_IN_PROJECT=1 \
    PATH="/app/.venv/bin:$PATH"

# build-essential: gevent / greenlet build C extensions if no wheel is available.
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

# Pinned (MIP-727): an unpinned pipenv meant a new release could change
# how the lock installs, or break the build, with no change in this repo.
# Same version as CI and genos-api.
RUN pip install pipenv==2026.7.1

WORKDIR /app

COPY Pipfile Pipfile.lock ./
RUN pipenv sync

COPY . .

# The process is not root and can only read the code, which stays root's (MIP-3828).
RUN useradd --system --no-create-home genos
USER genos

EXPOSE 8889
CMD ["python", "app.py"]

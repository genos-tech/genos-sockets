"""`X-Content-Type-Options: nosniff` on every HTTP answer (hardening, MIP-2691).

A WSGI wrapper, not a Flask `after_request`: engineio answers its own requests
(`/socket.io/`, including its refusals) before Flask sees them, and those need the header too.
Wrap the app AFTER `SocketIO(app)` has put its middleware in `app.wsgi_app`.
"""

NOSNIFF = ("X-Content-Type-Options", "nosniff")


class NosniffMiddleware:
    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        def _start(status, headers, exc_info=None):
            if not any(name.lower() == NOSNIFF[0].lower() for name, _ in headers):
                headers = [*headers, NOSNIFF]
            return start_response(status, headers, exc_info)

        return self.wsgi_app(environ, _start)


def add_nosniff(app) -> None:
    """Wrap a Flask app (already given to SocketIO) so every answer carries the header."""
    app.wsgi_app = NosniffMiddleware(app.wsgi_app)

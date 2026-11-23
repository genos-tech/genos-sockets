"""No client address, token, email or typed name in the logs (MIP-1788).

Railway keeps every line this service writes, and its retention is not
documented. A line may name an event and the ids it concerns (user, team,
project, chat); it must not carry what a person typed (a team, project or
group name) or where they connected from.

What these pin:

  * the `join_*_request` and `members_added_notice` events log the id of
    the thing, never the name the client sent with it;
  * no source file reads a client address (`remote_addr`,
    `X-Forwarded-For`, `access_route`), so nothing here can log one;
  * `print()` stays out of the service: the only two are the pre-logger
    boot refusals in app.py, which write fixed text to stderr (pinned by
    tests/test_boot_refusals.py).

Run:
    cd genos-sockets && python -m pytest tests/test_log_minimization.py
"""

import ast
import os
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from flask import Flask
from flask_socketio import SocketIO

from socketio_events.join_gm_request_handlers import register_join_gm_request_events
from socketio_events.join_project_request_handlers import (
    register_join_project_request_events,
)
from socketio_events.join_team_request_handlers import register_join_team_request_events
from socketio_events.members_added_notice_handlers import (
    register_members_added_notice_events,
)
from utils.verified_identity import VerifiedUser

ROOT = os.path.join(os.path.dirname(__file__), "..")
REAL = VerifiedUser(user_id="real", name="Real Person", email="real@x.io")


def _app(register):
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")
    register(sio)
    return app, sio


def _client(app, sio):
    return sio.test_client(
        app,
        query_string="teamId=t1&userId=real",
        headers={"Authorization": "Bearer tok"},
    )


def _inbox_ok():
    return {"receiver": "owner", "data": {"itemId": 1, "itemBody": [], "itemType": 1}}


class JoinRequestsLogIdsNotNames(unittest.TestCase):
    CASES = (
        (
            "join_team_request",
            "socketio_events.join_team_request_handlers",
            register_join_team_request_events,
            {"joiningTeamId": "t9", "joiningTeamName": "Acme Secret Takeover"},
            "t9",
            "Acme Secret Takeover",
        ),
        (
            "join_project_request",
            "socketio_events.join_project_request_handlers",
            register_join_project_request_events,
            {"joiningProjectId": 5, "joiningProjectName": "Project Nightingale"},
            "5",
            "Project Nightingale",
        ),
        (
            "join_gm_request",
            "socketio_events.join_gm_request_handlers",
            register_join_gm_request_events,
            {"joiningGMId": "c9", "joiningGMName": "Layoff Planning Group"},
            "c9",
            "Layoff Planning Group",
        ),
    )

    def _logged(self, event, module, register, payload):
        app, sio = _app(register)
        with (
            patch(f"{module}.send"),
            patch(f"{module}.resolve_verified_user", return_value=REAL),
            patch(f"{module}.http_request_with_token", return_value=_inbox_ok()),
            self.assertLogs("my_logger", level="DEBUG") as logs,
        ):
            client = _client(app, sio)
            client.emit(event, payload)
            client.disconnect()
        return "\n".join(logs.output)

    def test_the_line_names_the_id_and_not_the_typed_name(self):
        for event, module, register, payload, ident, name in self.CASES:
            with self.subTest(event=event):
                text = self._logged(event, module, register, payload)

                self.assertIn(f"{event}: user=real", text)
                self.assertRegex(text, rf"={ident}\b")
                self.assertNotIn(name, text)

    def test_a_name_the_client_sends_without_an_id_is_still_not_logged(self):
        for event, module, register, payload, _ident, name in self.CASES:
            with self.subTest(event=event):
                only_name = {k: v for k, v in payload.items() if k.endswith("Name")}
                app, sio = _app(register)
                with (
                    patch(f"{module}.send"),
                    patch(f"{module}.resolve_verified_user", return_value=REAL),
                    patch(f"{module}.http_request_with_token", return_value=_inbox_ok()),
                    self.assertLogs("my_logger", level="DEBUG") as logs,
                ):
                    client = _client(app, sio)
                    # The handler indexes the id afterwards and fails the event;
                    # what matters here is the line written before it does.
                    try:
                        client.emit(event, only_name)
                    except KeyError:
                        pass
                    client.disconnect()
                self.assertNotIn(name, "\n".join(logs.output))


class MembersAddedNoticeLogsTheTargetIdNotItsName(unittest.TestCase):
    def test_line_has_kind_target_id_and_count_but_not_the_name(self):
        app, sio = _app(register_members_added_notice_events)
        with self.assertLogs("my_logger", level="DEBUG") as logs:
            client = _client(app, sio)
            client.emit(
                "members_added_notice",
                {
                    "target_kind": "project",
                    "target_id": 77,
                    "target_name": "Project Nightingale",
                    "receiver_ids": [],
                },
            )
            client.disconnect()

        text = "\n".join(logs.output)
        self.assertIn("members_added_notice: user=real kind=project target=77 receivers=0", text)
        self.assertNotIn("Project Nightingale", text)


class NoClientAddressIsRead(unittest.TestCase):
    """A log line cannot carry an address the code never reads."""

    SHAPES = re.compile(r"remote_addr|access_route|x-forwarded-for|REMOTE_ADDR", re.IGNORECASE)

    def _sources(self):
        for folder, dirs, files in os.walk(ROOT):
            # Our own code only: not the tests, and not a virtualenv (CI's `.venv` sits in
            # the repo root) or any other dot-directory.
            dirs[:] = [
                d
                for d in dirs
                if d not in {"tests", "__pycache__", "venv", "env", "node_modules"}
                and not d.startswith(".")
            ]
            for name in files:
                if name.endswith(".py"):
                    yield os.path.join(folder, name)

    # The one reader (MIP-2233): the per-address connection cap needs the address in memory
    # for the life of a socket. `test_flood_limits_never_logs_the_address` pins that it goes
    # nowhere else.
    ADDRESS_READERS = {os.path.join("utils", "flood_limits.py")}

    def test_flood_limits_never_logs_the_address(self):
        path = os.path.join(ROOT, "utils", "flood_limits.py")
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "logger"
            ):
                names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
                self.assertFalse(names & {"ip", "request", "parts", "forwarded"}, ast.dump(node))

    def test_no_source_file_reads_a_client_address(self):
        found = []
        for path in self._sources():
            with open(path, encoding="utf-8") as handle:
                if self.SHAPES.search(handle.read()):
                    found.append(os.path.relpath(path, ROOT))
        self.assertEqual(set(found) - self.ADDRESS_READERS, set())

    def test_print_is_only_the_two_boot_refusals_in_app_py(self):
        prints = []
        for path in self._sources():
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "print"
                ):
                    to_stderr = any(kw.arg == "file" for kw in node.keywords)
                    fixed_text = all(isinstance(arg, ast.Constant) for arg in node.args)
                    prints.append((os.path.relpath(path, ROOT), to_stderr, fixed_text))
        self.assertEqual(sorted(prints), [("app.py", True, True), ("app.py", True, True)])


if __name__ == "__main__":
    unittest.main()

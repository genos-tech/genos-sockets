"""Rooms are joined from a membership answer that is still current (MIP-2913)."""

from unittest.mock import patch

import pytest

from internal_routes import apply_membership_removal
from socketio_events.connect_handlers import register_connect_events
from socketio_events.project_room_sync_handlers import register_project_room_sync_events
from socketio_events_v3._helpers import BackendError
from tests._v3_harness import create_v3_app, make_legacy_app, v3_connect
from tests.test_connect_late_rooms import hold_tasks, rooms_of, run

V3_CONNECT = "socketio_events_v3.connect_handlers.django_call"
V3_SUBSCRIBE = "socketio_events_v3.subscribe_handlers.django_call"
LEGACY_CONNECT = "socketio_events.connect_handlers.http_request_with_token"
SYNC = "socketio_events.project_room_sync_handlers.http_request_with_token"


class Memberships:
    """A stand-in API whose memberships can change between and during its answers."""

    def __init__(self, sio):
        self.sio = sio
        self.teams = {"t1"}
        self.channels = {"c1", "c2"}
        self.projects = {7, 8}
        self.calls = []
        # URL part -> the removals to apply, one per answer, after the answer is read.
        self.during = {}

    def remove(self, *, team=False, channel=None, project=None):
        if team:
            self.teams.clear()
        self.channels.discard(channel)
        self.projects.discard(project)
        apply_membership_removal(
            self.sio,
            {
                "userId": "u1",
                "scope": "team" if team else "project" if project else "channel",
                "teamId": "t1",
                "projectIds": [project] if project else [],
                "channels": [{"kind": 2, "id": channel}] if channel else [],
            },
        )

    def __call__(self, **kwargs):
        url = kwargs["url"]
        self.calls.append(url)
        if "user/me" in url:
            return {"id": "u1"}
        if "getMyTeams" in url:
            key, answer = "getMyTeams", [{"teamId": t} for t in self.teams]
        elif "project/projects" in url:
            key = "project/projects"
            answer = [{"projectId": p, "isJoined": True} for p in sorted(self.projects)]
        elif url == "api/v3/channels/ids/":
            key = url
            answer = {"channels": [{"kind": 2, "id": c} for c in sorted(self.channels)]}
        else:
            # One channel's detail, or the answer to creating or joining it.
            key, answer = url, {"channel": {"kind": 2, "id": "c2"}, "member": {"userId": "u1"}}
            if url == "api/v3/channels/c2/" and "c2" not in self.channels:
                raise BackendError("404: not found", api_refusal=True)
        if self.during.get(key):
            self.remove(**self.during[key].pop(0))
        return answer

    def count(self, url_part):
        return sum(url_part in url for url in self.calls)


def legacy_connect(sio, app):
    return sio.test_client(
        app, query_string="userId=u1&teamId=t1", headers={"Authorization": "tok"}
    )


@pytest.mark.parametrize(
    "url, removal, room",
    [
        ("api/v3/channels/ids/", {"channel": "c2"}, "channel:2:c2"),
        ("getMyTeams", {"team": True}, "team:t1"),
    ],
)
def test_v3_connect(url, removal, room):
    app, sio = create_v3_app()
    api = Memberships(sio)
    api.during[url] = [removal]
    with patch(V3_CONNECT, side_effect=api):
        v3_connect(sio, app)

    assert room not in rooms_of(sio, "/v3")
    assert {"user:u1", "channel:2:c1"} <= rooms_of(sio, "/v3")
    assert api.count(url) == 2


@pytest.mark.parametrize(
    "url, removal, room",
    [
        ("project/projects", {"project": 8}, "prj-8"),
        ("getMyTeams", {"team": True}, "t1"),
    ],
)
def test_legacy_connect(url, removal, room):
    app, sio = make_legacy_app(register_connect_events)
    api = Memberships(sio)
    api.during[url] = [removal]
    with patch(LEGACY_CONNECT, side_effect=api):
        legacy_connect(sio, app)

    assert room not in rooms_of(sio, "/")
    assert {"u1", "prj-7"} <= rooms_of(sio, "/")
    assert api.count(url) == 2


def test_sync_project_rooms():
    app, sio = make_legacy_app(register_connect_events, register_project_room_sync_events)
    api = Memberships(sio)
    api.projects = {7}
    with patch(LEGACY_CONNECT, side_effect=api):
        client = legacy_connect(sio, app)
    api.projects = {7, 8}
    api.during["project/projects"] = [{"project": 8}]
    with patch(SYNC, side_effect=api):
        ack = client.emit("sync_project_rooms", callback=True)

    assert ack == {"ok": True, "joined": [], "left": []}
    assert "prj-8" not in rooms_of(sio, "/")


def test_sync_changes_nothing_when_the_list_keeps_changing():
    app, sio = make_legacy_app(register_connect_events, register_project_room_sync_events)
    api = Memberships(sio)
    with patch(LEGACY_CONNECT, side_effect=api):
        client = legacy_connect(sio, app)
    api.during["project/projects"] = [{"project": 8}, {"project": 7}]
    with patch(SYNC, side_effect=api):
        ack = client.emit("sync_project_rooms", callback=True)

    assert ack == {"ok": False, "error": "unavailable"}


def test_a_list_that_keeps_changing_is_asked_again_later():
    app, sio = create_v3_app()
    tasks = hold_tasks(sio)
    api = Memberships(sio)
    api.channels = {"c1", "c2", "c3"}
    api.during["api/v3/channels/ids/"] = [{"channel": "c3"}, {"channel": "c2"}]
    with patch(V3_CONNECT, side_effect=api):
        v3_connect(sio, app, query="userId=u1&teamId=t1&since=2026-12-06T00:00:00Z")
        assert not any(r.startswith("channel:") for r in rooms_of(sio, "/v3"))
        api.during.clear()
        with patch("utils.room_retry.RETRY_DELAYS", (0,)):
            run(tasks)

    assert {r for r in rooms_of(sio, "/v3") if r.startswith("channel:")} == {"channel:2:c1"}


def subscribe(removals):
    app, sio = create_v3_app()
    api = Memberships(sio)
    api.channels = {"c1"}
    with patch(V3_CONNECT, side_effect=api):
        client = v3_connect(sio, app)
    api.channels = {"c1", "c2"}
    api.during["api/v3/channels/c2/"] = removals
    with patch(V3_SUBSCRIBE, side_effect=api):
        ack = client.emit("channel.subscribe", {"channel_id": "c2"}, namespace="/v3", callback=True)
    return sio, api, ack


def test_subscribe_checks_again():
    sio, api, ack = subscribe([{"channel": "c2"}])
    assert api.count("api/v3/channels/c2/") == 2
    assert ack["code"] == "FORBIDDEN"
    assert "channel:2:c2" not in rooms_of(sio, "/v3")


def test_subscribe_asks_the_client_to_retry_when_the_answer_keeps_changing():
    # Two changes elsewhere, one per answer: each answer is out of date on arrival.
    sio, _api, ack = subscribe([{"channel": "c8"}, {"channel": "c9"}])
    assert ack["ok"] is False
    assert ack["code"] == "BACKEND_ERROR"
    assert "channel:2:c2" not in rooms_of(sio, "/v3")


@pytest.mark.parametrize("namespace", ["/", "/v3"])
def test_no_second_request_without_a_removal(namespace):
    if namespace == "/v3":
        app, sio = create_v3_app()
        api = Memberships(sio)
        with patch(V3_CONNECT, side_effect=api):
            v3_connect(sio, app)
        urls = ["getMyTeams", "api/v3/channels/ids/"]
    else:
        app, sio = make_legacy_app(register_connect_events)
        api = Memberships(sio)
        with patch(LEGACY_CONNECT, side_effect=api):
            legacy_connect(sio, app)
        urls = ["getMyTeams", "project/projects"]

    assert [api.count(url) for url in urls] == [1, 1]


@pytest.mark.parametrize(
    "event, payload, write",
    [
        ("channel.create", {"kind": 2, "name": "n"}, "api/v3/channels/"),
        ("channel.join", {"channel_id": "c2"}, "api/v3/channels/c2/join/"),
    ],
)
@pytest.mark.parametrize("removed", [True, False])
def test_create_and_join(event, payload, write, removed):
    app, sio = create_v3_app()
    api = Memberships(sio)
    api.channels = {"c1", "c2"}
    with patch(V3_CONNECT, side_effect=api):
        client = v3_connect(sio, app)
    sio.server.leave_room(
        sio.server.manager.sid_from_eio_sid(client.eio_sid, "/v3"), "channel:2:c2", namespace="/v3"
    )
    api.calls.clear()

    def call(**kwargs):
        if kwargs["url"] == write and kwargs.get("data") is not None:
            api.calls.append("write")
            # Create reads the member list afterwards, so its removal comes during that read.
            if removed and event == "channel.join":
                api.remove(channel="c2")
            return {"channel": {"kind": 2, "id": "c2"}, "member": {"userId": "u1"}}
        return api(**kwargs)

    if removed and event == "channel.create":
        api.during["api/v3/channels/c2/"] = [{"channel": "c2"}]
    with patch("socketio_events_v3.channel_handlers.django_call", side_effect=call):
        client.emit(event, payload, namespace="/v3", callback=True)

    assert api.count("write") == 1
    assert ("channel:2:c2" in rooms_of(sio, "/v3")) is not removed
    # The creator's member list is read either way; joining asks nothing more unless needed.
    expected = {"channel.create": 1, "channel.join": 0}[event] + removed
    assert api.count("api/v3/channels/c2/") == expected

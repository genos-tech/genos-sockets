"""A connect whose room lists fail joins the rooms later, on the same socket (MIP-2909)."""

from unittest.mock import patch

import pytest

from socketio_events.connect_handlers import register_connect_events
from socketio_events_v3._helpers import BackendError
from tests._v3_harness import connect_dispatch, create_v3_app, make_legacy_app, v3_connect
from utils import room_retry

V3_CALL = "socketio_events_v3.connect_handlers.django_call"
LEGACY_CALL = "socketio_events.connect_handlers.http_request_with_token"
NOW = "2026-12-06T00:00:00Z"


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch):
    monkeypatch.setattr(room_retry, "RETRY_DELAYS", (0, 0, 0))


def hold_tasks(sio):
    """Keep background tasks until the test runs them."""
    tasks = []
    sio.start_background_task = lambda fn, *args: tasks.append((fn, args))
    sio.sleep = lambda _seconds: None
    return tasks


def run(tasks):
    for fn, args in tasks:
        fn(*args)


def rooms_of(sio, namespace):
    manager = sio.server.manager
    return {
        room
        for room, members in manager.rooms.get(namespace, {}).items()
        if room is not None
        for sid in members
        if room != sid
    }


def flaky(real, url_part, failures):
    """`real`, except that the first `failures` calls for `url_part` time out."""
    left = [failures]
    calls = []

    def call(**kwargs):
        calls.append(kwargs["url"])
        if url_part in kwargs["url"] and left[0]:
            left[0] -= 1
            raise BackendError("Network error contacting Django: Read timed out.")
        return real(**kwargs)

    call.calls = calls
    return call


def v3_api(new_message=True):
    base = connect_dispatch(
        channels=[{"kind": 2, "id": "c1"}, {"kind": 2, "id": "c2"}],
        messages_by_channel={
            "c1": {
                "server_time": NOW,
                "force_full_reload": True,
                "data": {"messages": [{"id": "m1"}] if new_message else []},
            }
        },
    )

    def real(**kwargs):
        if kwargs["url"] == "api/v3/channels/changed/":
            return {"all": False, "channel_ids": ["c1"], "known_ids": ["c1", "c2"],
                    "server_time": NOW}  # fmt: skip
        return base(**kwargs)

    return real


def test_v3_channel_rooms_are_joined_once_the_list_answers():
    app, sio = create_v3_app()
    tasks = hold_tasks(sio)
    api = flaky(v3_api(), "api/v3/channels/ids/", 2)
    with patch(V3_CALL, side_effect=api):
        client = v3_connect(sio, app)
        assert client.is_connected("/v3")
        assert "channel:2:c1" not in rooms_of(sio, "/v3")
        run(tasks)

    assert {"channel:2:c1", "channel:2:c2", "team:t1", "user:u1"} <= rooms_of(sio, "/v3")
    batches = [e["args"][0] for e in client.get_received("/v3") if e["name"] == "resync.batch"]
    # Only the changed chat, and without moving the client's checkpoint or clearing its store.
    assert [b["channel_id"] for b in batches] == ["c1"]
    assert batches[0]["envelope"]["server_time"] is None
    assert batches[0]["envelope"]["force_full_reload"] is False
    assert not any("c2/" in url for url in api.calls)


def test_v3_gives_up_after_a_bounded_number_of_requests():
    app, sio = create_v3_app()
    tasks = hold_tasks(sio)
    api = flaky(v3_api(), "api/v3/channels/ids/", 100)
    with patch(V3_CALL, side_effect=api):
        v3_connect(sio, app)
        run(tasks)

    assert api.calls.count("api/v3/channels/ids/") == 1 + len(room_retry.RETRY_DELAYS)


def test_v3_stops_asking_once_the_socket_is_gone():
    app, sio = create_v3_app()
    tasks = hold_tasks(sio)
    api = flaky(v3_api(), "api/v3/channels/ids/", 1)
    with patch(V3_CALL, side_effect=api):
        client = v3_connect(sio, app)
        client.disconnect(namespace="/v3")
        run(tasks)

    assert api.calls.count("api/v3/channels/ids/") == 1


def test_v3_team_room_is_joined_later():
    app, sio = create_v3_app()
    tasks = hold_tasks(sio)
    with patch(V3_CALL, side_effect=flaky(v3_api(), "getMyTeams", 1)):
        v3_connect(sio, app)
        assert "team:t1" not in rooms_of(sio, "/v3")
        run(tasks)

    assert "team:t1" in rooms_of(sio, "/v3")


def test_v3_the_try_uses_a_renewed_token():
    app, sio = create_v3_app()
    tasks = hold_tasks(sio)
    tokens = []
    api = flaky(v3_api(), "api/v3/channels/ids/", 1)

    def spy(**kwargs):
        tokens.append(kwargs["access_token"])
        return api(**kwargs)

    with patch(V3_CALL, side_effect=spy):
        client = v3_connect(sio, app)
        sio.server.environ[client.eio_sid]["HTTP_AUTHORIZATION"] = "Bearer renewed"
        tokens.clear()
        run(tasks)

    assert set(tokens) == {"Bearer renewed"}


def test_v3_a_removal_during_a_try_is_not_undone():
    app, sio = create_v3_app()
    tasks = hold_tasks(sio)
    api = flaky(v3_api(), "api/v3/channels/ids/", 1)
    removed = []

    def call(**kwargs):
        answer = api(**kwargs)
        # The removal lands while the first late answer is on its way, which still names c2.
        if kwargs["url"] == "api/v3/channels/ids/" and not removed:
            removed.append(1)
            room_retry.note_removal()
        return answer

    with patch(V3_CALL, side_effect=call):
        v3_connect(sio, app)
        run(tasks)

    assert api.calls.count("api/v3/channels/ids/") == 3


@pytest.mark.parametrize(
    "answer", [BackendError("503: busy"), BackendError("404: not found"), {"all": True}]
)
def test_v3_without_the_changed_list_the_client_is_told_to_sync(answer):
    app, sio = create_v3_app()
    tasks = hold_tasks(sio)
    base = v3_api()

    def real(**kwargs):
        if kwargs["url"] == "api/v3/channels/changed/":
            if isinstance(answer, Exception):
                raise answer
            return answer
        return base(**kwargs)

    api = flaky(real, "api/v3/channels/ids/", 1)
    with patch(V3_CALL, side_effect=api):
        client = v3_connect(sio, app)
        run(tasks)

    stale = [e["args"][0] for e in client.get_received("/v3") if e["name"] == "resync.error"]
    assert [s["channel_id"] for s in stale] == ["c1", "c2"]
    assert api.calls.count("api/v3/channels/ids/") == 2


@pytest.mark.parametrize("failing", ["project/projects/", "team/getMyTeams/"])
def test_legacy_rooms_are_joined_later(failing):
    app, sio = make_legacy_app(register_connect_events)
    tasks = hold_tasks(sio)
    failures = [1]
    retried_with = []

    def api(**kwargs):
        if kwargs["url"] == "user/me/":
            return {"id": "u1"}
        if kwargs["url"] == failing:
            if failures[0]:
                failures[0] -= 1
                return {"error": "500 Server Error"}
            retried_with.append(kwargs["retry_reads"])
        if kwargs["url"] == "team/getMyTeams/":
            return [{"teamId": "t1"}]
        return [{"projectId": 7, "isJoined": True}, {"projectId": 8, "isJoined": False}]

    with patch(LEGACY_CALL, side_effect=api):
        client = sio.test_client(
            app, query_string="userId=u1&teamId=t1", headers={"Authorization": "tok"}
        )
        assert client.is_connected()
        run(tasks)

    assert {"u1", "t1", "prj-7"} <= rooms_of(sio, "/")
    assert "prj-8" not in rooms_of(sio, "/")
    assert retried_with == [False]


def test_v3_says_what_it_sends_once_the_chats_are_joined():
    """A client stops asking for task comments on this word (MIP-3740), so not before."""
    app, sio = create_v3_app()
    tasks = hold_tasks(sio)
    with patch(V3_CALL, side_effect=flaky(v3_api(), "api/v3/channels/ids/", 1)):
        client = v3_connect(sio, app)
        before = [e["name"] for e in client.get_received("/v3")]
        run(tasks)
        after = [e["name"] for e in client.get_received("/v3")]

    assert "server.features" not in before
    assert after.count("server.features") == 1

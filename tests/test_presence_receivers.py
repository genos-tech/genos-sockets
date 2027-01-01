"""MIP-4285: an online card goes only to the people genos-api names for each team room.

Two teams: `t-host` has u-owner and u-staff, `t-guest` has u-guest and u-peer. u-owner and
u-guest share one thing. A team's room also holds the other team's guest.
"""

import unittest
from unittest.mock import patch

from flask import request
from flask_socketio import join_room

from socketio_events.heartbeat_handlers import register_heartbeat_events
from tests._v3_harness import connect_dispatch, create_v3_app, v3_connect

HOST = "t-host"
GUEST = "t-guest"
# Who sits in which room: the guest is in the host's room too.
ROOMS = {"u-owner": HOST, "u-staff": HOST, "u-peer": GUEST}
AUDIENCE = {
    # As genos-api answers for the guest.
    "teamIds": [HOST, GUEST],
    "receivers": {HOST: ["u-guest", "u-owner"], GUEST: ["u-guest", "u-peer"]},
    "profile": {"userId": "u-guest", "userName": "Guest Person", "avatarImgPath": ""},
}


class TwoTeams(unittest.TestCase):
    def setUp(self):
        self.app, self.sio = create_v3_app()

        # `/` as its connect joins: the person's own room, then the team's.
        def join(auth=None):
            join_room(request.args.get("userId"))
            join_room(request.args.get("teamId"))

        self.sio.on("connect")(join)
        register_heartbeat_events(self.sio)

        self.audience = dict(AUDIENCE)
        self.my_teams = []
        patch(
            "socketio_events.heartbeat_handlers.cached_get",
            side_effect=lambda **kw: (
                self.audience if kw["url"] == "user/presence/teams/" else self.my_teams
            ),
        ).start()
        patch(
            "socketio_events_v3.presence_handlers.django_call",
            side_effect=lambda **kw: {"id": "u-guest", "is_offline_forced": False},
        ).start()
        self.addCleanup(patch.stopall)

        people = [*ROOMS.items(), ("u-guest", HOST)]
        self.web = {(user, team): self._web(user, team) for user, team in people}
        self.phones = {(user, team): self._phone(user, team) for user, team in people}

    def _web(self, user_id, team_id):
        return self.sio.test_client(
            self.app,
            query_string=f"userId={user_id}&teamId={team_id}",
            headers={"Authorization": "Bearer tok"},
        )

    def _phone(self, user_id, team_id):
        with patch(
            "socketio_events_v3.connect_handlers.django_call",
            side_effect=connect_dispatch(user_id=user_id, team_ids=(team_id,)),
        ):
            client = v3_connect(self.sio, self.app, query=f"userId={user_id}&teamId={team_id}")
        client.get_received("/v3")
        return client

    def heard(self):
        """Who was sent anything: (web, phones)."""
        web = {user for (user, _), client in self.web.items() if client.get_received()}
        phones = {user for (user, _), client in self.phones.items() if client.get_received("/v3")}
        return web, phones

    def beat(self):
        self.web["u-guest", HOST].emit(
            "heartbeat", {"is_online": True, "user": {"userId": "u-guest"}}
        )

    def ping(self):
        self.phones["u-guest", HOST].emit("presence.ping", {}, namespace="/v3")

    def told_both_ways(self, everyone):
        for send in (self.beat, self.ping):
            send()
            self.assertEqual(self.heard(), (everyone, everyone), send.__name__)

    def test_someone_on_nothing_shared_is_sent_nothing(self):
        # u-staff is in the host team's room and on nothing with the guest.
        self.told_both_ways({"u-owner", "u-peer", "u-guest"})

    def test_a_room_the_answer_does_not_list_hears_nothing(self):
        self.audience["receivers"] = {GUEST: ["u-peer"]}
        self.told_both_ways({"u-peer"})

    def test_a_receiver_outside_the_room_is_not_reached(self):
        self.audience["teamIds"] = [GUEST]
        self.audience["receivers"] = {GUEST: ["u-owner", "u-peer"]}
        self.told_both_ways({"u-peer"})

    def test_receivers_that_cannot_be_read_reach_nobody(self):
        self.audience["receivers"] = None
        self.told_both_ways(set())

    def test_an_api_that_names_no_receivers_is_told_to_the_whole_rooms(self):
        del self.audience["receivers"]
        self.told_both_ways({"u-owner", "u-staff", "u-peer", "u-guest"})

    def test_without_an_audience_only_the_members_of_ones_own_teams_hear(self):
        self.audience = {"error": "presence/teams timed out"}
        self.my_teams = [
            {
                "teamId": GUEST,
                "isGuest": False,
                "teamOwnerId": "u-peer",
                "teamMembers": [],
            },
            {"teamId": HOST, "isGuest": True, "teamMembers": [{"userId": "u-owner"}]},
        ]
        self.told_both_ways({"u-peer"})

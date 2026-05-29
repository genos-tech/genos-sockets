"""
Unified Flask SocketIO event handlers (v3).

Sits parallel to the legacy `backend/socketio_events/` package — the
legacy handlers stay live during the rewrite so the existing frontend
keeps working unchanged. New events are registered on a separate
`/v3` namespace so there is zero collision risk; old clients connect
to the default `/` namespace and never see v3 events, new clients
connect to `/v3` and never see legacy events.

Event taxonomy (see plan §3):

  Client → Server (each takes an ack callback):
    channel.subscribe    -> {channel_id} -> ack {ok, error?, code?}
    channel.unsubscribe  -> {channel_id} -> ack {ok}
    message.send         -> {channel_id, body, body_text?, parent_id?, metadata?, correlation_id}
                         -> ack {ok, data: <MessageSerializer>}
    pin.add              -> {channel_id} -> ack {ok, data: <PinSerializer>}
    pin.remove           -> {channel_id} -> ack {ok}
    flag.add             -> {message_id} -> ack {ok, data: <FlagSerializer>}
    flag.remove          -> {message_id} -> ack {ok}
    channel.update       -> {channel_id, channel_kind, title?, profile_image_url?, is_private?}
                         -> ack {ok, data: <ChannelSerializer>}
    resync               -> {channel_ids, since, correlation_id}
                         -> ack {ok, data: <DeltaEnvelope>}
    typing               -> {channel_id}
    presence.ping        -> {}

  Server → Client (broadcast to channel:{kind}:{id} or user:{user_id} rooms):
    message.created      -> MessageSerializer
    message.updated      -> MessageSerializer
    message.deleted      -> {id, channel_id, deleted_at}
    reaction.added       -> {message_id, reaction: <MessageReactionSerializer>}
    reaction.removed     -> {message_id, user_id, emoji}
    read.advanced        -> ReadCursorSerializer
    thread.created       -> {root_message_id, channel_id}
    channel.member_added -> {channel_id, member: <ChannelMemberSerializer>}
    channel.member_removed -> {channel_id, user_id}
    channel.updated      -> <ChannelSerializer>                      (channel:{kind}:{id})
    pin.added            -> {pin: <PinSerializer>}                  (user:{user_id} only)
    pin.removed          -> {channelId}                              (user:{user_id} only)
    flag.added           -> {flag: <FlagSerializer>}                 (user:{user_id} only)
    flag.removed         -> {messageId}                              (user:{user_id} only)
    presence.changed     -> {user_id, status, ts}
    resync.batch         -> DeltaEnvelope
    error                -> {code, message, correlation_id?}

This session ships the foundation (connect + subscribe + message.send).
The rest of the event catalog ships in follow-up commits on top of this
scaffold.
"""

from socketio_events_v3.channel_handlers import register_channel_events
from socketio_events_v3.connect_handlers import register_connect_events
from socketio_events_v3.message_handlers import register_message_events
from socketio_events_v3.pin_flag_handlers import register_pin_flag_events
from socketio_events_v3.reaction_handlers import register_reaction_events
from socketio_events_v3.read_handlers import register_read_events
from socketio_events_v3.resync_handlers import register_resync_events
from socketio_events_v3.subscribe_handlers import register_subscribe_events

V3_NAMESPACE = "/v3"


def register_v3_events(socketio):
    """Umbrella registrar — call once at app boot.

    Each module registers its handlers on the V3_NAMESPACE so they
    co-exist with the legacy `/` namespace handlers.
    """
    register_connect_events(socketio, V3_NAMESPACE)
    register_subscribe_events(socketio, V3_NAMESPACE)
    register_channel_events(socketio, V3_NAMESPACE)
    register_message_events(socketio, V3_NAMESPACE)
    register_reaction_events(socketio, V3_NAMESPACE)
    register_read_events(socketio, V3_NAMESPACE)
    register_resync_events(socketio, V3_NAMESPACE)
    register_pin_flag_events(socketio, V3_NAMESPACE)

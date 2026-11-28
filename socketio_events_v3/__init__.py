"""
Unified Flask SocketIO event handlers (v3).

Sits parallel to the legacy `socketio_events/` package — the
legacy handlers stay live during the rewrite so the existing frontend
keeps working unchanged. New events are registered on a separate
`/v3` namespace so there is zero collision risk; old clients connect
to the default `/` namespace and never see v3 events, new clients
connect to `/v3` and never see legacy events.

Event taxonomy:

  Client → Server (each takes an ack callback unless noted):
    channel.subscribe       -> {channel_id} -> ack {ok, error?, code?}
    channel.unsubscribe     -> {channel_id, kind} -> ack {ok}
    channel.create          -> {kind, team_id, ...} -> ack {ok, data: <ChannelSerializer>}
    channel.update          -> {channel_id, channel_kind, title?, profile_image_url?, is_private?}
                            -> ack {ok, data: <ChannelSerializer>}
    channel.member.add      -> {channel_id, user_ids} -> ack {ok, data: {members: [...]}}
    channel.member.remove   -> {channel_id, channel_kind, user_id} -> ack {ok}
    message.send            -> {channel_id, body, body_text?, parent_id?, metadata?, correlation_id}
                            -> ack {ok, data: <MessageSerializer>}
    message.edit            -> {message_id, body, body_text?} -> ack {ok, data: <Message>}
    message.delete          -> {message_id, channel_id, channel_kind, parent_id?} -> ack {ok}
    reaction.add            -> {message_id, channel_id, channel_kind, emoji}
                            -> ack {ok, data: <ReactionSerializer>}
    reaction.remove         -> {message_id, channel_id, channel_kind, emoji} -> ack {ok}
    read.advance            -> {channel_id, last_read_message_id, thread_root_id?}
                            -> ack {ok, data: <ReadCursorSerializer>}
    pin.add                 -> {channel_id} -> ack {ok, data: <PinSerializer>}
    pin.remove              -> {channel_id} -> ack {ok}
    message_pin.add         -> {message_id} -> ack {ok, data: {messageId, channelId, channelKind}}
    message_pin.remove      -> {message_id} -> ack {ok, data: {messageId, channelId, channelKind}}
    flag.add                -> {message_id} -> ack {ok, data: <FlagSerializer>}
    flag.remove             -> {message_id} -> ack {ok}
    resync                  -> {channel_ids, since, correlation_id}
                            -> ack {ok, data: <DeltaEnvelope>}
    typing                  -> {channel_id, channel_kind}   (no ack — hint only)
    presence.ping           -> {}                            (no ack — heartbeat)

  Connect-time query params (auto-resync on reconnect):
    ?since=<ISO>            -> server replays missed events per channel as
                               `resync.batch` envelopes to the connecting socket.

  Server → Client (broadcast to channel:{kind}:{id} or user:{user_id} or team:{team_id}):
    message.created         -> MessageSerializer
    message.updated         -> MessageSerializer
    message.deleted         -> {id, channelId, channelKind}
    reaction.added          -> {messageId, channelId, channelKind, reaction}
    reaction.removed        -> {messageId, channelId, channelKind, userId, emoji}
    read.advanced           -> ReadCursorSerializer                  (user:{user_id} only)
    channel.created         -> <ChannelSerializer>                   (user:{user_id} only)
    channel.appeared        -> {teamId, channelId, kind}             (user:{user_id} only; from genos-api, MIP-1719)
    channel.updated         -> <ChannelSerializer>                   (channel:{kind}:{id})
    channel.member_added    -> {channelId, channelKind, member}      (channel:{kind}:{id})
    channel.member_removed  -> {channelId, channelKind, userId}      (channel:{kind}:{id} + user:{user_id})
    message_pin.added       -> {messageId, channelId, channelKind}   (channel:{kind}:{id})
    message_pin.removed     -> {messageId, channelId, channelKind}   (channel:{kind}:{id})
    pin.added               -> {pin: <PinSerializer>}                (user:{user_id} only)
    pin.removed             -> {channelId}                           (user:{user_id} only)
    flag.added              -> {flag: <FlagSerializer>}              (user:{user_id} only)
    flag.removed            -> {messageId}                           (user:{user_id} only)
    typing                  -> {channelId, channelKind, userId}      (channel:{kind}:{id}, !include_self)
    presence.changed        -> {userId, status, ts}                  (team:{team_id}, !include_self)
    resync.batch            -> {channel_id, envelope}                (sid-only, on reconnect)
    resync.error            -> {channel_id, error}                   (sid-only, per-channel failure)

All client→server emits carry an optional `correlation_id` that is echoed
on every server-side broadcast derived from that emit — one message's
lifecycle (send → DB write → fanout → ack → client receive) is grep-able
end-to-end via this id.
"""

from socketio_events_v3.channel_handlers import register_channel_events
from socketio_events_v3.connect_handlers import register_connect_events
from socketio_events_v3.message_handlers import register_message_events
from socketio_events_v3.message_pin_handlers import register_message_pin_events
from socketio_events_v3.pin_flag_handlers import register_pin_flag_events
from socketio_events_v3.presence_handlers import register_presence_events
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
    register_message_pin_events(socketio, V3_NAMESPACE)
    register_presence_events(socketio, V3_NAMESPACE)

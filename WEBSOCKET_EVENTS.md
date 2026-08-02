# WebSocket event reference (`/v3` namespace)

Every event genos-sockets emits, and — the part that actually matters —
**which room it goes to**. The room is the audience: it is what decides
who sees an event, so a reference that lists event names without rooms
documents half the contract.

This file lives next to the handlers rather than in `genos-docs` because
it is the thing most likely to go stale silently, and a reader editing
`socketio_events_v3/` should trip over it. The customer-facing version is
`/developers` on the landing page
(`genos-frontend/src/lp/DevelopersPage.tsx`); the REST half is served by
the API itself at `/api/public/v1/openapi.json`.

> Replaces a `swagger.yaml` that was, in full, the unmodified Swagger
> Petstore sample — an OpenAPI document for a pet store, describing
> `/pet/{petId}/uploadImage`, committed as if it were our API. It had
> been there long enough to look intentional. Deleted rather than
> corrected: Socket.IO is not expressible in OpenAPI, which is presumably
> why it was never filled in.

## Connecting

Present the access token on connect. The server resolves the user **from
the token** and disconnects on mismatch — a client-supplied `userId` is
never trusted (the legacy `/` namespace once accepted any non-empty
`Authorization` header; that is closed).

Room membership is derived server-side from the user's actual channels
and teams, never from connect arguments.

## Rooms

| Room                  | Who is in it                        | Joined from                       |
| --------------------- | ----------------------------------- | --------------------------------- |
| `channel:{kind}:{id}` | every active member of that channel | the caller's `ChannelMember` rows |
| `user:{id}`           | one person, all their devices       | the token-resolved user           |
| `team:{id}`           | everyone in the workspace           | `getMyTeams`                      |

## Channel room

Delivered to everyone in the conversation.

| Event                         | Fires when                                                                                             |
| ----------------------------- | ------------------------------------------------------------------------------------------------------ |
| `message.created`             | a message is posted                                                                                    |
| `message.updated`             | a message is edited                                                                                    |
| `message.deleted`             | a message is tombstoned (soft delete — the row stays)                                                  |
| `message.reply_count_changed` | a thread gains or loses a reply                                                                        |
| `reaction.added`              | a reaction is added                                                                                    |
| `reaction.removed`            | a reaction is removed                                                                                  |
| `channel.updated`             | title, avatar or settings change                                                                       |
| `channel.member_added`        | someone joins                                                                                          |
| `channel.member_removed`      | someone leaves or is removed (**also** sent to that user's room, so their client can drop the channel) |
| `typing`                      | transient typing indicator — never persisted, safe to drop                                             |

## User room

Delivered only to one person, on every device they have open.

| Event                         | Fires when                                                   |
| ----------------------------- | ------------------------------------------------------------ |
| `activity.created`            | something needs their attention — mention, assignment, reply |
| `channel.created`             | they were added to a new channel                             |
| `read.advanced`               | their read cursor moved (possibly from another device)       |
| `pin.added` / `pin.removed`   | a message was pinned or unpinned                             |
| `flag.added` / `flag.removed` | they flagged or cleared a message                            |

**`activity.created` is per-recipient.** One event per person notified,
each into their own room. This is why it is a realtime event and
deliberately _not_ an outbound webhook: a webhook subscriber would
receive N copies of one message and have to de-duplicate them. The same
reasoning is recorded in `genos-api/origin/services/webhook_enqueue.py`,
which hangs off the task signal rather than `Activity` for exactly this.

## Team room

| Event              | Fires when                              |
| ------------------ | --------------------------------------- |
| `presence.changed` | a teammate comes online or goes offline |

## Reconnecting

Use `resync` rather than replaying from a local cursor. It answers with
`resync.batch` pages, and `resync.error` if the requested checkpoint is
too old to serve — in which case do a full reload rather than assuming
the gap was empty.

## Acknowledgement-only

`auth_error` and the legacy `message` event are sent directly to the
calling socket, not into a room. `message` exists only for pre-v3
clients; new integrations use the `message.*` family above.

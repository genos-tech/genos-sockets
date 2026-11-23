"""The sender of an inbox card, copied from what genos-api answered (MIP-2182).

The client stores a pushed inbox payload verbatim, replacing the row it already holds. genos-api
sends `senderId` / `sender` on the inbox GET (MIP-2181), the `POST inbox/` echo and the
`PUT inbox/` answer; a handler that rebuilds the payload by hand and leaves them out would show
the card without its face until the next sync (and would strip it from a card that had one).
"""


def sender_fields(response, *, person_key: str = "sender") -> dict:
    """`{"senderId", "sender"}` from a genos-api inbox answer; both None when it names nobody
    (a row nobody sent, a system account) or comes from an API that predates the keys.

    The `PUT inbox/` answer is the row's own fields, where `sender` is the raw user id, so it
    names the person under `senderProfile`: pass `person_key="senderProfile"` for that answer."""
    response = response if isinstance(response, dict) else {}
    return {"senderId": response.get("senderId"), "sender": response.get(person_key)}

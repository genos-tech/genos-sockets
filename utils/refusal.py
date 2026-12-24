"""Why genos-api did not take a message or a comment, for the app that sent it.

genos-api's content filter answers `422 {"error", "code", "found"}`: the sentence, which kind it
is, and the word or link it found. The app needs all three to say what was wrong and leave the text
in the writer's box. `found` is for that writer alone: it goes into their ack and into no log.
"""

REFUSED_STATUS = 422


def refusal_of(status_code, body):
    """`body`'s `error`, `code` and `found` when it is such an answer, else None.

    `body` is the parsed JSON of the answer. A 422 without a `code` is not a refusal to pass on.
    """
    if status_code != REFUSED_STATUS or not isinstance(body, dict):
        return None
    if not all(isinstance(body.get(key), str) for key in ("error", "code")):
        return None
    keys = ("error", "code", "found")
    return {key: body[key] for key in keys if isinstance(body.get(key), str)}

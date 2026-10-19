def acknowledge(response):
    # Runs when the client acks a send(). Deliberately silent: the ack echoes
    # the payload back (inbox bodies with names and emails, comment text), and
    # this used to print it to stdout on every message (MIP-622).
    return None

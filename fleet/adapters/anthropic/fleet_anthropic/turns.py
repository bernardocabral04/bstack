"""An explicitly injected sender owns external effects. Neither launcher supplies one.

A potentially sent message may still be read, acknowledged or archived. A claimed
request has no proof of dispatch and needs a fresh admission before it can send.
"""
from .protocol import blocked


def require(emitter):
    methods = ("post", "routine", "connect", "click", "handoff")
    if emitter is None or any(not callable(getattr(emitter, name, None)) for name in methods):
        blocked("provider_turn_unconfirmed")
    return emitter

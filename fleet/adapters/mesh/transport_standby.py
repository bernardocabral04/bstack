"""One pre-authorized standby. Recover interrupted work without primary storage."""

import time

from transport_manager import check, private, publish
from work_channel import Channel


class Standby(Channel):
    def __init__(self, public, bearer):
        super().__init__(public, "work", bearer)
        check(bool(self.reserve))

    def control(self, action):
        check(action in ("watch", "assume", "history", "second", "loss"))
        return self._post(self.url if action == "loss" else self.reserve, action, {})

    def call(self, action, **data):
        if action == "status":
            return self.control("history")
        check(action in ("stream", "closed"))
        return self._post(self.reserve, action, data)


def settle(ch, root, deadline, log):
    """No original dispatch interface. A stale/partial checkpoint is a hard stop."""
    private(root)
    journal = root / "settlement"
    journal.mkdir(mode=0o700)
    while time.monotonic() < deadline:
        state = ch.control("watch")
        check(state["mode"] == "reserve")
        if state["pulses"] and state["age"] >= 4500:
            break
        time.sleep(0.35 if state["pulses"] else 1)
    else:
        raise TimeoutError("no expired checkpoint")
    checkpoint = ch.control("assume")
    check(
        checkpoint["retained"] == 4
        and checkpoint["age"] >= 4500
        and checkpoint["pulses"] >= 1
    )
    publish(journal / "lease", checkpoint)
    log("first takeover", checkpoint)
    check(ch.control("loss") == {"mode": "lost", "removed": 4})
    initial = ch.read()
    check(all(tuple(job) == ("requested", "active") for job in initial.values()))
    check(len({job["requested"]["token"] for job in initial.values()}) == 2)
    publish(journal / "interrupted", initial)
    log("primary erased, reconstructed two interrupted operations")
    for dst in initial:
        ch.send(dst, "stream")
    for dst in initial:
        ch.wait(dst, "cancelled", 45)
    before = ch.read()
    check(all(tuple(job) == ch.phases[:5] for job in before.values()))
    publish(journal / "cancelled", before)
    check(ch.control("second") == {"removed": 10, "count": 0})
    check(ch.read() == before)
    log("second takeover, exact ten events, first reserve empty")
    for dst in initial:
        ch.send(dst, "closed")
    for dst in initial:
        ch.wait(dst, "done", 45)
    final = ch.read()
    for dst, job in final.items():
        check(
            tuple(job) == ch.phases and all(job[k] == v for k, v in before[dst].items())
        )
        log(dst, "ACP ack ms", job["cancelled"]["at_ms"] - job["revoked"]["at_ms"])
    publish(journal / "final", final)
    return final

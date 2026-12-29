"""One bounded recovery. The adapter verifies the source and implements admission."""

from dataclasses import dataclass
from time import monotonic, sleep

from .journal import Blocked, require


@dataclass(frozen=True)
class Observation:
    owner: str
    generation: int
    exited: bool | None
    disk: str  # intact, absent, unknown


def monitor(journal, probe, recover, *, timeout=60, interval=1):
    """Observe a checkpointed task. No replay if an external call lost its reply.

    probe() must inspect the original process/VM, not infer an exit from HTTP.
    recover(action, checkpoint, generation) must reject stale or unapproved
    work, verify the restored application, and return (owner, checkpoint).
    """
    require(timeout > 0 and interval > 0, "invalid deadline")
    deadline = monotonic() + timeout
    previous = None
    while monotonic() < deadline:
        state = journal.state()
        require(state["pending"] is None, "uncertain effect")
        if state["phase"] == "finished":
            return journal.load(state["generation"])
        require(state["phase"] in ("saved", "lost", "stopped"), "missing checkpoint")
        if state["phase"] in ("lost", "stopped"):
            action = "restore" if state["phase"] == "lost" else "restart"
        else:
            obs = probe()
            require(
                (obs.owner, obs.generation) == (state["owner"], state["generation"]),
                "identity changed",
            )
            require(obs.disk in ("intact", "absent", "unknown"), "unknown disk state")
            if obs.exited is not True or obs.disk == "unknown" or obs != previous:
                previous = obs
                sleep(min(interval, max(0, deadline - monotonic())))
                continue
            if monotonic() >= deadline:
                break
            journal.observe_exit(obs.generation, obs.owner, obs.disk)
            action = "restore" if obs.disk == "absent" else "restart"
        generation = journal.claim(action)
        owner, checkpoint = recover(action, journal.load(generation), generation)
        journal.complete(action, generation, owner, checkpoint)
        return journal.load(generation + 1)
    raise Blocked("no confirmed exit before deadline")

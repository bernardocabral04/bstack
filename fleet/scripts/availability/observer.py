"""One trial, one journal. Every slot of every provider gets exactly one outcome.

A slot is `worked` only when a VM answered this slot's challenge with an authenticated
receipt before the deadline. An HTTP response alone never counts. When this process
could not look, the slot is `unobserved`, never `worked` and never blamed on a provider.
"""

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import signal
import subprocess as sp
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from guest import IDENTITY, blob, boot, content, sign, write_new

RECEIPT = {
    "version", *IDENTITY, "trial", "index", "challenge", "boot", "process", "seq",
    "startedAt", "uptime", "durationMs", "capacity", "result", "mac",
}  # fmt: skip
STATES = ("running", "suspended", "stopped", "archived", "expired", "unknown")
LOOKUP = 5
FROZEN = 2.0  # seconds of missing guest uptime before calling it a suspension
MAX_REPLY = 1 << 20


class Clock:
    """Wall time, a steady clock that includes suspension, and one that excludes it."""

    virtual = False
    # Linux CLOCK_MONOTONIC stops while suspended. macOS CLOCK_MONOTONIC does not.
    steady_id = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)

    def __init__(self):
        self.boot = boot()

    def wall(self):
        return time.time()

    def steady(self):
        return time.clock_gettime(self.steady_id)

    def awake(self):
        return time.monotonic()

    def sleep(self, seconds):
        time.sleep(seconds)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def offline():
    """True only when this Linux host has no default route. Sends nothing."""
    try:
        v4 = Path("/proc/net/route").read_text().splitlines()[1:]
        v6 = Path("/proc/net/ipv6_route").read_text().splitlines()
    except OSError:
        return False
    return not any(x.split()[1] == "00000000" for x in v4) and not any(
        x.split()[:2] == ["0" * 32, "00"] and x.split()[-1] != "lo" for x in v6
    )


def call(probe, request, timeout):
    """Run the pinned probe once. Returns (reply, problem)."""
    if sha(probe["path"]) != probe["sha256"]:
        return None, "probe_changed"
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(Path.home()), "LANG": "C.UTF-8"}
    proc = sp.Popen(
        [probe["path"], *probe["args"]],
        env=env,
        stdin=sp.PIPE,
        stdout=sp.PIPE,
        stderr=sp.DEVNULL,
        start_new_session=True,
    )
    try:
        raw, _ = proc.communicate(json.dumps(request).encode(), timeout=timeout)
    except sp.TimeoutExpired:
        # Not reaped yet, so the number still names the group this call created.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        return None, "probe_timeout"
    try:
        assert proc.returncode == 0 and len(raw) <= MAX_REPLY
        reply = json.loads(raw)
        assert isinstance(reply, dict) and reply["version"] == 1
        return reply, None
    except (AssertionError, ValueError, KeyError):
        return None, "probe_failed"


def checked(reply):
    """Validate the untrusted parts of a reply. Raises on any other shape."""
    http = reply["http"]
    assert reply["transport"] in ("ok", "unreachable", "refused", "unknown", "channel_down")
    assert http is None or type(http) is int
    assert isinstance(reply["receipts"], list) and len(reply["receipts"]) <= 200
    for row in reply["lifecycle"]:
        assert row["state"] in STATES and type(row["generation"]) is int
        assert isinstance(row["name"], str)
        assert row.get("expiresAt") is None or type(row["expiresAt"]) in (int, float)
    for row in reply["usage"] or []:
        assert isinstance(row["id"], str) and 0 < len(row["id"]) <= 100
        for key in ("turns", "tokens", "costCents"):
            value = row.get(key)
            assert value is None or (type(value) in (int, float) and value >= 0)
    return reply


class Provider:
    def __init__(self, name, spec):
        self.name, self.spec = name, spec
        self.identities = {}  # (name, generation) -> identity with its key
        self.receipts = {}  # (name, generation, index) -> digest
        self.last = {}  # (name, generation) -> last receipt and its bounds
        self.challenges = {}  # index -> challenge
        self.outcomes = {}  # index -> class
        self.usage = {}
        self.stopped = False
        self.expired = set()
        self.announced = set()
        self.states = {}  # last declared state of each worker

    def current(self):
        newest = {}
        for name, generation in self.identities:
            newest[name] = max(generation, newest.get(name, 0))
        return newest


class Observer:
    def __init__(self, root, clock=None, probe=None, offline_check=offline):
        self.root = Path(root)
        self.clock = clock or Clock()
        self.probe = probe or call
        self.offline = offline_check
        self.lock = threading.Lock()
        self.manifest = json.loads((self.root / "manifest.json").read_bytes())
        if self.manifest["mode"] != "rehearsal" and self.clock.virtual:
            raise ValueError("a real measurement needs a real clock")
        self.trial, self.slots = self.manifest["trial"], self.manifest["slots"]
        self.period = self.manifest["period"]
        self.providers = {n: Provider(n, s) for n, s in self.manifest["providers"].items()}
        self.origin = None

    # Journal

    def emit(self, event, **fields):
        row = {"at": self.clock.wall(), "steady": self.clock.steady(), "event": event, **fields}
        with self.lock:
            self.file.write(json.dumps(row).encode() + b"\n")
            self.file.flush()
            os.fsync(self.file.fileno())
        return row

    def open(self):
        path = self.root / "journal.jsonl"
        raw = path.read_bytes() if path.exists() else b""
        whole = raw[: raw.rfind(b"\n") + 1]
        self.file = path.open("ab")
        if len(whole) != len(raw):
            self.file.truncate(len(whole))
        rows = [json.loads(x) for x in whole.splitlines()]
        for row in rows:
            self.replay(row)
        if self.origin is None:
            self.origin = self.emit(
                "start", boot=self.clock.boot, virtual=self.clock.virtual, real=time.time()
            )
            return
        if len(whole) != len(raw):
            self.emit("journal_tail_discarded", bytes=len(raw) - len(whole))
        gap = round(self.clock.wall() - rows[-1]["at"], 3)
        self.emit("observer_restarted", gap=gap, host=self.clock.boot != self.origin["boot"])
        for p in self.providers.values():
            # The probe may have reached the VM. Its slot stays open to a late receipt only.
            for index in sorted(set(p.challenges) - set(p.outcomes)):
                self.close(p, index, "unobserved", "observer_restart")

    def replay(self, row):
        event, p = row["event"], self.providers.get(row.get("provider"))
        if event == "start":
            self.origin = row
        elif event == "probe":
            p.challenges[row["index"]] = row["challenge"]
        elif event == "outcome":
            p.outcomes[row["index"]] = row["class"]
        elif event == "receipt":
            r = row["receipt"]
            key = (r["name"], r["generation"])
            p.receipts[(*key, r["index"])] = r["mac"]
            if not row["late"]:
                p.last[key] = {"receipt": r, "sent": row["sent"], "received": row["received"]}
        elif event == "usage":
            p.usage[row["entry"]["id"]] = row["entry"]
        elif event == "identity":
            p.announced.add((row["name"], row["generation"]))
        elif event == "lifecycle":
            state = {k: row[k] for k in ("name", "generation", "state", "expiresAt")}
            p.states[(row["name"], row["generation"])] = state
        elif event == "budget_exceeded":
            p.stopped = True
        elif event == "expired":
            p.expired.add((row["name"], row["generation"]))

    def elapsed(self):
        if self.clock.boot == self.origin["boot"]:
            return self.clock.steady() - self.origin["steady"]
        return self.clock.wall() - self.origin["at"]

    def close(self, p, index, kind, cause, **fields):
        assert index not in p.outcomes
        p.outcomes[index] = kind
        self.emit(
            "outcome", provider=p.name, index=index, **{"class": kind, "cause": cause}, **fields
        )

    # Identities

    def load(self, p):
        for file in sorted((self.root / "identities" / p.name).glob("*.json")):
            doc = json.loads(file.read_bytes())
            key = (doc["name"], doc["generation"])
            if key not in p.identities:
                p.identities[key] = doc
                if key not in p.announced:
                    p.announced.add(key)
                    self.emit("identity", provider=p.name, **{k: doc[k] for k in IDENTITY})

    # One slot

    def accept(self, p, receipt, index, sent, received):
        """Returns the worker key for a valid receipt of this slot, else a reason."""
        try:
            assert set(receipt) == RECEIPT and receipt["version"] == 1
            key = (receipt["name"], receipt["generation"])
            me = p.identities[key]
            assert hmac.compare_digest(sign(me["key"], receipt), receipt["mac"])
            assert all(receipt[k] == me[k] for k in IDENTITY)
        except (AssertionError, KeyError, TypeError, ValueError):
            return "receipt_invalid"
        slot = receipt["index"]
        raw = content(self.trial, slot, receipt["challenge"], *key)
        if (
            receipt["trial"] != self.trial
            or p.challenges.get(slot) != receipt["challenge"]
            or receipt["result"] != blob(raw)
        ):
            return "receipt_invalid"
        known = p.receipts.get((*key, slot))
        if known is not None:
            if known == receipt["mac"]:
                return "duplicate"
            # Two different executions of one challenge.
            self.emit("conflict", provider=p.name, index=slot, name=key[0], generation=key[1])
            return "conflict"
        late = slot != index
        p.receipts[(*key, slot)] = receipt["mac"]
        self.emit(
            "receipt", provider=p.name, late=late, sent=sent, received=received, receipt=receipt
        )
        self.lifecycle(p, key, receipt, sent, received, late)
        return "late" if late else key

    def lifecycle(self, p, key, receipt, sent, received, late):
        name, generation = key
        tag = {"provider": p.name, "name": name, "generation": generation, "index": receipt["index"]}
        expiry = p.identities[key].get("expiresAt")
        if expiry and receipt["startedAt"] > expiry:
            self.emit("work_after_expiry", **tag)
        if not late and generation < p.current()[name]:
            self.emit("superseded_worker_active", **tag)
        old = p.last.get(key)
        if late:
            return  # its reception time says nothing about when it ran
        if old:
            before = old["receipt"]
            if before["boot"] != receipt["boot"]:
                self.emit("boot_changed", **tag)
            else:
                # Uptime was read between `sent` and `received`, so this is a lower bound.
                missing = (sent - old["received"]) - (receipt["uptime"] - before["uptime"])
                if missing > FROZEN:
                    self.emit("suspension_inferred", seconds=round(missing, 3), **tag)
                if before["process"] != receipt["process"]:
                    self.emit("worker_restarted", **tag)
        p.last[key] = {"receipt": receipt, "sent": sent, "received": received}

    def spend(self, p, usage):
        for entry in usage or []:
            entry = {k: entry.get(k) for k in ("id", "turns", "tokens", "costCents")}
            if p.usage.get(entry["id"]) != entry:
                p.usage[entry["id"]] = entry
                self.emit("usage", provider=p.name, entry=entry)
        limits = p.spec["budget"]
        for key, limit in (("turns", limits["maxTurns"]), ("costCents", limits["maxCostCents"])):
            total = sum(e[key] or 0 for e in p.usage.values())
            if total > limit and not p.stopped:
                p.stopped = True
                self.emit("budget_exceeded", provider=p.name, measure=key, total=total, limit=limit)

    def expire(self, p):
        for key, me in p.identities.items():
            if me.get("expiresAt") and self.clock.wall() > me["expiresAt"] and key not in p.expired:
                p.expired.add(key)
                self.emit("expired", provider=p.name, name=key[0], generation=key[1])

    def observe(self, p, index):
        self.load(p)
        self.expire(p)
        if p.stopped:
            return self.close(p, index, "unobserved", "budget_stop")
        left = (index + 1) * self.period - self.elapsed()
        timeout = min(p.spec["timeout"], left * 0.9)
        if timeout < self.period * 0.1:
            return self.close(p, index, "unobserved", "observer_gap")
        lookup = [
            {"index": i, "challenge": p.challenges[i]}
            for i in sorted(p.challenges)[-LOOKUP:]
            if p.outcomes.get(i) != "worked"
        ]
        challenge = secrets.token_hex(16)
        p.challenges[index] = challenge
        # Recorded before the call. After a crash this slot is never probed again.
        self.emit("probe", provider=p.name, index=index, challenge=challenge)
        request = {
            "version": 1,
            "action": "observe",
            "trial": self.trial,
            "index": index,
            "challenge": challenge,
            # A replaced generation gets no new work. Its earlier receipts are still read.
            "workers": [{k: p.identities[key][k] for k in IDENTITY} for key in p.current().items()],
            "lookup": lookup,
            # The probe needs time to start and to print its reply.
            "deadline": round(timeout - max(timeout * 0.1, min(1, timeout * 0.3)), 3),
        }
        sent = self.clock.steady()
        try:
            reply, problem = self.probe(p.spec["probe"], request, timeout)
        except OSError:
            reply, problem = None, "probe_failed"
        received = self.clock.steady()
        fields = {"seconds": round(received - sent, 3), "http": None, "proven": 0, "usage": False}
        if reply is not None:
            try:
                reply = checked(reply)
            except (AssertionError, KeyError, TypeError):
                problem = "probe_failed"
        if problem:
            if problem != "probe_timeout":
                return self.close(p, index, "unobserved", problem, **fields)
            if self.offline():
                return self.close(p, index, "unobserved", "observer_offline", **fields)
            return self.close(p, index, "unavailable", problem, **fields)
        judged = [self.accept(p, r, index, sent, received) for r in reply["receipts"]]
        self.spend(p, reply["usage"])
        workers = sorted({k[0] for k in judged if isinstance(k, tuple)})
        reasons = {x for x in judged if isinstance(x, str)}
        fields.update(http=reply["http"], proven=len(workers), transport=reply["transport"])
        fields["usage"] = reply["usage"] is not None
        for row in reply["lifecycle"]:
            key = (row["name"], row["generation"])
            state = {k: row.get(k) for k in ("name", "generation", "state", "expiresAt")}
            if key in p.identities and state != p.states.get(key):
                p.states[key] = state
                self.emit("lifecycle", provider=p.name, **state)
        if "conflict" in reasons:
            return self.close(p, index, "unavailable", "conflict", **fields)
        if len(workers) >= p.spec["workers"]:
            return self.close(p, index, "worked", None, **fields)
        if self.offline():
            return self.close(p, index, "unobserved", "observer_offline", **fields)
        if reply["transport"] == "channel_down" and "receipt_invalid" not in reasons:
            # Our own relays were down. The VM had nobody to ask.
            return self.close(p, index, "unobserved", "channel_down", **fields)
        self.close(p, index, "unavailable", self.cause(p, reply, workers, reasons), **fields)

    def cause(self, p, reply, workers, reasons):
        """Why no work was proven. Declared states explain a failure, never a success."""
        if workers:
            return "capacity_below_minimum"
        if reply["transport"] == "unreachable":
            return "network_unreachable"
        newest = set(p.current().items())
        if newest and newest <= p.expired:
            return "expired"
        states = {r["state"] for r in reply["lifecycle"] if (r["name"], r["generation"]) in newest}
        for state in ("suspended", "expired", "archived", "stopped"):
            if states == {state}:
                return state
        if "receipt_invalid" in reasons:
            return "receipt_invalid"
        if reply["http"] and 200 <= reply["http"] < 300:
            return "http_without_work"
        return "refused" if reply["transport"] == "refused" else "no_receipt"

    # Loop

    def step(self, pool):
        """Settle every slot up to now. Returns the index just handled."""
        now = self.elapsed()
        index = min(int(max(now, 0) // self.period), self.slots)
        for p in self.providers.values():
            for old in range(index):
                if old not in p.outcomes:
                    self.close(p, old, "unobserved", "observer_gap")
        if index < self.slots:
            todo = [p for p in self.providers.values() if index not in p.outcomes]
            for job in [pool.submit(self.observe, p, index) for p in todo]:
                job.result()
        return index

    def watch_clock(self, before):
        """Suspension or a clock step on this host, never attributed to a provider."""
        now = (self.clock.wall(), self.clock.steady(), self.clock.awake())
        wall, steady, awake = (b - a for a, b in zip(before, now))
        if steady - awake > 1:
            self.emit("observer_suspended", seconds=round(steady - awake, 3))
        if abs(wall - steady) > 1:
            self.emit("clock_step", seconds=round(wall - steady, 3))
        return now

    def run(self):
        with (self.root / "lock").open("a") as lock:
            for left in range(20, -1, -1):
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    # `status` holds it for an instant. Another observer holds it for good.
                    if not left:
                        raise SystemExit("already_running") from None
                    time.sleep(0.1)
            if (self.root / "done.json").exists():
                return
            self.open()
            tick = (self.clock.wall(), self.clock.steady(), self.clock.awake())
            status = "completed"
            with ThreadPoolExecutor(len(self.providers)) as pool:
                while True:
                    if (self.root / "stop").exists():
                        status = "stopped"
                        break
                    index = self.step(pool)
                    tick = self.watch_clock(tick)
                    if index >= self.slots:
                        break
                    while (left := (index + 1) * self.period - self.elapsed()) > 0:
                        if (self.root / "stop").exists():
                            break
                        self.clock.sleep(min(left, 1))
            self.finish(status)

    def finish(self, status):
        self.emit("end", status=status, elapsed=round(self.elapsed(), 3), real=time.time())
        self.file.close()
        write_new(self.root / "done.json", {"status": status, "journal": sha(self.root / "journal.jsonl")})


def main(root):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    root = Path(root)
    for name, digest in json.loads((root / "manifest.json").read_bytes())["code"].items():
        if sha(root / "code" / name) != digest:
            raise SystemExit("code_changed")
    Observer(root).run()


if __name__ == "__main__":
    main(sys.argv[1])

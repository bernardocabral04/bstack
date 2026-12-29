#!/usr/bin/env python3
"""Runs inside the provider VM. One challenge, one real Git job, one signed receipt.

  guest.py once STATE           request JSON on stdin, reply JSON on stdout
  guest.py watch SPOOL STATE    same, over a private request/reply folder
  guest.py enroll [--foreground]   launch document on stdin: create the key here, then poll
  guest.py poll STATE           resume polling in the same VM after the process died

STATE/identity.json is placed by whoever prepared the generation. The key never
appears in a request, a reply or a log, so a relay cannot make up a receipt.
With `enroll` the VM makes the key and only the operator can open the sealed copy.
From then on the VM asks for work over outgoing HTTPS. No model turn is involved.
The launch also carries a limit that this VM enforces alone, for when every relay is gone.
Standard library only, Python 3.9 or later. See docs/availability.md.
"""

import base64
import contextlib
import fcntl
import hashlib
import hmac
import http.client
import json
import os
import re
import shutil
import subprocess as sp
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

IDENTITY = ("name", "generation", "externalId", "environmentId")
PROCESS = os.urandom(8).hex()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def sign(key, receipt):
    body = {k: v for k, v in receipt.items() if k != "mac"}
    return hmac.new(bytes.fromhex(key), canonical(body), hashlib.sha256).hexdigest()


def content(trial, index, challenge, name, generation):
    return (
        f"fleet availability-v1 trial={trial} index={index} "
        f"challenge={challenge} name={name} generation={generation}\n"
    ).encode()


def blob(raw):
    """Git object ID, computed without Git so both sides can compare."""
    return hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()


def private(path):
    info = path.lstat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or path.is_symlink():
        raise PermissionError("not_private")
    return path


def write_new(path, value):
    """Atomic and exclusive. An existing file is never replaced."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".writing-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(canonical(value))
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, path)
    finally:
        os.unlink(tmp)


def boot():
    file = Path("/proc/sys/kernel/random/boot_id")
    if file.exists():
        raw = file.read_text().strip()
    else:
        raw = sp.check_output(
            ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], text=True, timeout=5
        ).strip()
    return hashlib.sha256(raw.encode()).hexdigest()


def capacity(folder):
    memory = None
    with contextlib.suppress(OSError, StopIteration, ValueError):
        line = next(
            x
            for x in Path("/proc/meminfo").read_text().splitlines()
            if x.startswith("MemAvailable:")
        )
        memory = int(line.split()[1]) // 1024
    return {
        "cpus": os.cpu_count(),
        "memAvailableMiB": memory,
        "diskFreeMiB": shutil.disk_usage(folder).free >> 20,
        "load1": round(os.getloadavg()[0], 2),
    }


def git_job(folder, raw):
    """Create a repository without a template, write an object and read it back."""
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(folder),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }

    def git(*args, data=None):
        return sp.run(
            ["git", *args],
            cwd=folder,
            env=env,
            input=data,
            capture_output=True,
            timeout=15,
            check=True,
        ).stdout

    git("init", "--quiet", "--template=", "--object-format=sha1")
    oid = git("hash-object", "-w", "--stdin", data=raw).decode().strip()
    if git("cat-file", "blob", oid) != raw or oid != blob(raw):
        raise ValueError("roundtrip")
    return oid


def answer(state, request):
    """Return {status, receipt?}. The same challenge never runs twice."""
    state = private(Path(state))
    me = json.loads(private(state / "identity.json").read_bytes())
    trial, index = request["trial"], request["index"]
    challenge = request["challenge"]
    if not (
        re.fullmatch("[a-f0-9]{16}", trial)
        and type(index) is int
        and 0 <= index < 100000
        and re.fullmatch("[a-f0-9]{32}", challenge)
    ):
        return {"status": "invalid"}
    mine = {k: me[k] for k in IDENTITY}
    if mine not in request["workers"]:
        return {"status": "identity_mismatch"}
    session = os.environ.get("CLAUDE_CODE_REMOTE_SESSION_ID")
    if session and me["externalId"].startswith("ant-"):
        actual = "ant-" + hashlib.sha256(session.encode()).hexdigest()[:32]
        if actual != me["externalId"]:
            return {"status": "identity_mismatch"}
    base = state / "receipts"
    base.mkdir(mode=0o700, exist_ok=True)
    done, claim = base / f"{trial}-{index}.json", base / f"{trial}-{index}.claim"
    with (state / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if done.exists():
            receipt = json.loads(done.read_bytes())
            same = receipt["challenge"] == challenge
            return {"status": "known", "receipt": receipt} if same else {"status": "conflict"}
        if claim.exists():
            # A previous process died after claiming. Report the doubt, do not rerun.
            return {"status": "uncertain"}
        if request.get("lookup"):
            return {"status": "absent"}
        if time.time() * 1000 > request["expiresAt"]:
            # A VM that wakes up with a backlog must not burn through old slots.
            return {"status": "expired"}
        seq = 1 + len(list(base.glob(f"{trial}-*.claim")))
        write_new(claim, {"seq": seq, "at": time.time()})
        started, began = time.time(), time.monotonic()
        raw = content(trial, index, challenge, me["name"], me["generation"])
        with tempfile.TemporaryDirectory(dir=state, prefix="job-") as folder:
            oid = git_job(Path(folder), raw)
        receipt = {
            "version": 1,
            **mine,
            "trial": trial,
            "index": index,
            "challenge": challenge,
            "boot": boot(),
            "process": PROCESS,
            "seq": seq,
            "startedAt": started,
            # Excludes suspension on Linux and macOS, which is what exposes it.
            "uptime": time.monotonic(),
            "durationMs": round((time.monotonic() - began) * 1000, 1),
            "capacity": capacity(state),
            "result": oid,
        }
        receipt["mac"] = sign(me["key"], receipt)
        write_new(done, receipt)
        return {"status": "done", "receipt": receipt}


def watch(spool, state):
    spool = private(Path(spool))
    me = json.loads(private(Path(state) / "identity.json").read_bytes())
    seen = set()
    while not (spool / "stop").exists():
        for file in sorted((spool / "requests").glob("*.json")):
            reply = spool / "replies" / f"{file.stem}-{me['name']}-g{me['generation']}.json"
            if file.name in seen or reply.exists():
                continue
            with contextlib.suppress(FileNotFoundError, FileExistsError):
                # The relay may withdraw the request while we look at it.
                write_new(reply, answer(state, json.loads(file.read_bytes())))
            seen.add(file.name)
        time.sleep(0.1)


# Outgoing channel. The other end is relay.py.

WAIT = 20  # seconds that a relay may hold a poll open
BACKOFF = 15  # a returning relay is found well inside one slot
SILENCE = 3600  # leave after this long with every relay refusing us
LIMIT = 48 * 3600  # longest life of an executor, whatever the launch says
LOCAL = re.compile(r"http://127\.0\.0\.1:[0-9]{2,5}")
STABLE = re.compile(r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")


class Denied(Exception):
    """A definite answer. Anything else is a doubt and may be retried."""


def derive(key, label):
    """The relay gets the channel key. It cannot go back to the key that signs receipts."""
    return hmac.new(bytes.fromhex(key), b"fleet-availability-" + label.encode(), hashlib.sha256).hexdigest()


def seal(key, side, doc):
    body = side.encode() + b"\0" + canonical({k: v for k, v in doc.items() if k != "mac"})
    return {**doc, "mac": hmac.new(bytes.fromhex(key), body, hashlib.sha256).hexdigest()}


def sealed(key, side, doc):
    mac = doc.get("mac") if isinstance(doc, dict) else None
    return isinstance(mac, str) and hmac.compare_digest(seal(key, side, doc)["mac"].encode(), mac.encode())


class Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def post(origin, doc, timeout):
    """One POST. The provider's own proxy and CA settings apply. Redirects do not."""
    data = canonical(doc)
    request = urllib.request.Request(origin + "/availability", data, {
        "Content-Type": "application/json", "User-Agent": "fleet-availability/1",
    })
    try:
        with urllib.request.build_opener(Stay).open(request, timeout=timeout) as r:
            return json.loads(r.read(1 << 18))
    except urllib.error.HTTPError as e:
        with e:
            if e.code == 403:
                reason = json.loads(e.read(1 << 12) or b"{}")
                raise Denied(str(reason.get("refused", "refused"))) from None
        raise


def external(provider, ticket):
    """Anthropic names the session inside the VM. Codex does not, so the one-use ticket names the launch."""
    if provider == "anthropic":
        session = os.environ.get("CLAUDE_CODE_REMOTE_SESSION_ID")
        if not session:
            raise Denied("not_remote")
        return "ant-" + hashlib.sha256(session.encode()).hexdigest()[:32]
    return "launch-" + hashlib.sha256(ticket.encode()).hexdigest()[:32]


def steady():
    """Includes suspension on Linux and macOS, so a frozen VM does not get extra time."""
    return time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


def remaining(state):
    """Seconds left of the local limit. Running the launch or `poll` again does not extend it."""
    start = json.loads((state / "limit.json").read_bytes())
    same = start["boot"] == boot()
    used = steady() - start["steady"] if same else time.time() - start["at"]
    return start["seconds"] - max(0, used)


def enroll(doc, home):
    """Create this generation once. Running the same launch again in this VM changes nothing."""
    origins = doc["relays"]
    if not all(STABLE.fullmatch(o) or LOCAL.fullmatch(o) for o in origins):
        raise Denied("origin_invalid")
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,39}", doc["name"]) or type(doc["generation"]) is not int:
        raise Denied("launch_invalid")
    if type(doc["seconds"]) not in (int, float) or not 0 < doc["seconds"] <= LIMIT:
        raise Denied("launch_invalid")
    ticket = derive(doc["proof"], "ticket")
    home.mkdir(mode=0o700, exist_ok=True)
    state = private(home) / f"{doc['name']}-g{doc['generation']}"
    state.mkdir(mode=0o700, exist_ok=True)
    with (private(state) / "enroll.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (state / "enrolment.json").exists():
            me = {
                "name": doc["name"],
                "generation": doc["generation"],
                "externalId": external(doc["provider"], ticket),
                # This job needs no T3. The value only tells generations apart.
                "environmentId": "direct-" + os.urandom(16).hex(),
            }
            key = os.urandom(32).hex()
            with tempfile.NamedTemporaryFile(dir=state) as public:
                public.write(base64.b64decode(doc["public"], validate=True))
                public.flush()
                box = sp.run(
                    ["openssl", "pkeyutl", "-encrypt", "-pubin", "-keyform", "DER", "-inkey", public.name,
                     "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256"],
                    input=bytes.fromhex(key), capture_output=True, timeout=30, check=True,
                ).stdout  # fmt: skip
            enrolment = {"version": 1, "kind": "enroll", "ticket": ticket, "identity": me,
                         "boot": boot(), "box": base64.b64encode(box).decode()}  # fmt: skip
            # A relay sees the ticket but not the proof, so it cannot put its own key here.
            enrolment = seal(doc["proof"], "enrolment", enrolment)
            with contextlib.suppress(FileExistsError):
                write_new(state / "identity.json", {**me, "key": key, "expiresAt": None})
            if json.loads((state / "identity.json").read_bytes())["key"] != key:
                raise Denied("enrolment_interrupted")
            write_new(state / "relays.json", origins)
            write_new(state / "limit.json", {"boot": boot(), "steady": steady(), "at": time.time(),
                                             "seconds": doc["seconds"]})  # fmt: skip
            write_new(state / "enrolment.json", enrolment)
    return state


class Poller:
    """One per relay. Each relay may hand out the same challenge. `answer` still runs it once."""

    def __init__(self, state, origin, send=post):
        self.state, self.origin, self.send = state, origin, send
        self.me = json.loads((state / "identity.json").read_bytes())
        self.key = derive(self.me["key"], "channel")
        self.enrolment = json.loads((state / "enrolment.json").read_bytes())
        self.enrolled = False
        self.count, self.outbox = 0, []

    def turn(self, wait=WAIT):
        """One exchange. Returns False when this relay ends the work with a signed stop."""
        if not self.enrolled:
            self.send(self.origin, self.enrolment, 20)
            self.enrolled = True
        self.count = max(self.count + 1, time.time_ns())
        sending = self.outbox[:8]
        message = {"version": 1, "kind": "poll", "name": self.me["name"], "generation": self.me["generation"],
                   "count": self.count, "wait": wait, "answers": sending}  # fmt: skip
        reply = self.send(self.origin, seal(self.key, "vm", message), wait + 15)
        if not sealed(self.key, "relay", reply) or reply["count"] != self.count:
            raise ValueError("reply")
        if "after" in reply:
            # The clock of this VM went back. Nothing was accepted, so send the same again.
            self.count = reply["after"]
            return True
        del self.outbox[: len(sending)]
        for job in reply["jobs"]:
            # Relative time. The answer does not depend on this VM having the right clock.
            request = {**job, "expiresAt": (time.time() + job["ttl"]) * 1000}
            self.outbox.append({"trial": job["trial"], "index": job["index"], **answer(self.state, request)})
        return not reply["stop"]

    def run(self, left):
        """`left()` gives the seconds of the local limit. An unreachable relay cannot extend it."""
        delay, quiet = 1, time.time()
        while (rest := left()) > 0:
            try:
                if not self.turn(min(WAIT, rest)):
                    return
                delay, quiet = 1, time.time()
                continue
            except Denied as e:
                if str(e) == "ticket_used":
                    # The launch also ran in another VM. Neither may go on: the operator starts again.
                    os._exit(3)
                if time.time() - quiet > SILENCE:
                    return
            except (OSError, ValueError, KeyError, TypeError, sp.SubprocessError, http.client.HTTPException):
                pass  # unreachable relay, a reply cut by the HTTPS front or a job that failed: its claim stays as a doubt
            time.sleep(max(0, min(delay, left())))
            delay = min(delay * 2, BACKOFF)


def poll(state):
    state = private(Path(state))
    with (state / "poll.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Denied("already_running") from None
        lock.truncate(0)
        lock.write(str(os.getpid()))
        lock.flush()
        origins = json.loads((state / "relays.json").read_bytes())
        jobs = [threading.Thread(target=Poller(state, o).run, args=(lambda: remaining(state),)) for o in origins]
        for j in jobs:
            j.start()
        for j in jobs:
            j.join()


def detach():
    """Leave the turn. Whether the provider lets this process live is what the trial measures."""
    if os.fork():
        os._exit(0)
    os.setsid()
    null = os.open(os.devnull, os.O_RDWR)
    for fd in range(3):
        os.dup2(null, fd)


def main(argv):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    if len(argv) == 2 and argv[0] == "once":
        print(json.dumps(answer(argv[1], json.loads(sys.stdin.buffer.read(1 << 16)))))
    elif len(argv) == 3 and argv[0] == "watch":
        watch(argv[1], argv[2])
    elif argv in (["enroll"], ["enroll", "--foreground"]) or len(argv) == 2 and argv[0] == "poll":
        try:
            state = Path(argv[1]) if argv[0] == "poll" else None
            if not state:
                state = enroll(json.loads(sys.stdin.buffer.read(1 << 16)), Path.home() / ".fleet-availability")
            print("FLEET_AVAILABILITY started", state.name, flush=True)
            if argv == ["enroll"]:
                detach()
            poll(state)
        except Denied as e:
            print("FLEET_AVAILABILITY denied", e)
            raise SystemExit(3) from None
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    main(sys.argv[1:])

"""One private spool per remote T3 turn. No network or provider secrets."""

import hashlib
import json
import os
import select
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def binding(request):
    original = {k: v for k, v in request.items() if k != "persisted"}
    return digest(json.dumps(original, sort_keys=True, separators=(",", ":")))


def check(ok):
    if not ok:
        raise ValueError("unverified handoff")


class Mailbox:
    def __init__(self, path):
        self.path = Path(path)
        st = self.path.lstat()
        check(
            self.path.resolve() == self.path
            and st.st_uid == os.getuid()
            and st.st_mode & 0o077 == 0
        )

    def turn(self, request, create=False):
        # Same identity, different history must collide with the first intent.
        ids = [request[k] for k in ("environmentId", "threadId", "runId")]
        check(all(isinstance(x, str) and x for x in ids))
        child = self.path / digest(json.dumps(ids, separators=(",", ":")))
        if create:
            child.mkdir(mode=0o700, exist_ok=True)
        return Mailbox(child)

    def route(self, action, request):
        return self.turn(request, create=action == "start").transport(action, request)

    def save(self, name, obj):
        path = self.path / name
        with tempfile.NamedTemporaryFile(mode="w", dir=self.path) as tmp:
            json.dump(obj, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, path)
            fd = os.open(self.path, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def load(self, name):
        return json.loads((self.path / name).read_text())

    def stage(self, request, ticket, suffix, answer):
        check(self.load("intent") == binding(request) == ticket)
        check(digest(request["persisted"] + suffix) == answer)
        self.save("reply", [ticket, digest(request["persisted"]), suffix, answer])

    def transport(self, action, request):
        ticket = binding(request)
        if action == "start":
            self.save("intent", ticket)
            # If T3 disappears, only a new verified continuation may collect.
            for _ in range(600):
                if select.select([sys.stdin], [], [], 0.5)[0]:
                    raise SystemExit(0)
                if (self.path / "reply").exists():
                    return {"status": "saved"}
            raise TimeoutError
        check(self.load("intent") == ticket)
        if action == "status":
            return {"status": "saved"} if (self.path / "reply").exists() else None
        bound, prefix, suffix, answer = self.load("reply")
        check(bound == ticket)
        if action == "confirm":
            check(
                digest(request["persisted"]) == answer and self.load("issued") == answer
            )
            self.save("confirmed", answer)
            return {"status": "confirmed"}
        check(action == "resume" and digest(request["persisted"]) == prefix)
        check(digest(request["persisted"] + suffix) == answer)
        self.save("issued", answer)
        return {"status": "issued", "suffix": suffix}


if __name__ == "__main__":
    os.umask(0o077)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import fleet_acp

    box = Mailbox(Path(sys.argv[2]))
    check(sys.argv[3:] in ([], ["--single-turn"]))
    transport = box.transport if sys.argv[3:] else box.route
    fleet_acp.serve(
        SimpleNamespace(
            data=Path(sys.argv[1]), parent=os.getppid(), transport=transport
        )
    )

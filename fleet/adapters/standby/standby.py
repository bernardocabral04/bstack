"""One fixed replacement per private VM channel. No host paths in requests."""

import json
import re
import select
import subprocess as sp
from pathlib import Path


def require(condition):
    if not condition:
        raise ValueError("standby evidence mismatch")


class Slot:
    """The host supplies an approved image and a private serial connection."""

    def __init__(self, target, manager, pair, seconds, launch):
        self.scope = (target, manager, pair, seconds)
        self.launch = launch
        self.vm = None
        self.receipts = {}

    def handle(self, request):
        q = dict(request)
        action = q.pop("action")
        stage = q["stage"]
        require(q["version"] == 1 and q["epoch"] > 0)
        require(
            tuple(q[k] for k in ("target", "manager", "pair", "failoverSeconds"))
            == self.scope
        )
        require(re.fullmatch("[0-9a-f]{24}", q["requestId"]))
        fields = {
            "version",
            "stage",
            "requestId",
            "target",
            "manager",
            "pair",
            "failoverSeconds",
            "epoch",
        }
        if stage != "create":
            fields.add("bootId")
        if stage == "activate":
            fields.add("digest")
        require(set(q) == fields)
        if action == "lookup":
            old, answer = self.receipts[stage]
            require(old == q and self.vm.proc.poll() is None)
            if stage == "activate":
                self.vm.send({"kind": "watching", "request": q})
                require(self.vm.recv() == {"kind": "watching", "ready": True})
            return answer
        require(action == stage and stage not in self.receipts)
        if stage == "create":
            require(self.vm is None)
            self.vm = self.launch()
        else:
            require(
                self.vm is not None
                and self.vm.proc.poll() is None
                and q["bootId"] == self.vm.identity
            )
            require(q["epoch"] == self.receipts["create"][0]["epoch"])
            require(
                stage == "configure"
                or (stage == "activate" and "configure" in self.receipts)
            )
            self.vm.send({"kind": stage, "request": q})
            require(self.vm.recv() == {"kind": stage, "ready": True})
        answer = {
            key: q[key] for key in ("version", "manager", "pair", "stage", "requestId")
        }
        answer.update(
            status="ok",
            bootId=self.vm.identity,
            watching=stage == "activate",
            digest=q.get("digest", ""),
        )
        self.receipts[stage] = (q, answer)
        return answer


class Receiver:
    """Only the new guest's local template can authorize executables and profiles."""

    def __init__(self, binary, env, template, boot, *, once=False):
        self.binary, self.env, self.template, self.boot = binary, env, template, boot
        self.once = once
        self.watch = None
        self.config = None
        self.activation = None

    def handle(self, message):
        kind, q = message["kind"], message["request"]
        require(q["bootId"] == self.boot)
        if kind == "watching":
            require(self.activation == q and self.watch.poll() is None)
        elif kind == "configure":
            require(self.config is None and q["stage"] == kind)
            require(
                self.template["manager"]
                == {"id": q["manager"], "failoverSeconds": q["failoverSeconds"]}
            )
            require(self.template["replica"] == {"id": q["pair"], "site": "reserve"})
            home = Path(self.env["HOME"])
            require(not (home / ".local/state/fleet/live/fleet.sqlite").exists())
            folder = home / ".config/fleet"
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (folder / "policy.json").open("x") as f:
                json.dump(self.template, f)
            # Validate the policy with the deployed binary before accepting data.
            sp.run(
                [self.binary, "providers", "--json"],
                env=self.env,
                stdin=sp.DEVNULL,
                stdout=sp.DEVNULL,
                check=True,
                timeout=10,
            )
            self.config = q
        elif kind == "activate":
            require(self.watch is None and self.config and q["stage"] == kind)
            require(
                all(
                    q[k] == self.config[k]
                    for k in ("manager", "pair", "epoch", "target", "failoverSeconds")
                )
            )
            raw = sp.check_output(
                [self.binary, "replica", "status", "--json"],
                env=self.env,
                stdin=sp.DEVNULL,
                timeout=10,
            )
            s = json.loads(raw)["data"]
            require(
                s["digest"] == q["digest"]
                and s["epoch"] == q["epoch"]
                and s["revision"] == 1
            )
            require(
                s["id"] == q["pair"]
                and s["manager"] == q["manager"]
                and s["site"] == "reserve"
                and not s["promoted"]
            )
            cmd = [self.binary, "daemon", "watch", "--json", "--notify-ready"]
            if self.once:
                cmd.append("--once")
            self.watch = sp.Popen(
                cmd, env=self.env, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE
            )
            require(select.select([self.watch.stderr], [], [], 10)[0])
            require(
                self.watch.stderr.readline() == b"fleet-watch-ready\n"
                and self.watch.poll() is None
            )
            self.activation = q
        else:
            raise ValueError("unsupported operation")
        return {"kind": kind, "ready": True}

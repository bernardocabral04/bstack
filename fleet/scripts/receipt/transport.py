"""Private, one-generation interconnect. The operator chooses the roles within a fixed inventory."""

import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import select
import shlex
import signal
import socket
import socketserver
import subprocess as sp
import threading
import time
import zlib
from pathlib import Path

from rc32_cloud import save
from rc32_cloud_hooks import Halt, check, private_file, sha
from receipt.mac import MAC, MacAuthority
from receipt.mailbox42 import digest, reservation

HERE = Path(__file__).resolve().parent
PACKAGE = HERE.parents[1]
GATE = "linux-box-1"
BACKUP = "linux-box-2"
SSH = [
    "/usr/bin/ssh",
    "-T",
    "-S",
    "none",
    "-oBatchMode=yes",
    "-oStrictHostKeyChecking=yes",
    "-oForwardAgent=no",
    "-oClearAllForwardings=yes",
    "-oConnectTimeout=8",
    "--",
]

# Admission is checked by the target itself. Only retry a refusal before node.py ran.
ADMIT = """
import os,subprocess,sys,time
from pathlib import Path
root=Path.cwd()
cmd=[str(Path.home()/".agents/bin/agent-home"),"fleet","run","--suite","--",
     "sh","-ec",'cd "$1"; exec /usr/bin/python3 -EB node.py',"sh",str(root)]
for _ in range(60):
    r=subprocess.run(cmd,capture_output=True)
    if r.returncode==0:sys.exit(0)
    if not (root/"settings").exists() or b"Aguarda por recursos" not in r.stderr+r.stdout:
        sys.stderr.buffer.write(r.stderr[-2000:])
        sys.exit(1)
    time.sleep(6)
sys.exit(3)
"""
START = """
import json,os,sys,subprocess
from pathlib import Path
os.umask(0o077)
data=json.load(sys.stdin)
root=Path.home()/data["dir"]
root.mkdir()
for name,body in data["files"].items():
    (root/name).write_text(body)
cmd=["systemd-run","--user","--collect","--quiet","--unit",data["dir"][1:],
     "--property=RuntimeMaxSec=1350s","--property=UMask=0077","--property=UnsetEnvironment=CPA_POOL_KEY",
     "--working-directory",str(root),"/usr/bin/python3","-IB","-c",data["admit"]]
subprocess.run(cmd,check=True)
if data.get("holdReply"):
    # Leave only the one-shot SSH helper waiting. The service runs normally.
    import time
    (root/"reply-held").touch(exist_ok=False)
    time.sleep(10)
    (root/"reply-held").unlink()
    sys.exit(75)
"""
LINK = """
import socket,sys
s=socket.socket(socket.AF_UNIX)
s.connect("link")
s.sendall(sys.argv[1].encode()+b"\\n")
f=s.makefile('rb')
if sys.argv[1]=='start':
    for line in sys.stdin.buffer:
        s.sendall(line)
        r=f.readline()
        if not r:sys.exit(2)
        sys.stdout.buffer.write(r)
        sys.stdout.flush()
elif sys.argv[1] in ('check','withdraw'):
    if sys.argv[1]=='withdraw':
        s.sendall(sys.stdin.buffer.readline())
    sys.stdout.buffer.write(f.readline())
s.close()
"""


PROXY = """#!/usr/bin/env python3
import json,sys,socket
with socket.socket(socket.AF_UNIX) as s:
    s.settimeout(24)
    s.connect('relay.sock')
    s.sendall(json.dumps([ACTION,sys.stdin.read()]).encode())
    s.shutdown(socket.SHUT_WR)
    sys.stdout.buffer.write(s.makefile('rb').read())
"""


def refusal(step, status="", reasons=()):
    """Short public codes only. Never output, arguments or exception text."""
    codes = [status, *reasons]
    codes = [
        c for c in codes if isinstance(c, str) and re.fullmatch("[a-z][a-z0-9_]{0,63}", c)
    ]
    return {"step": step, "reasons": list(dict.fromkeys(codes))}


def shell(host, cmd, data=None, timeout=25):
    check(host in (GATE, BACKUP), "blocked", "unknown_site")
    return sp.check_output(
        SSH + [host, "unset CPA_POOL_KEY;umask 077; " + cmd],
        input=data,
        stderr=sp.DEVNULL,
        timeout=timeout,
    )


def valid_pair(gate, backup, cfg):
    return (
        gate in (MAC, GATE, BACKUP)
        and backup in (GATE, BACKUP)
        and gate != backup
        and (
            gate != MAC
            or (
                cfg.get("authorityReceipt") is True
                and cfg.get("secondaryClose") is True
                and not cfg.get("holdPreparationReplies")
            )
        )
    )


class Sites:
    def __init__(self, run, policy):
        check(re.fullmatch("[a-f0-9]{10}", run), "blocked", "run_invalid")
        self.name = (
            ".fleet-rc45-" if policy.get("secondaryClose") else ".fleet-rc44-"
        ) + run
        if policy.get("authorityReceipt"):
            self.name = ".fleet-rc49-" + run
        self.policy = policy
        self.gate, self.backup = (
            policy.get("authority", GATE),
            policy.get("reserve", BACKUP),
        )
        check(valid_pair(self.gate, self.backup, policy), "blocked", "policy_invalid")
        self.mac = MacAuthority(self.name) if self.gate == MAC else None

    def inside(self, cmd):
        return "cd " + self.name + " && " + cmd

    def read(self, host, name, seconds=1):
        assert name in (
            "port",
            "lookup-port",
            "admitted",
            "endpoint",
            "outcome",
            "finished",
            "closure",
            "audit",
            "settled",
        )
        check(host in (self.gate, self.backup), "blocked", "unknown_site")
        if host == MAC:
            return self.mac.read(name, seconds)
        data = shell(
            host,
            self.inside(
                f"for i in $(seq 1 {seconds}); do "
                f"if test -f {name}; then cat {name}; exit; fi; "
                f"systemctl --user is-active --quiet {self.name[1:]}.service || break; "
                "sleep 1; done; echo null"
            ),
            timeout=seconds + 15,
        )
        return json.loads(data)

    def start(self, host, cfg):
        check(host in (self.gate, self.backup), "blocked", "unknown_site")
        files = {
            f.name: f.read_text()
            for f in (
                HERE / "node.py",
                HERE / "mailbox42.py",
                HERE / "reserve.py",
                PACKAGE / "adapters/anthropic/fleet_anthropic/receipt.py",
            )
        }
        files["authority.py"] = (
            PACKAGE / "adapters/authority/fleet-authority"
        ).read_text()
        if host == self.gate and cfg.get("authorityReceipt"):
            files["supervise-authority"] = ""
            files["lookup-address"] = json.dumps(cfg["address"])
            if cfg.get("cancelOrphan"):
                files["withdrawal"] = ""
        if host == self.backup and cfg["cloud"]:
            files["supervise"] = ""
            if cfg.get("secondaryClose"):
                files["isolate"] = ""
                if cfg.get("authorityReceipt") and (
                    cfg.get("crashPrimary")
                    or cfg.get("lossScenario")
                    or cfg.get("dropReservationReply")
                    or cfg.get("orphanScenario")
                ):
                    files["fault-trace"] = ""
        files["binding"] = digest([self.name, host, cfg])
        identity = socket.gethostname() if host == MAC else host
        files["settings"] = json.dumps(dict(cfg, host=identity, gate=host == self.gate))
        if host == MAC:
            return self.mac.start(files)
        data = json.dumps(
            {
                "dir": self.name,
                "files": files,
                "admit": ADMIT,
                "holdReply": self.policy.get("holdPreparationReplies", False),
            }
        ).encode()
        shell(host, "python3 -IB -c " + shlex.quote(START), data)

    def confirm_unit(self, host, cfg):
        # The private, run-specific directory and live unit must both survive.
        check(host in (self.gate, self.backup), "blocked", "unknown_site")
        result = (
            self.mac.binding()
            if host == MAC
            else shell(
                host,
                self.inside(
                    f"systemctl --user is-active --quiet {self.name[1:]}.service"
                    " && test ! -e exited && test ! -e audit && test ! -e aborted"
                    " && test -f binding && test ! -L binding && cat binding || true"
                ),
            )
        )
        check(
            hmac.compare_digest(result, digest([self.name, host, cfg]).encode()),
            "uncertain",
            "unit_unconfirmed",
        )

    def stage(self, checkpoint=None, *, resume=False):
        cfg = {
            "source": secrets.token_hex(32),
            "reserve": secrets.token_hex(32),
            "cloud": True,
            "linuxSha256": self.policy["linux"]["sha256"],
            "authorityReceipt": self.policy.get("authorityReceipt", False),
            "secondaryClose": self.policy.get("secondaryClose", False),
            "crashBeforeReply": self.policy.get("crashBeforeReply", False),
            "crashAuthority": self.policy.get("crashAuthority", False),
            "cutOnDelivery": self.policy.get("cutOnDelivery", False),
            "recoverStop": self.policy.get("recoverStop", False),
            "cutBeforeDelivery": self.policy.get("cutBeforeDelivery", False),
            "loseDeliveryNotice": self.policy.get("loseDeliveryNotice", False),
            "crashPrimary": self.policy.get("crashPrimary", False),
            "crashAfterClose": self.policy.get("crashAfterClose", False),
            "dropFirstClose": self.policy.get("dropFirstClose", False),
        }
        if self.policy.get("lossScenario"):
            cfg["lossScenario"] = self.policy["lossScenario"]
        if self.policy.get("onReservationLoss"):
            cfg["onReservationLoss"] = self.policy["onReservationLoss"]
            cfg["dropReservationReply"] = self.policy.get("dropReservationReply", False)
        if self.policy.get("cancelOrphan"):
            # Can only fence this generation. It neither reserves nor consumes.
            cfg.update(cancelOrphan=True, withdraw=secrets.token_hex(32))
            if self.policy.get("orphanScenario"):
                cfg["orphanScenario"] = self.policy["orphanScenario"]
        for key, host in [("address", self.gate), ("client", self.backup)]:
            ip = (
                self.mac.address()
                if host == MAC
                else shell(host, "tailscale ip -4").decode().strip()
            )
            check(
                re.fullmatch(r"100\.\d+\.\d+\.\d+", ip), "blocked", "tailnet_mismatch"
            )
            cfg[key] = ip
        check(cfg["client"] != cfg["address"], "blocked", "sites_not_separate")
        if cfg["authorityReceipt"]:
            cfg["lookupKey"] = secrets.token_hex(32)
        phase = None
        if resume:
            check(
                checkpoint is not None and checkpoint.is_file(),
                "uncertain",
                "staging_missing",
            )
            st = private_file(checkpoint).stat()
            check(
                st.st_nlink == 1 and not st.st_mode & 0o077,
                "blocked",
                "staging_insecure",
            )
            state = json.loads(checkpoint.read_bytes())
            check(
                isinstance(state, dict)
                and state.get("run") == self.name
                and state.get("phase") in (self.gate, self.backup)
                and isinstance(state.get("config"), dict),
                "uncertain",
                "staging_mismatch",
            )
            phase = state["phase"]
            saved = state["config"]
            for key in ("source", "reserve", "lookupKey") + (
                ("withdraw",) if cfg.get("cancelOrphan") else ()
            ):
                value = saved.get(key)
                check(
                    isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value),
                    "uncertain",
                    "staging_mismatch",
                )
                cfg[key] = value
            check(saved == cfg, "uncertain", "staging_mismatch")
            self.confirm_unit(self.gate, cfg)
        else:
            if checkpoint is not None:
                check(not os.path.lexists(checkpoint), "blocked", "staging_exists")
                save(checkpoint, {"run": self.name, "phase": self.gate, "config": cfg})
            self.start(self.gate, cfg)
        gate_cfg = cfg.copy()
        # Queue delay must not consume the supervised tunnel's startup window.
        if cfg["authorityReceipt"]:
            check(
                self.read(self.gate, "admitted", 480) is True,
                "blocked",
                "authority_unavailable",
            )
        cfg["port"] = self.read(
            self.gate, "port", 390 if cfg["authorityReceipt"] else 480
        )
        check(cfg["port"], "blocked", "authority_unavailable")
        if cfg["authorityReceipt"]:
            cfg["lookupPort"] = self.read(self.gate, "lookup-port")
            check(cfg["lookupPort"], "blocked", "lookup_unavailable")
        if phase == self.backup:
            self.confirm_unit(self.backup, cfg)
        else:
            if checkpoint is not None:
                save(
                    checkpoint,
                    {"run": self.name, "phase": self.backup, "config": gate_cfg},
                )
            self.start(self.backup, cfg)
        ep = self.read(self.backup, "endpoint", 390)
        check(
            ep and re.fullmatch(r"https://[a-z0-9-]+\.trycloudflare\.com", ep["url"]),
            "blocked",
            "transport_unavailable",
        )
        if cfg["secondaryClose"]:
            second = self.read(self.gate, "endpoint", 390)
            check(
                second
                and re.fullmatch(
                    r"https://[a-z0-9-]+\.trycloudflare\.com", second["url"]
                )
                and second["url"] != ep["url"],
                "blocked",
                "secondary_unavailable",
            )
            if checkpoint is not None:
                self.confirm_unit(self.gate, gate_cfg)
                self.confirm_unit(self.backup, cfg)
                save(
                    checkpoint.parent / "routes.digest", digest([self.name, ep, second])
                )
            return [ep["url"], second["url"]]
        return ep["url"]

    def exchange(self, op):
        return self.inside("python3 -IB -c " + shlex.quote(LINK) + " " + op)

    def ready(self):
        try:
            return json.loads(shell(self.backup, self.exchange("check"))) is True
        except (ValueError, OSError, sp.SubprocessError):
            return False

    def withdraw(self, job):
        """Only before the interconnect starts. Afterwards its loss has the same effect."""
        try:
            data = json.dumps(job).encode() + b"\n"
            return json.loads(shell(self.backup, self.exchange("withdraw"), data)) is True
        except (ValueError, OSError, sp.SubprocessError):
            return False

    def cleanup(self):
        src = """import pathlib,subprocess,shutil,os,sys
root=pathlib.Path.home()/sys.argv[1]
if not root.exists() and not root.is_symlink():sys.exit(0)
assert root.resolve()==root and root.stat().st_uid==os.getuid() and root.stat().st_mode&0o077==0
assert 'exited' in (root/'events').read_text()
assert (root/sys.argv[2]).is_file() and not (root/'tickets.sqlite').exists()
assert subprocess.run(['systemctl','--user','is-active','--quiet',root.name[1:]+'.service']).returncode in (3,4)
shutil.rmtree(root)
assert not root.exists()"""
        primary = "outcome" if self.policy.get("secondaryClose") else "finished"
        targets = [(self.gate, "audit")]
        if not self.policy.get("authorityReceipt"):
            targets.insert(0, (self.backup, primary))
        for host, proof in targets:
            if host == MAC:
                self.mac.cleanup()
                continue
            shell(
                host,
                "python3 -IB -c " + shlex.quote(src) + " " + self.name + " " + proof,
            )

    def connect(self):
        self.p = sp.Popen(
            SSH + [self.backup, self.exchange("start")],
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            stderr=sp.DEVNULL,
        )
        return self.p

    def rpc(self, op, q):
        self.p.stdin.write(json.dumps([op, q]).encode() + b"\n")
        self.p.stdin.flush()
        check(
            select.select([self.p.stdout], [], [], 25)[0],
            "uncertain",
            "replica_timeout",
        )
        return json.loads(self.p.stdout.readline())


def dispatch(p, sites, job, work):
    """The source may spend a ticket. Only the promoted reader can complete it."""
    root = p.home
    bound = None
    spent = False
    cancelled = False
    consuming = False

    class Forward(socketserver.StreamRequestHandler):
        def handle(self):
            nonlocal bound, spent, cancelled, consuming
            action, raw = json.load(self.rfile)
            if action == "replica":
                result = sites.rpc("replica", raw)
                jobs = json.loads(raw).get("data", {}).get("jobs", {})
                if jobs:
                    assert set(jobs) == {job["requestId"]}
                    row = jobs[job["requestId"]]
                    ident = dict(job, receiptId=row["receiptId"])
                    assert all(row[k] == v for k, v in ident.items())
                    if bound is None:
                        assert row["reason"] == "submission_pending"
                        assert sites.rpc("bind", ident) is True
                        save(work / "bound", ident)
                        bound = ident
                    assert bound == ident
            else:
                q = json.loads(raw)
                assert action == "gate" and bound
                if q["action"] not in ("reserve", "consume"):
                    # Withhold the authority to complete on the origin. A local
                    # browser response cannot stand in for the VM's own proof.
                    return
                # An unanswered consume may have been committed. Never send another.
                assert not spent and not cancelled and not consuming
                consuming = q["action"] == "consume"
                if sites.policy.get("onReservationLoss") and q["action"] == "reserve":
                    assert not (work / "reservation").exists()
                    save(
                        work / "reservation",
                        reservation(bound, [q["key"], q["binding"]]),
                    )
                result = sites.rpc("gate", q)
                assert result["request"] == q
                if (
                    sites.policy.get("orphanScenario") == "source"
                    and result["decision"] == "reserved"
                ):
                    os.kill(os.getpid(), signal.SIGKILL)
                if result["decision"] == "cancelled":
                    assert (
                        q["action"] == "reserve"
                        and sites.policy.get("onReservationLoss") == "cancel"
                    )
                    cancelled = True
                if result["decision"] == "dispatch":
                    if sites.policy.get("authorityReceipt"):
                        assert not spent and q["action"] == "consume"
                        # Store the two public digests, never the consumable token.
                        save(
                            work / "admission",
                            {
                                "ticket": [q["key"], q["binding"]],
                                "identity": digest(bound),
                            },
                        )
                    spent = True
            self.wfile.write(json.dumps(result).encode())

    def install(name):
        f = root / name
        with f.open("x") as out:
            out.write(PROXY.replace("ACTION", repr(name)))
        f.chmod(0o700)
        return {"path": str(f), "sha256": sha(f)}

    path = root / ".config/fleet/policy.json"
    policy = json.loads(path.read_bytes())
    w = policy["workloads"]
    check(
        p.need("adapter", "digest", p.tool()) == w["compute"]["sha256"],
        "blocked",
        "adapter_changed",
    )
    w["authority"] = install("gate")
    pair = "rc43-" + p.run_id
    manager = {"id": "rc43", "failoverSeconds": 8}
    policy.update(
        manager=manager, replica=dict(id=pair, site="source", **install("replica"))
    )
    save(path, policy)
    remote = {
        "version": 1,
        "manager": manager,
        "replica": {"id": pair, "site": "reserve"},
        "workloads": {
            "targets": w["targets"],
            "receiptRecovery": {
                "sourceAdapter": w["compute"]["sha256"],
                "sourceAuthority": w["authority"],
            },
        },
    }
    reader = (PACKAGE / "adapters/anthropic/fleet_anthropic/receipt.py").read_text()
    binary = Path(sites.policy["linux"]["path"]).read_bytes()
    check(
        hashlib.sha256(binary).hexdigest() == sites.policy["linux"]["sha256"],
        "blocked",
        "linux_mismatch",
    )
    with (
        sites.connect() as proc,
        socketserver.UnixStreamServer(str(root / "relay.sock"), Forward) as server,
    ):
        if sites.policy.get("cancelOrphan"):
            check(sites.rpc("job", job) is True, "blocked", "withdrawal_unavailable")
        check(
            sites.rpc(
                "replica",
                {
                    "policy": remote,
                    "binary": base64.b64encode(zlib.compress(binary)).decode(),
                    "reader": reader,
                    "job": job["requestId"],
                },
            )
            == "installed",
            "blocked",
            "replica_install",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            check(
                p.need("replica", "seed")["revision"] == 1
                and sites.rpc("replica", "watch") == "watching",
                "blocked",
                "replica_unavailable",
            )
            env = {"HOME": str(root), "PATH": os.environ["PATH"]}
            with sp.Popen(
                [PACKAGE / "bin/fleet", "daemon", "--json", "start"],
                env=env,
                cwd=root,
                stdin=sp.DEVNULL,
                stdout=sp.DEVNULL,
                stderr=sp.DEVNULL,
            ) as daemon:
                try:
                    end = time.monotonic() + 15
                    while p.need("replica", "status")["epoch"] != 1:
                        check(time.monotonic() < end, "blocked", "leader_timeout")
                        time.sleep(0.15)
                    try:
                        reply, reasons = p.cli(
                            "run",
                            "--name",
                            p.name,
                            "--on",
                            "pilot",
                            "--request-id",
                            job["requestId"],
                            "--",
                            "git-roundtrip-v1",
                        )
                    except Halt as e:
                        save(work / "refusal", refusal("run", e.status, [e.reason]))
                        raise
                    if spent == cancelled:
                        # The next check hides why. Keep it before anything else fails.
                        reply = reply if isinstance(reply, dict) else {}
                        with contextlib.suppress(Halt, KeyError, TypeError, ValueError):
                            if p.stale():
                                # The CLI reports an ineligible machine only as `busy`.
                                reasons = [*reasons, "observation_expired"]
                        save(
                            work / "refusal",
                            refusal(
                                "run",
                                reply.get("status"),
                                [reply.get("reason"), *reasons],
                            ),
                        )
                    check(spent != cancelled, "uncertain", "dispatch_unconfirmed")
                finally:
                    # Fence the one-shot source before stopping it. A replicated
                    # clean release would ask the passive watcher to stay idle.
                    server.shutdown()
                    server.server_close()
                    proc.stdin.close()
                    daemon.terminate()
                    try:
                        daemon.wait(6)
                    except sp.TimeoutExpired:
                        daemon.kill()
        finally:
            server.shutdown()
            thread.join()
            proc.stdin.close()

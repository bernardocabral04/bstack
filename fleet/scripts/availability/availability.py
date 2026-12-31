#!/usr/bin/env python3
"""Independent observation of provider work. See docs/availability.md.

  preflight CONFIG                     read-only, prints the digest that start needs
  start CONFIG --confirm DIGEST        one trial per requestId, one per account
  status TRIAL                         read-only
  admit TRIAL PROVIDER IDENTITY        add a replacement generation to a running trial
  resume TRIAL                         same trial after this host rebooted
  stop TRIAL                           end early, keeps the evidence
  collect TRIAL --out NEW_DIR          journal and report, without keys
  cleanup TRIAL --collected SHA256     only after collecting the final journal
  baseline FILE                        read the RC30 24 h record, never mixed in
  diagnose [--channel FOLDER ...]      read-only, who has to do what before a day can start
  startup CHANNEL NAME N [--wait S]    is a launch really working: registration, validity and a signed job
  conclude OUT --channel FOLDER ...    collected evidence with the final cost and the closing

Everything runs on the observer host. Nothing here opens a provider session.
"""

import argparse
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import platform
import re
import shutil
import subprocess as sp
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True

import observer  # noqa: E402
import relay_operator  # noqa: E402
import relay_probe  # noqa: E402
import report  # noqa: E402
from guest import (  # noqa: E402
    IDENTITY, blob, canonical, content, derive, external, private, sealed, sign, write_new,
)

CODE = ("observer.py", "guest.py", "report.py")
STATE = Path.home() / ".local/state/fleet/availability"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
HEX = re.compile(r"[a-f0-9]{64}")
TRIAL = re.compile(r"[a-f0-9]{16}")
ADMISSION = Path.home() / ".agents/bin/agent-home"
PROVIDERS = ("anthropic", "openai")
# Nothing here can verify these without an account, so they are always listed.
DECLARED = {
    "account_ready": "Confirmar na conta do laboratório a sessão, o ambiente e a quota disponível para o lançamento",
    "network_allowed": "Autorizar os nomes HTTPS dos relés na lista de rede do ambiente",
    "process_after_turn": "Confirmar nas regras do fornecedor que o executor pode continuar depois do turno",
    "one_turn_approved": "Aprovar o envio único de launch.sh e o limite de despesa",
}
FIXES = {
    "linux_required": "Correr na máquina do observador, em Linux",
    "python_too_old": "Instalar Python 3.11 ou posterior",
    "linger_disabled": "Ativar a permanência de sessão com loginctl enable-linger",
    "clock_not_synchronized": "Sincronizar o relógio do computador",
    "admission_unavailable": "Instalar o Agent Home nesta máquina",
    "disk_low": "Libertar pelo menos 1 GiB",
    "resources": "Esperar que a máquina fique livre ou escolher outra",
    "channel_missing": "Preparar dois destinos HTTPS estáveis e escrever channel.json",
    "channel_invalid": "Corrigir channel.json ou correr init",
    "laboratory_channel": "Trocar o canal de laboratório por nomes HTTPS públicos",
    "relay_unreachable": "Repor o acesso SSH ou o serviço do relé",
    "public_resolver_required": "Fixar o DNS por HTTPS com channel --resolver para medir a entrada pública",
    "public_route_unproven": "Confirmar o DNS por HTTPS, o certificado público e a instância do relé",
    "public_name_unreachable": "Publicar /availability no nome HTTPS estável",
    "public_name_leads_elsewhere": "Encaminhar o nome para o relé que tem essa origem",
    "executor_differs": "Copiar guest.py e relay.py deste checkout para o destino e reiniciar o relé",
    "turns_over_budget": "Aprovar mais turnos ou usar uma geração já lançada",
}
# What a finished trial folder may contain. Anything else stops the cleanup.
KNOWN = {"manifest.json", "journal.jsonl", "done.json", "stop", "lock", "launched", "code",
         "identities", "observer.log"}  # fmt: skip


class Refused(Exception):
    """Nothing was changed."""


class Unconfirmed(Exception):
    """The trial exists and its launch may or may not have happened."""


def need(ok, reason):
    if not ok:
        raise Refused(reason)


def number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def keys(doc, required, reason):
    need(isinstance(doc, dict) and set(doc) == set(required), reason)


def private_json(path, reason):
    path = Path(path)
    need(path.is_absolute() and path.is_file(), reason)
    try:
        private(path)
        raw = path.read_bytes()
        return raw, json.loads(raw)
    except (PermissionError, ValueError):
        raise Refused(reason) from None


def identity(path):
    _, doc = private_json(path, "identity_invalid")
    keys(doc, {*IDENTITY, "key", "expiresAt"}, "identity_invalid")
    need(isinstance(doc["name"], str) and NAME.fullmatch(doc["name"]), "identity_invalid")
    need(type(doc["generation"]) is int and doc["generation"] > 0, "identity_invalid")
    need(all(isinstance(doc[k], str) and 0 < len(doc[k]) <= 200
             for k in ("externalId", "environmentId", "key")), "identity_invalid")  # fmt: skip
    need(HEX.fullmatch(doc["key"]), "identity_invalid")
    need(doc["expiresAt"] is None or number(doc["expiresAt"], 1, 1e11), "identity_invalid")
    return doc


def load(path):
    """Validate the whole configuration. Returns (config, digest, identities)."""
    raw, c = private_json(Path(path).absolute(), "config_not_private")
    need(not any((p / ".git").exists() for p in Path(path).resolve().parents), "config_in_checkout")
    day = c.get("mode") == "day"
    # A window is a real measurement of less than a day. It keeps the cadence of the day.
    window = c.get("mode") == "window"
    extra = set() if day else {"slots"} if window else {"slots", "period"}
    keys(c, {"version", "requestId", "mode", "objective", "providers"} | extra, "config_invalid")
    need(c["version"] == 1 and c["mode"] in ("day", "window", "rehearsal"), "config_invalid")
    need(isinstance(c["requestId"], str) and NAME.fullmatch(c["requestId"]), "config_invalid")
    if day:
        c.update(report.DAY)
    elif window:
        c["period"] = report.DAY["period"]
    need(type(c["slots"]) is int and 1 <= c["slots"] <= 1440, "config_invalid")
    need(number(c["period"], 0.2, 60), "config_invalid")
    o = c["objective"]
    keys(o, {"availability", "maxRecoverySeconds", "maxUnobservedSlots"}, "objective_invalid")
    need(number(o["availability"], 0.01, 1), "objective_invalid")
    need(number(o["maxRecoverySeconds"], 1, 86400), "objective_invalid")
    need(type(o["maxUnobservedSlots"]) is int and 0 <= o["maxUnobservedSlots"] <= c["slots"],
         "objective_invalid")  # fmt: skip
    need(isinstance(c["providers"], dict) and c["providers"], "providers_invalid")
    people = {}
    for name, p in c["providers"].items():
        need(name in PROVIDERS, "provider_unknown")
        keys(p, {"account", "probe", "timeout", "workers", "budget", "identities"}, "provider_invalid")
        # A reference chosen by the operator. An address or an ID does not belong here.
        need(isinstance(p["account"], str) and NAME.fullmatch(p["account"]), "account_invalid")
        keys(p["probe"], {"path", "args", "sha256"}, "probe_invalid")
        file = Path(p["probe"]["path"])
        need(file.is_absolute() and file.is_file() and os.access(file, os.X_OK), "probe_missing")
        need(not file.stat().st_mode & 0o022, "probe_writable")
        need(observer.sha(file) == p["probe"]["sha256"], "probe_mismatch")
        need(isinstance(p["probe"]["args"], list)
             and all(isinstance(a, str) for a in p["probe"]["args"]), "probe_invalid")  # fmt: skip
        need(number(p["timeout"], 0.1, c["period"] * 0.75), "timeout_invalid")
        need(type(p["workers"]) is int and 1 <= p["workers"] <= 100, "workers_invalid")
        keys(p["budget"], {"maxTurns", "maxCostCents"}, "budget_invalid")
        need(all(number(v, 0, 1e9) for v in p["budget"].values()), "budget_invalid")
        people[name] = [identity(f) for f in p["identities"]]
        need(len({i["name"] for i in people[name]}) == len(people[name]), "identity_repeated")
        need(len(people[name]) >= p["workers"], "identities_missing")
    everyone = [i for rows in people.values() for i in rows]
    for field in ("externalId", "environmentId", "key"):
        need(len({i[field] for i in everyone}) == len(everyone), "identity_reused")
    digest = hashlib.sha256(raw)
    for rows in people.values():
        for i in rows:
            digest.update(json.dumps(i, sort_keys=True).encode())
    for name in CODE:
        digest.update((HERE / name).read_bytes())
    return c, digest.hexdigest(), people


def trial_of(config):
    return hashlib.sha256(b"fleet availability " + config["requestId"].encode()).hexdigest()[:16]


def unit(trial):
    return f"fleet-availability-{trial}.service"


def unit_state(trial):
    if platform.system() != "Linux":
        return "unsupported"
    return sp.check_output(
        ["systemctl", "--user", "show", "-p", "ActiveState", "--value", unit(trial)],
        text=True,
        timeout=10,
    ).strip()


def held(root):
    """Is an observer alive on this trial? Independent of systemd."""
    with (root / "lock").open("a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True


def output(*args):
    with contextlib.suppress(OSError, sp.SubprocessError):
        return sp.check_output(args, text=True, stderr=sp.DEVNULL, timeout=10).strip()
    return ""


def host_blockers():
    if platform.system() != "Linux":
        return ["linux_required"]
    checks = {
        "python_too_old": sys.version_info >= (3, 11),
        "linger_disabled": output("loginctl", "show-user", str(os.getuid()), "-p", "Linger") == "Linger=yes",
        "clock_not_synchronized": output("timedatectl", "show", "-p", "NTPSynchronized") == "NTPSynchronized=yes",
        "admission_unavailable": ADMISSION.exists(),
        "disk_low": shutil.disk_usage(Path.home()).free > 1 << 30,
    }  # fmt: skip
    found = [k for k, ok in checks.items() if not ok]
    if checks["admission_unavailable"]:
        # Ask before creating anything. Somebody else's job may hold the only place.
        name = platform.node().split(".")[0]
        try:
            busy = json.loads(output(str(ADMISSION), "fleet", "inspect", name))["blockers"]
        except (ValueError, KeyError):
            busy = ["unknown"]
        found += [f"resources:{b}" for b in busy]
    return found


def preflight(path, state):
    config, digest, people = load(path)
    trial = trial_of(config)
    blockers, warnings = host_blockers(), []
    length = config["slots"] * config["period"]
    laboratory = {}
    for name, p in config["providers"].items():
        try:
            reply, problem = observer.call(p["probe"], {"version": 1, "action": "describe"}, 15)
        except OSError:
            reply, problem = None, "probe_failed"
        effects = (reply or {}).get("effects")
        if problem or reply.get("provider") != name or not isinstance(effects, dict):
            blockers.append(f"{name}:{problem or 'probe_mismatch'}")
        elif effects.get("createsSessions") is not False or effects.get("schedules") is not False:
            blockers.append(f"{name}:probe_has_effects")
        elif not number(effects.get("turnsPerSlot"), 0, 100):
            blockers.append(f"{name}:turns_unknown")
        elif effects["turnsPerSlot"] * config["slots"] > p["budget"]["maxTurns"]:
            blockers.append(f"{name}:turns_over_budget")
        elif not number(effects.get("turnsCommitted", 0), 0, p["budget"]["maxTurns"]):
            # Launches already reserved, including the ones without news.
            blockers.append(f"{name}:turns_over_budget")
        laboratory[name] = (reply or {}).get("laboratory")
        if laboratory[name] not in (None, True, False):
            blockers.append(f"{name}:probe_mismatch")
        elif laboratory[name] and config["mode"] != "rehearsal":
            blockers.append(f"{name}:laboratory_channel")
        claim = state / "claims" / f"{name}-{p['account']}.json"
        if claim.exists() and json.loads(claim.read_bytes())["trial"] != trial:
            blockers.append(f"{name}:account_in_use")
        for i in people[name]:
            left = None if i["expiresAt"] is None else i["expiresAt"] - time.time()
            if left is None:
                warnings.append(f"{name}:{i['name']}:expiry_unknown")
            elif left <= 0:
                blockers.append(f"{name}:{i['name']}:expired")
            elif left < length:
                warnings.append(f"{name}:{i['name']}:expires_before_end")
        if config["objective"]["maxRecoverySeconds"] < 2 * config["period"] + p["timeout"]:
            warnings.append(f"{name}:recovery_below_resolution")
    if (state / trial).exists():
        blockers.append("trial_exists")
    if (state / "finished" / f"{trial}.json").exists():
        blockers.append("trial_finished")
    return {
        "ready": not blockers,
        "blockers": blockers,
        "warnings": warnings,
        "trial": trial,
        "digest": digest,
        "mode": config["mode"],
        "seconds": length,
        "laboratory": laboratory,
        # Whether work arrives is only known once a slot has been answered.
        "workProven": False,
    }


@contextlib.contextmanager
def locked(state):
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(state)
    with (state / "control.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def prepare(config, digest, people, state, laboratory=None):
    """Create the trial folder in one rename, then claim the accounts."""
    trial = trial_of(config)
    root = state / trial
    staging = Path(tempfile.mkdtemp(dir=state, prefix=".preparing-"))
    try:
        (staging / "code").mkdir()
        for name in CODE:
            shutil.copyfile(HERE / name, staging / "code" / name)
        for name, rows in people.items():
            folder = staging / "identities" / name
            folder.mkdir(parents=True)
            for i in rows:
                write_new(folder / f"{i['name']}-g{i['generation']}.json", i)
        providers = {
            n: {**{k: v for k, v in p.items() if k != "identities"}, "laboratory": (laboratory or {}).get(n)}
            for n, p in config["providers"].items()
        }
        write_new(
            staging / "manifest.json",
            {
                **{k: config[k] for k in ("version", "requestId", "mode", "slots", "period", "objective")},
                "trial": trial,
                "digest": digest,
                "createdAt": time.time(),
                "providers": providers,
                "code": {n: observer.sha(staging / "code" / n) for n in CODE},
            },
        )
        (staging / "lock").touch()
        staging.rename(root)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return root


def claim(root, state, manifest):
    (state / "claims").mkdir(mode=0o700, exist_ok=True)
    for name, p in manifest["providers"].items():
        file = state / "claims" / f"{name}-{p['account']}.json"
        with contextlib.suppress(FileExistsError):
            write_new(file, {"trial": manifest["trial"], "at": time.time()})
        need(json.loads(file.read_bytes())["trial"] == manifest["trial"], f"{name}:account_in_use")


def launch(root, manifest):
    """One transient unit per trial. systemd refuses a second one with the same name."""
    limit = int(manifest["slots"] * manifest["period"] + 900)
    command = [
        "systemd-run", "--user", "--collect", "--quiet", "--unit=" + unit(manifest["trial"]),
        "--working-directory=" + str(root),
        "-p", "Restart=on-failure", "-p", "RestartSec=5",
        "-p", "StartLimitIntervalSec=600", "-p", "StartLimitBurst=5",
        "-p", f"RuntimeMaxSec={limit}", "-p", "CPUQuota=25%", "-p", "MemoryMax=512M",
        "-p", "UMask=0077", "-p", f"StandardError=append:{root}/observer.log",
        "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "HOME=" + str(Path.home()), "LANG=C.UTF-8",
        "/usr/bin/python3", "-B", str(root / "code/observer.py"), str(root),
    ]  # fmt: skip
    try:
        sp.run([ADMISSION, "fleet", "run", "--suite", "--", *command], stdout=sp.DEVNULL, check=True)
    except (sp.SubprocessError, OSError):
        raise Unconfirmed(manifest["trial"]) from None
    (root / "launched").touch()


def start(path, confirm, state):
    with locked(state):
        config, digest, people = load(path)
        trial = trial_of(config)
        root = state / trial
        need(not (state / "finished" / f"{trial}.json").exists(), "trial_finished")
        if root.exists():
            manifest = json.loads((root / "manifest.json").read_bytes())
            need(manifest["digest"] == digest, "request_id_reused")
            return {**status(trial, state), "launchedNow": False}
        need(confirm == digest, "digest_mismatch")
        check = preflight(path, state)
        need(check["ready"], ",".join(check["blockers"]))
        need(unit_state(trial) == "inactive", "unit_exists")
        root = prepare(config, digest, people, state, check["laboratory"])
        manifest = json.loads((root / "manifest.json").read_bytes())
        claim(root, state, manifest)
        launch(root, manifest)
        return {**status(trial, state), "launchedNow": True}


def find(trial, state):
    need(TRIAL.fullmatch(trial), "trial_invalid")
    root = state / trial
    need(root.is_dir() and not root.is_symlink(), "trial_missing")
    private(root)
    return root, json.loads((root / "manifest.json").read_bytes())


def journal(root):
    file = root / "journal.jsonl"
    return file.read_bytes() if file.exists() else b""


def status(trial, state):
    finished = state / "finished" / f"{trial}.json"
    if TRIAL.fullmatch(trial) and finished.exists() and not (state / trial).exists():
        return {"trial": trial, "present": False, **json.loads(finished.read_bytes())}
    root, manifest = find(trial, state)
    raw = journal(root)
    rows = report.parse(raw)
    r = report.build(manifest, raw)
    alive, done = held(root), (root / "done.json").exists()
    age = round(time.time() - rows[-1]["at"], 1) if rows else None
    if done:
        following = "collect"
    elif alive:
        stuck = age is not None and age > 3 * manifest["period"]
        following = "inspect" if stuck else "wait"
    elif unit_state(trial) in ("active", "activating"):
        following = "wait"
    else:
        # Launch lost, host rebooted or observer dead. The slots keep passing.
        following = "resume"
    return {
        "trial": trial,
        "present": True,
        "unit": unit_state(trial),
        "observing": alive,
        "status": r["status"],
        "lastRecordAge": age,
        "next": following,
        "duration": r["duration"],
        "observer": r["observer"],
        "providers": {
            n: {
                "slots": p["slots"],
                "causes": p["causes"],
                "availability": p["availability"],
                "coverage": p["coverage"],
                "http": p["http"],
                "violations": p["violations"],
            }
            for n, p in r["providers"].items()
        },
    }


def admit(trial, name, path, state):
    with locked(state):
        root, _ = find(trial, state)
        need(not (root / "done.json").exists(), "trial_done")
        folder = root / "identities" / name
        need(NAME.fullmatch(name) and folder.is_dir(), "provider_unknown")
        new = identity(Path(path).absolute())
        for file in (root / "identities").glob("*/*.json"):
            old = json.loads(file.read_bytes())
            same = file.parent == folder and old["name"] == new["name"]
            if same and old == new:
                return {"trial": trial, "admitted": True, "changed": False}
            need(not same or new["generation"] > old["generation"], "generation_not_newer")
            need(all(old[k] != new[k] for k in ("externalId", "environmentId", "key")), "identity_reused")
        write_new(folder / f"{new['name']}-g{new['generation']}.json", new)
        return {"trial": trial, "admitted": True, "changed": True}


def resume(trial, state):
    with locked(state):
        root, manifest = find(trial, state)
        need(not (root / "done.json").exists(), "trial_done")
        if held(root) or unit_state(trial) != "inactive":
            return {**status(trial, state), "launchedNow": False}
        claim(root, state, manifest)
        launch(root, manifest)
        return {**status(trial, state), "launchedNow": True}


def stop(trial, state):
    with locked(state):
        root, _ = find(trial, state)
        (root / "stop").touch()
        if not held(root) and unit_state(trial) in ("inactive", "unsupported"):
            # Nobody is left to act on the request, so record the end here.
            if not (root / "done.json").exists():
                observer.Observer(root).run()
        return {"trial": trial, "stopRequested": True, "done": (root / "done.json").exists()}


def collect(trial, out, state):
    root, manifest = find(trial, state)
    raw = journal(root)
    raw = raw[: raw.rfind(b"\n") + 1]
    out = Path(out).absolute()
    need(not any((p / ".git").exists() for p in out.parents), "output_in_checkout")
    result = report.build(manifest, raw)
    try:
        out.mkdir(mode=0o700)
    except FileExistsError:
        raise Refused("output_exists") from None
    (out / "journal.jsonl").write_bytes(raw)
    for name, doc in (("report.json", result), ("manifest.json", manifest)):
        (out / name).write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    return {
        "trial": trial,
        "out": str(out),
        "final": (root / "done.json").exists(),
        "journalSha256": result["journalSha256"],
    }


def cleanup(trial, collected, state):
    with locked(state):
        (state / "finished").mkdir(mode=0o700, exist_ok=True)
        finished = state / "finished" / f"{trial}.json"
        if TRIAL.fullmatch(trial) and finished.exists():
            need(json.loads(finished.read_bytes())["journal"] == collected, "not_collected")
        else:
            root, manifest = find(trial, state)
            need((root / "done.json").exists(), "trial_not_done")
            done = json.loads((root / "done.json").read_bytes())
            need(done["journal"] == collected == observer.sha(root / "journal.jsonl"), "not_collected")
        root = state / trial
        if root.exists():
            need(unit_state(trial) in ("inactive", "unsupported") and not held(root), "still_running")
            need({p.name for p in root.iterdir()} <= KNOWN, "unexpected_file")
            need(not any(p.is_symlink() for p in root.rglob("*")), "unexpected_file")
            if not finished.exists():
                # Survives the folder, so the same request can never be launched again.
                # The exported JSON can have different whitespace. Keep the
                # same canonical manifest digest the offline reader verifies.
                write_new(finished, {**done, "requestId": manifest["requestId"], "at": time.time(),
                                     "manifestSha256": hashlib.sha256(canonical(manifest)).hexdigest()})
            shutil.rmtree(root)
        for file in (state / "claims").glob("*.json"):
            if json.loads(file.read_bytes())["trial"] == trial:
                file.unlink()
        return {"trial": trial, "present": root.exists(), "unit": unit_state(trial)}


def route_problem(op, origin, seen):
    """Distinguish a working private route from a verified public one. No enrolment or ticket."""
    issue = op.front(origin, seen)
    if issue:
        return issue
    if "resolver" in op.c:
        outside = relay_probe.look_from_outside(origin, op.c["resolver"], 15)
        if not outside or outside != seen["instance"]:
            return "public_route_unproven"
    elif origin.endswith(".ts.net"):
        return "public_resolver_required"
    return None


def diagnose(channels):
    """Works before any configuration exists. Starts nothing and spends nothing."""
    found = [{"who": "observer", "blocker": b, "action": FIXES[b.split(":")[0]]} for b in host_blockers()]
    folders, seen = {}, {}
    for folder in channels:
        try:
            op = relay_operator.Operator(folder)
        except (Refused, relay_operator.Refused, OSError, ValueError, KeyError, TypeError):
            found.append({"who": "operator", "blocker": "channel_invalid", "action": FIXES["channel_invalid"]})
            continue
        need(op.c["provider"] not in folders, "channel_repeated")
        folders[op.c["provider"]] = op
    for name in PROVIDERS:
        blockers, op = [], folders.get(name)
        if op is None:
            blockers.append("channel_missing")
        else:
            if op.c["laboratory"]:
                blockers.append("laboratory_channel")
            now = op.status()
            seen[name] = {k: now[k] for k in ("launches", "turns", "launchesLeft")}
            fronts = op.everywhere("status", {})
            blockers += [p for o, r in fronts.items() if (p := route_problem(op, o, r))]
            if not now["launches"] and not now["launchesLeft"]:
                blockers.append("turns_over_budget")
        found += [{"who": "operator", "provider": name, "blocker": b, "action": FIXES[b]} for b in blockers]
    return {
        "canStart": False if found else None,  # preflight decides, with the identities of the day
        "blockers": found,
        "confirmInAccount": DECLARED,
        "channels": seen,
        "slotsPerProvider": report.DAY["slots"],
    }


# Start of one launch. Never contacts a provider, never sends a launch again, never closes one.

SETTLE = 120  # the executor registers after leaving the turn: three tries of 20 s and their pauses, doubled
PAUSE = 10  # between two readings
WORK = 45  # a VM refused before `open` may pause for 15 s and then holds a poll for 20 s
ATTEMPTS = 4  # challenges without an answer before giving the terminal back
MARGIN = 60  # the authorization ends before the limit that the VM enforces alone
FRESH = 600  # how long a proof of the start may be used to create a window
ENDED = ("completed", "failed", "stopped")
OVER = ("closing", "closed", "revoked")
# This relay will not accept a first registration any more, however long we wait.
SHUT = ("ticket_expired", "opened_without_registration", "generation_missing")


class Verdict(Exception):
    """The answer of one reading. `final` means that waiting cannot change it."""

    def __init__(self, state, reason=None, final=True):
        super().__init__(reason)
        self.state, self.reason, self.final = state, reason, final


def relay_view(reply, origin, ident):
    """One word for what a relay says about a generation. None of it is proof."""
    try:
        if reply is None:
            return "unreachable"
        if reply["origin"] != origin:
            return "relay_mismatch"
        row = next((g for g in reply["generations"] if all(g[k] == ident[k] for k in ident)), None)
        if row is None:
            return "generation_missing"
        if row["state"] in OVER:
            return row["state"]
        if row["stopAnswered"]:
            return "closed"
        if row["enrolled"]:
            # `expired` can still be the end of the ticket here. The registration arrived before it.
            return "open" if row["state"] == "open" else "enrolled"
        return {"expected": "expected", "open": "opened_without_registration"}.get(row["state"], "ticket_expired")
    except (KeyError, TypeError):
        return "unreachable"


def registered(doc, proof, ident, provider):
    """The seal needs the proof of the launch command. A relay only ever saw its digest."""
    try:
        me = doc["identity"]
        named = (me["externalId"] == external(provider, derive(proof, "ticket")) if provider == "openai"
                 else re.fullmatch("ant-[a-f0-9]{32}", me["externalId"]))  # fmt: skip
        return bool(sealed(proof, "enrolment", doc) and set(me) == set(IDENTITY) and named
                    and all(me[k] == ident[k] for k in ident))  # fmt: skip
    except (KeyError, TypeError):
        return False


def worked(receipt, me, job):
    try:
        raw = content(job["trial"], job["index"], job["challenge"], me["name"], me["generation"])
        return bool(set(receipt) == observer.RECEIPT and receipt["version"] == 1
                    and hmac.compare_digest(sign(me["key"], receipt), receipt["mac"])
                    and all(receipt[k] == me[k] for k in IDENTITY)
                    and all(receipt[k] == job[k] for k in job) and receipt["result"] == blob(raw))  # fmt: skip
    except (KeyError, TypeError, ValueError):
        return False


def challenge(op, path, me):
    """One new challenge through every relay. The VM runs the fixed Git job once. Costs no turn."""
    mine = {k: me[k] for k in IDENTITY}
    trial = hashlib.sha256(b"fleet startup " + canonical(mine)).hexdigest()[:16]
    index = len(list(path.glob("startup-work-*.json")))
    while True:
        job = {"trial": trial, "index": index, "challenge": os.urandom(16).hex()}
        try:
            write_new(path / f"startup-work-{index:05d}.json", {**job, "at": time.time()})
            break
        except FileExistsError:  # another reading at the same time
            index += 1

    def ask(argv):
        try:
            return relay_operator.call(argv, "ask", {**job, "workers": [mine], "lookup": [], "deadline": WORK}, WORK + 15)
        except (relay_operator.Lost, relay_operator.Refused):
            return {}

    with ThreadPoolExecutor(max_workers=len(op.c["relays"])) as pool:
        replies = list(pool.map(ask, op.c["relays"].values()))
    good, notes = [], set()
    for reply in replies:
        receipts, said = reply.get("receipts"), reply.get("notes")
        good.append({r["mac"] for r in receipts if worked(r, me, job)} if isinstance(receipts, list) else set())
        notes |= {n for n in said if isinstance(n, str)} if isinstance(said, list) else set()
    return good, notes


def read_startup(op, path, ident, minimum, turn, seen):
    """Fill `seen` and return the identity that proved work, or raise the failure verdict."""
    _, record = private_json(path / "launch.json", "launch_missing")
    need(isinstance(record, dict) and all(record.get(k) == ident[k] for k in ident)
         and isinstance(record.get("proof"), str) and HEX.fullmatch(record["proof"])
         and number(record.get("at"), 1, 1e11) and number(record.get("hours"), 0, relay_operator.LIFE / 3600),
         "launch_invalid")  # fmt: skip
    proof, provider = record["proof"], op.c["provider"]
    seen["turn"] = turn()
    if relay_operator.settled(path):
        raise Verdict("failed", "generation_already_settled")

    views = {o: relay_view(r, o, ident) for o, r in op.everywhere("status", {}).items()}

    def show():
        seen["registration"]["relays"] = {f"relay-{i}": v for i, v in enumerate(views.values(), 1)}

    show()
    if "relay_mismatch" in views.values():
        raise Verdict("failed", "relay_mismatch")
    known = set(views.values()) - {"unreachable"}
    if known & set(OVER):
        raise Verdict("failed", "generation_closed" if known <= set(OVER) else "relays_diverge")

    # Registration, from the sealed document and not from the word of a relay
    here = [o for o, v in views.items() if v in ("enrolled", "open")]
    papers = {}
    if here:
        for o, r in op.everywhere("enrolment", ident).items():
            if o in here and r is None:
                views[o] = "unreachable"
            elif o in here:
                papers[o] = r.get("enrolment")
        show()
    if not all(registered(p, proof, ident, provider) for p in papers.values()):
        raise Verdict("failed", "registration_invalid")
    seen["registration"]["authenticated"] = len(papers)
    found = list(papers.values())
    if any(p != found[0] for p in found):
        raise Verdict("failed", "registration_conflict")
    file = path / "identity.json"
    me = identity(file) if file.exists() else None
    if me and found and any(me[k] != found[0]["identity"][k] for k in IDENTITY):
        raise Verdict("failed", "identity_diverged")

    # Validity. The clock of the VM started after `at`, so this never promises too much.
    def validity(me):
        end = record["at"] + record["hours"] * 3600 - MARGIN
        if me:
            end = min(end, me["expiresAt"] or 0)
        left = end - time.time()
        word = "expired" if left <= 0 else "short" if left < minimum else "valid"
        seen["validity"] = {"state": word, "secondsLeft": max(0, int(left))}
        if word != "valid":
            raise Verdict("failed", "generation_expired" if left <= 0 else "validity_too_short")
        return left

    left = validity(me)
    missing = [v for v in views.values() if v not in ("enrolled", "open")]
    if missing and papers:
        # Something is alive there. Say what is missing and leave it alone.
        seen["warnings"].append("executor_registered_on_one_side")
        if any(v in SHUT for v in missing):
            raise Verdict("failed", "registration_incomplete")
        raise Verdict("pending", "relay_unreachable" if "unreachable" in missing else "registration_partial", False)
    if missing:
        if all(v in SHUT for v in missing):
            raise Verdict("failed", "never_registered")
        if seen["turn"]["state"] == "unsent":
            raise Verdict("failed", "turn_not_submitted")
        if "unreachable" in missing:
            raise Verdict("pending", "relay_unreachable", False)
        if seen["turn"]["state"] == "waiting":
            raise Verdict("failed", "turn_waits_for_a_person", False)
        if seen["turn"]["state"] in ENDED and seen["turn"]["endedAgo"] >= SETTLE:
            # RC63. Not proof that nothing runs: while a ticket lives, a later reading may differ.
            raise Verdict("failed", "turn_ended_without_registration", False)
        raise Verdict("pending", "registration_awaited", False)

    # Only now. A relay opened before its registration would refuse that registration for good.
    if me is None or set(views.values()) != {"open"}:
        try:
            got = op.enrolled(ident["name"], str(ident["generation"]), left / 3600)
        except relay_operator.Refused as exc:
            reason = "registration_invalid" if str(exc).startswith("enrolment_") else "relays_diverge"
            raise Verdict("failed", reason) from None
        if got["uncertain"]:
            raise Verdict("pending", "relay_unreachable", False)
        if set(got["relays"].values()) != {"open"}:
            raise Verdict("failed", "relays_diverge")
        views.update(dict.fromkeys(views, "open"))
        show()
        me = identity(file)

    good, notes = challenge(op, path, me)
    macs = set().union(*good)
    seen["work"] = {"state": "conflict" if len(macs) > 1 else "proven" if macs else "unproven",
                    "relays": sum(map(bool, good))}  # fmt: skip
    if len(macs) > 1:
        raise Verdict("failed", "work_conflict")
    if not macs:
        if notes & {"identity_mismatch", "invalid"}:
            raise Verdict("failed", "work_refused")
        raise Verdict("pending", "work_unproven", False)
    if not all(good):
        seen["warnings"].append("work_seen_through_one_relay")
    validity(me)
    if seen["turn"]["state"] not in ("completed", "running", "unknown"):
        seen["warnings"].append("turn_not_completed")  # the work speaks for itself
    return me  # Only this identity answered the challenge.


def unknown_turn():
    return {"state": "unknown", "commandOutput": False, "endedAgo": None}


def startup(folder, name, number, wait=0, minimum=0, turn=unknown_turn):
    """Is this launch working? `turn` is what the client of the launcher saw, and is never enough.

    Repeatable at any time. It opens the channel once both sides registered and spends no turn.
    The last reading rules: it leaves startup.json beside the launch only when everything was proven.
    """
    need(0 <= wait <= relay_operator.ENROLL and 0 <= minimum <= relay_operator.LIFE, "request_invalid")
    op = relay_operator.Operator(folder)
    need(len(op.c["relays"]) >= 2, "two_relays_required")
    path, ident = op.launch(name, number)
    need((path / "launch.json").is_file(), "launch_missing")
    file = path / "startup.json"
    # An interrupted or refused refresh must not leave the previous result usable.
    private(path)
    file.unlink(missing_ok=True)
    binding = startup_binding(path)
    began, unanswered = time.monotonic(), 0
    while True:
        seen = {"turn": unknown_turn(), "registration": {"authenticated": 0, "required": len(op.c["relays"]), "relays": {}},
                "validity": {"state": "unknown", "secondsLeft": None}, "work": {"state": "not_checked", "relays": 0},
                "warnings": []}  # fmt: skip
        try:
            proven = read_startup(op, path, ident, minimum, turn, seen)
            verdict = Verdict("operational")
        except Verdict as v:
            verdict = v
        except relay_operator.Refused:
            raise Refused("relay_refused") from None  # its own words come from another computer
        except (OSError, ValueError, KeyError, TypeError, AttributeError, sp.SubprocessError):
            raise Refused("invalid_local_state") from None  # the text could hold paths or identifiers
        unanswered += verdict.reason == "work_unproven"
        rest = wait - (time.monotonic() - began)
        if verdict.state != "pending" or rest <= 0 or unanswered >= ATTEMPTS:
            break
        time.sleep(min(PAUSE, rest))
    if verdict.state == "operational":
        need(binding == startup_binding(path), "startup_binding_changed")
        need(identity(path / "identity.json") == proven, "identity_diverged")
        need(not relay_operator.settled(path), "generation_already_settled")
        write_new(file, {"version": 1, "identity": startup_mark(proven, binding), "checkedAt": time.time()})
    return {
        "state": verdict.state, "reason": verdict.reason, "final": verdict.final, "canSend": False,
        "laboratory": op.c["laboratory"], **seen, "waitedSeconds": round(time.monotonic() - began),
        "next": {"operational": "use_identity", "pending": "read_again"}.get(
            verdict.state, "reconcile" if verdict.final else "read_again_then_reconcile"),
    }  # fmt: skip


def startup_binding(path):
    """Keep the original relay commands, operator key and launch together through window creation."""
    folder = path.parents[1]
    need(path.is_absolute() and path.resolve() == path, "wrong_channel")
    pins = {str(f): observer.sha(private(f)) for f in (folder / "channel.json", folder / "key.pem", path / "launch.json")}
    return hashlib.sha256(json.dumps(pins, sort_keys=True).encode()).hexdigest()


def startup_mark(me, binding):
    return hashlib.sha256(b"fleet startup proof " + canonical([me, binding])).hexdigest()


def startup_age(path, me):
    """Seconds since the last reading proved this very identity, or nothing."""
    file = Path(path) / "startup.json"
    if not file.exists():
        return None
    _, doc = private_json(file, "startup_invalid")
    keys(doc, {"version", "identity", "checkedAt"}, "startup_invalid")
    now = time.time()
    need(not relay_operator.settled(path), "generation_already_settled")
    need(doc["version"] == 1 and doc["identity"] == startup_mark(me, startup_binding(path))
         and number(doc["checkedAt"], 1, now + 5),
         "startup_invalid")  # fmt: skip
    return max(0, now - doc["checkedAt"])


def conclude(out, channels):
    """The day, what it cost and how it ended. Reads the collected journal again, writes one new file."""
    out = Path(out).absolute()
    need(all((out / n).is_file() for n in ("journal.jsonl", "manifest.json")), "not_collected")
    manifest, raw = json.loads((out / "manifest.json").read_bytes()), (out / "journal.jsonl").read_bytes()
    result, rows = report.build(manifest, raw), report.parse(raw)
    need(result["status"] in ("completed", "stopped"), "trial_not_done")
    closings = {}
    for folder in channels:
        op = relay_operator.Operator(folder)
        name = op.c["provider"]
        need(name in manifest["providers"] and name not in closings, "channel_unexpected")
        # The probe of this trial was pinned to this channel file.
        need(observer.sha(op.folder / "channel.json") in manifest["providers"][name]["probe"]["args"], "channel_mismatch")
        closings[name] = op.closing()
        used = {(r["name"], r["generation"]) for r in rows if r["event"] == "identity" and r["provider"] == name}
        need(used <= {(r["name"], r["generation"]) for r in closings[name]["launches"]}, "launch_missing")
    doc = report.conclusion(result, manifest, closings)
    text = json.dumps(doc, indent=1, ensure_ascii=False) + "\n"
    # Costs may arrive days later. Every reading is kept.
    number = len(list(out.glob("conclusion-*.json"))) + 1
    file = out / f"conclusion-{number:04d}.json"
    with os.fdopen(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(text)
    return {**doc, "file": str(file)}


def main():
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state", type=Path, default=STATE, help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="action", required=True)
    for name, args in {
        "preflight": ["config"], "start": ["config", "--confirm"], "status": ["trial"],
        "admit": ["trial", "provider", "identity"], "resume": ["trial"], "stop": ["trial"],
        "collect": ["trial", "--out"], "cleanup": ["trial", "--collected"], "baseline": ["file"],
    }.items():  # fmt: skip
        p = sub.add_parser(name)
        for a in args:
            p.add_argument(a, **({"required": True} if a.startswith("--") else {}))
    sub.add_parser("diagnose").add_argument("--channel", action="append", default=[])
    p = sub.add_parser("startup")
    p.add_argument("channel")
    p.add_argument("name")
    p.add_argument("generation")
    p.add_argument("--wait", type=float, default=0, help="seconds to keep looking while the answer can still change")
    p.add_argument("--minimum", type=float, default=0, help="seconds of validity that the next step needs")
    p = sub.add_parser("conclude")
    p.add_argument("out")
    p.add_argument("--channel", action="append", required=True)
    o = ap.parse_args()
    state = o.state.absolute()
    actions = {
        "preflight": lambda: preflight(o.config, state),
        "start": lambda: start(o.config, o.confirm, state),
        "status": lambda: status(o.trial, state),
        "admit": lambda: admit(o.trial, o.provider, o.identity, state),
        "resume": lambda: resume(o.trial, state),
        "stop": lambda: stop(o.trial, state),
        "collect": lambda: collect(o.trial, o.out, state),
        "cleanup": lambda: cleanup(o.trial, o.collected, state),
        "baseline": lambda: report.baseline(Path(o.file).read_bytes()),
        "diagnose": lambda: diagnose(o.channel),
        "conclude": lambda: conclude(o.out, o.channel),
        "startup": lambda: startup(o.channel, o.name, o.generation, o.wait, o.minimum),
    }
    try:
        result = actions[o.action]()
    except (Refused, relay_operator.Refused) as exc:
        print(json.dumps({"error": str(exc)}))
        raise SystemExit(3) from None
    except Unconfirmed as exc:
        print(json.dumps({"error": "launch_unconfirmed", "trial": str(exc), "next": "status"}))
        raise SystemExit(5) from None
    print(json.dumps(result, indent=1, ensure_ascii=False))
    if o.action == "preflight" and not result["ready"] or o.action == "diagnose" and result["blockers"]:
        raise SystemExit(3)
    if o.action == "conclude" and not result["complete"]:
        raise SystemExit(5)
    if o.action == "startup" and result["state"] != "operational":
        raise SystemExit(3 if result["final"] else 5)


if __name__ == "__main__":
    main()

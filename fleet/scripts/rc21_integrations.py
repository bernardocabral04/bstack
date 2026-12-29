#!/usr/bin/env python3
"""RC21 · prova de leitura do inventário e das integrações no Mac.

Corre sem tocar nos originais. Regista apenas contagens, estados e razões.

1. Inventário: cópia mínima de `~/.agents/fleet/{machines,devices}.json`, de
   `machineExclusions` e do ID do ambiente T3 num HOME temporário. Percorre
   `import --dry-run`, `import`, `verify`, `activate`, deriva, `rollback`,
   `backups`, `restore` e `export` com o `fleet` do pacote rc21 e compara o
   `list --json` em cada modo com a leitura real forçada a `agent-home`.
2. Integrações: o `fleet-integrations` do pacote, com política e estado
   temporários (`FLEET_INTEGRATIONS_HOME`/`_STATE`), lê o Mac pela rota
   `local`. Uma chamada real ao executável mostra o que falta para adotar o
   Mac. Depois os mesmos verificadores correm sobre a sonda real com um
   marcador de geração sintético, só em memória, para exercitar Agent Home,
   Tailscale e CPA Work. `apply` fica falso. O Desktop não é configurado,
   porque o `tokenCommand` exigiria ler um token.
3. Compara as impressões dos originais antes e depois e apaga o que criou.

Uso: python3 -B scripts/rc21_integrations.py [--t3-linked-env ID] [--keep]
"""
import argparse
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TARBALL = REPO / "bin/rc21/fleet-0.2.0-rc21-darwin-arm64.tar.gz"
REAL_HOME = Path.home()
AH = REAL_HOME / ".agents"
AGENT_HOME = AH / "bin/agent-home"
TAILSCALE = Path("/usr/local/bin/tailscale")  # wrapper sh da app; o binário da app abre a GUI num ambiente limpo
TAILSCALE_APP = Path("/Applications/Tailscale.app/Contents/MacOS/tailscale")
PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
SECRETISH = re.compile(r"tskey-|\bsk-[A-Za-z0-9]|ghp_|Bearer |BEGIN [A-Z ]*PRIVATE KEY|eyJ[A-Za-z0-9_-]{10,}\.")
ORIGINALS = [
    AH / "fleet/machines.json", AH / "fleet/devices.json", AH / "config.json",
    AH / ".local/machine.json", REAL_HOME / ".t3/userdata/environment-id",
    AH / ".git/index", AH / ".git/HEAD",
]
WATCHED_ABSENT = [
    REAL_HOME / ".local/state/fleet/inventory", REAL_HOME / ".config/fleet/integrations",
    REAL_HOME / ".local/state/fleet/integrations", REAL_HOME / ".local/state/fleet/host-marker",
]

checks = []


def record(name, ok, **detail):
    checks.append({"check": name, "ok": bool(ok), **detail})
    return ok


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fingerprint():
    """Conteúdo, mtime e modo dos originais, mais a lista de ~/.local/state/fleet."""
    out = {}
    for p in ORIGINALS:
        try:
            st = p.stat()
            out[str(p)] = (sha(p), st.st_mtime_ns, st.st_mode)
        except FileNotFoundError:
            out[str(p)] = None
    for p in WATCHED_ABSENT:
        out[str(p)] = p.exists()
    state = REAL_HOME / ".local/state/fleet"
    out["state-entries"] = sorted((e.name, e.stat().st_mtime_ns) for e in state.iterdir()) if state.is_dir() else []
    return out


# ------------------------------------------------------------------ admissão


def admission():
    done = subprocess.run([str(AGENT_HOME), "fleet", "inspect", "macbook"], capture_output=True, text=True, timeout=60)
    try:
        data = json.loads(done.stdout)
    except ValueError:
        return {"read": False}
    return {"read": True, "heavy": bool(data.get("heavy")), "blockers": list(data.get("blockers") or []),
            "heavyJobs": data.get("heavy_jobs"), "jobsLimit": (data.get("limits") or {}).get("jobs")}


# ----------------------------------------------------------------- pacote rc21


def unpack(root):
    want = (TARBALL.parent / (TARBALL.name + ".sha256")).read_text().split()[0]
    record("rc21.tarball_sha256", sha(TARBALL) == want)
    dest = root / "pkg"
    dest.mkdir(mode=0o700)
    with tarfile.open(TARBALL) as tar:
        names = tar.getnames()
        record("rc21.tarball_paths_safe", all(not n.startswith("/") and ".." not in Path(n).parts for n in names),
               entries=len(names))
        tar.extractall(dest, filter="data")
    integ = dest / "adapters/integrations/fleet-integrations"
    record("rc21.integrations_matches_repo", sha(integ) == sha(REPO / "adapters/integrations/fleet-integrations"))
    return dest / "bin/fleet", integ


# ------------------------------------------------------------------ inventário


def snapshot_home(root):
    """HOME temporário só com o que o leitor do inventário usa. Sem chaves nem contas."""
    home = root / "home"
    (home / ".agents/fleet").mkdir(parents=True, mode=0o700)
    (home / ".t3/userdata").mkdir(parents=True, mode=0o700)
    copied = 0
    for name in ("machines.json", "devices.json"):
        raw = (AH / "fleet" / name).read_bytes()
        if SECRETISH.search(raw.decode("utf-8", "replace")):
            raise SystemExit("recusado: %s parece conter um segredo" % name)
        (home / ".agents/fleet" / name).write_bytes(raw)
        copied += 1
    config = json.loads((AH / "config.json").read_text())
    minimal = {"machineExclusions": config["machineExclusions"]} if "machineExclusions" in config else {}
    (home / ".agents/config.json").write_text(json.dumps(minimal))
    env = REAL_HOME / ".t3/userdata/environment-id"
    (home / ".t3/userdata/environment-id").write_bytes(env.read_bytes())
    record("inventory.snapshot_minimal", True, files=copied + 2, configKeysKept=len(minimal),
           configKeysDropped=len(config) - len(minimal), registrationPresent=(AH / ".local/machine.json").exists())
    return home


def fleet(binary, home, *args, mode=None):
    env = {"HOME": str(home), "PATH": PATH, "LANG": "C.UTF-8"}
    if mode is not None:
        env["FLEET_INVENTORY"] = mode
    done = subprocess.run([str(binary), *args], env=env, cwd=str(home), capture_output=True, text=True, timeout=60)
    try:
        data = json.loads(done.stdout)
    except ValueError:
        data = {}
    return done.returncode, data


def summary(code, data):
    codes = [r.get("code") if isinstance(r, dict) else r for r in data.get("reasons") or []]
    return {"exit": code, "status": data.get("status"), "reasons": codes, "source": data.get("source")}


def counts(data):
    d = data.get("data") or {}
    return {k: len(v) for k, v in d.items() if isinstance(v, (dict, list))}


def inventory(binary, home):
    inv = home / ".local/state/fleet/inventory"
    code, real = fleet(binary, REAL_HOME, "list", "--json", mode="agent-home")
    record("inventory.real_list_agent_home", code == 0 and real.get("source") == "agent-home", counts=counts(real))
    code, base = fleet(binary, home, "list", "--json")
    record("inventory.temp_list_agent_home", code == 0 and base.get("source") == "agent-home")
    record("inventory.parity_temp_vs_real", base.get("data") == real.get("data"), counts=counts(base))

    steps = [
        ("status_before", ("inventory", "status", "--json"), 0, None),
        ("import_dry_run", ("inventory", "import", "--dry-run", "--json"), 0, None),
    ]
    for name, args, want, _ in steps:
        code, data = fleet(binary, home, *args)
        record("inventory." + name, code == want, **summary(code, data))
    record("inventory.dry_run_wrote_nothing", not inv.exists())

    def step(name, args, want, mode=None, reason=None):
        code, data = fleet(binary, home, *args, mode=mode)
        s = summary(code, data)
        ok = code == want and (reason is None or reason in s["reasons"] or s["status"] == reason)
        record("inventory." + name, ok, **s)
        return data

    step("import", ("inventory", "import", "--json"), 0)
    record("inventory.private_modes", inv.is_dir() and (inv.stat().st_mode & 0o777) == 0o700
           and all((f.stat().st_mode & 0o777) == 0o600 for f in inv.rglob("*") if f.is_file()))
    step("import_again", ("inventory", "import", "--json"), 0)
    step("verify", ("inventory", "verify", "--json"), 0)
    _, pre = fleet(binary, home, "list", "--json")
    record("inventory.list_inactive_reads_agent_home", pre.get("source") == "agent-home")
    step("activate", ("inventory", "activate", "--json"), 0)
    step("activate_again", ("inventory", "activate", "--json"), 0)
    st = step("status_active", ("inventory", "status", "--json"), 0)
    record("inventory.status_reports_native", json.dumps(st.get("data", {})).count("fleet-inventory") > 0)
    code, active = fleet(binary, home, "list", "--json")
    record("inventory.list_active_source", code == 0 and active.get("source") == "fleet-inventory",
           source=active.get("source"))
    record("inventory.parity_active_vs_agent_home", active.get("data") == base.get("data"))
    record("inventory.parity_active_vs_real", active.get("data") == real.get("data"))
    code, forced = fleet(binary, home, "list", "--json", mode="agent-home")
    record("inventory.force_agent_home", code == 0 and forced.get("source") == "agent-home"
           and forced.get("data") == base.get("data"))
    step("invalid_mode_inventory", ("inventory", "status", "--json"), 2, mode="bogus", reason="invalid_mode")
    code, data = fleet(binary, home, "list", "--json", mode="bogus")
    record("inventory.invalid_mode_list_refused", code != 0 and data.get("source") != "fleet-inventory",
           documented="invalid_mode/2", **summary(code, data))
    step("import_while_active", ("inventory", "import", "--json"), 3, reason="active_inventory")

    # Deriva: o Agent Home temporário muda enquanto a cópia está ativa.
    mfile = home / ".agents/fleet/machines.json"
    original = mfile.read_bytes()
    drift = json.loads(original)
    drift["rc21-drift"] = {"host": "rc21-drift"}
    mfile.write_text(json.dumps(drift))
    code, data = fleet(binary, home, "list", "--json")
    record("inventory.drift_refused", code != 0,
           **summary(code, data))
    mfile.write_bytes(original)
    code, data = fleet(binary, home, "list", "--json")
    record("inventory.drift_restored", code == 0 and data.get("data") == base.get("data"))

    step("rollback", ("inventory", "rollback", "--json"), 0)
    step("rollback_again", ("inventory", "rollback", "--json"), 0)
    code, back = fleet(binary, home, "list", "--json")
    record("inventory.after_rollback", code == 0 and back.get("source") == "agent-home"
           and back.get("data") == base.get("data"))

    code, data = fleet(binary, home, "inventory", "backups", "--json")
    items = (data.get("data") or {}).get("backups") if isinstance(data.get("data"), dict) else data.get("data")
    items = items if isinstance(items, list) else []
    record("inventory.backups", code == 0 and len(items) >= 1, count=len(items))
    if items:
        first = items[-1]
        name = first.get("name") if isinstance(first, dict) else first
        step("restore_inactive", ("inventory", "restore", str(name), "--json"), 0)
        code, data = fleet(binary, home, "list", "--json")
        record("inventory.restore_keeps_agent_home", code == 0 and data.get("source") == "agent-home")

    out = home.parent / "export"
    code, data = fleet(binary, home, "inventory", "export", "--to", str(out), "--json")
    same = False
    if code == 0:
        same = (json.loads((out / "machines.json").read_text()) == json.loads(original)
                and json.loads((out / "devices.json").read_text())
                == json.loads((home / ".agents/fleet/devices.json").read_text()))
    record("inventory.export_round_trip", code == 0 and same, files=len(list(out.glob("*.json"))) if out.exists() else 0)
    step("export_into_agents_refused", ("inventory", "export", "--to", str(home / ".agents/x"), "--json"), 2)
    return real


# ---------------------------------------------------------------- integrações


def load_adapter(path):
    loader = importlib.machinery.SourceFileLoader("fleet_integrations_rc21", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def private_tree(root, name):
    p = root / name
    p.mkdir(mode=0o700)
    return p


def integrations(adapter, root, real, linked_env):
    mod = load_adapter(adapter)
    cfg_dir, state_dir = private_tree(root, "int-config"), private_tree(root, "int-state")
    environ = {"HOME": str(REAL_HOME), "FLEET_INTEGRATIONS_HOME": str(cfg_dir), "FLEET_INTEGRATIONS_STATE": str(state_dir)}
    run_env = {"HOME": str(REAL_HOME), "PATH": PATH, "LANG": "C.UTF-8",
               "FLEET_INTEGRATIONS_HOME": str(cfg_dir), "FLEET_INTEGRATIONS_STATE": str(state_dir)}

    def call(request):
        done = subprocess.run([sys.executable, "-B", str(adapter)], input=json.dumps(request).encode(),
                              env=run_env, capture_output=True, timeout=180)
        try:
            reply = json.loads(done.stdout)
        except ValueError:
            reply = {}
        return done.returncode, reply, done.stderr

    # Sonda real sem requisitos: identidade, arranque e ID T3, só em memória.
    world = mod.World(environ)
    code, out = world.remote({"kind": "local"}).run(["probe"], 60)
    facts = mod.parse_facts(out)
    raw_machine = facts.get("machine", "").strip().lower()
    boot = facts.get("boot", "").strip().lower()
    env_id = facts.get("environment", "").strip()
    m1 = mod.digest("m1-", "fleet-integrations-v1", raw_machine)
    h1 = mod.digest("h1-", "fleet-host-v1", raw_machine)
    b1 = mod.digest("b1-", "fleet-boot-v1", raw_machine, boot)
    raw_machine = None
    mac = (real.get("data") or {}).get("machines", {}).get("macbook", {})
    record("integrations.probe_identity", code == 0 and bool(m1) and bool(boot),
           environmentMatchesInventory=env_id == mac.get("environment"),
           markerPresent=facts.get("marker", "") not in ("", "-"))

    # Transporte do próprio Mac e URL privado do pool Work, só em memória.
    ts = json.loads(subprocess.run([str(TAILSCALE), "status", "--json", "--peers=false"], capture_output=True,
                                   timeout=30, env={"HOME": str(REAL_HOME), "PATH": PATH}).stdout or b"{}")
    me = ts.get("Self") or {}
    plan = json.loads(subprocess.run([str(AGENT_HOME), "harness"], capture_output=True, timeout=60,
                                     env={"HOME": str(REAL_HOME), "PATH": PATH}).stdout or b"{}")
    work_url = (plan.get("claude-work") or {}).get("url")
    record("integrations.prereq_tailscale_running", ts.get("BackendState") == "Running" and me.get("Online") is True)
    record("integrations.prereq_cpa_work_planned", bool(work_url) and (plan.get("claude-work") or {}).get("pool") == "work",
           workProfiles=sum(1 for v in plan.values() if isinstance(v, dict) and v.get("pool") == "work"))
    revision = subprocess.run(["git", "-C", str(AH), "rev-parse", "HEAD"], capture_output=True, text=True,
                              env={"HOME": str(REAL_HOME), "PATH": PATH, "GIT_OPTIONAL_LOCKS": "0"}).stdout.strip()

    policy = {
        "version": 1, "apply": {"agentHome": False, "cpa": False},
        "controller": {"tailscale": {"path": str(TAILSCALE), "sha256": sha(TAILSCALE)}},
        "pools": {"work": {"url": work_url}},
        "machines": {"macbook": {
            "provider": "local", "generation": 1, "externalId": h1, "environmentId": env_id, "machine": m1,
            "route": {"kind": "local"},
            "transport": {"tailnet": mod.tailnet(ts), "dnsName": str(me.get("DNSName", "")).rstrip(".").lower(),
                          "address": next(iter(me.get("TailscaleIPs") or []), "")},
        }},
    }
    profile = {"name": "rc21", "digest": "0" * 64, "os": "darwin", "tools": None,
               "agents": {"claude": "required", "codex": "optional", "opencode": "optional"},
               "agentHomeSync": True, "revision": revision, "transport": "tailscale", "server": "required",
               "desktop": "required", "peers": "", "scope": "", "cpa": "work", "autoRecover": False, "replace": False}
    base = {"version": 1, "action": "integrations", "name": "macbook", "generation": 1, "provider": "local",
            "externalId": h1, "environmentId": env_id, "port": 3773, "target": "", "bootId": b1}

    code, reply, err = call({**base, "requestId": "rc21-noconfig", "profile": profile})
    record("integrations.exec_without_policy", reply.get("reason") == "not_configured" and not err,
           exit=code, status=reply.get("status"), reason=reply.get("reason"))

    (cfg_dir / "config.json").write_text(json.dumps(policy))
    os.chmod(cfg_dir / "config.json", 0o600)

    # Execução real completa: o Mac não tem marcador de adoção, por isso a identidade bloqueia.
    code, reply, err = call({**base, "requestId": "rc21-exec", "profile": {**profile, "desktop": "optional"}})
    record("integrations.exec_real_identity", reply.get("status") == "blocked" and not err,
           exit=code, status=reply.get("status"), reason=reply.get("reason"), idsReturned="externalId" in reply)

    # Verificadores reais com marcador sintético em memória (nenhum ficheiro de adoção é criado).
    marker = ("marker=v1:macbook:1:%s\n" % h1).encode()

    class AdoptedWorld(mod.World):
        def run(self, argv, timeout, stdin=b""):
            env = {**mod.clean_env(self.home), "GIT_OPTIONAL_LOCKS": "0"}
            try:
                done = subprocess.run(argv, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      env=env, cwd=self.home, timeout=timeout, check=False)
            except subprocess.TimeoutExpired:
                return None, b""
            except OSError:
                return 127, b""
            out = done.stdout[:mod.MAX_REMOTE]
            if argv[:2] == ["/bin/sh", "-s"] and argv[3:4] == ["probe"]:
                head, _, rest = out.partition(b"\n")
                out = head + b"\n" + marker + rest
            return done.returncode, out

    def verify(request_id, prof, policy_override=None):
        if policy_override is not None:
            (cfg_dir / "config.json").write_text(json.dumps(policy_override))
        try:
            reply, receipt = mod.handle(json.dumps({**base, "requestId": request_id, "profile": prof}).encode(),
                                        AdoptedWorld(environ))
        except mod.Stop as stop:
            reply, receipt = {"status": stop.status, "reason": stop.reason}, {"requirements": {}}
        finally:
            (cfg_dir / "config.json").write_text(json.dumps(policy))
        reqs = {k: {"status": v["status"], "reason": v["reason"]} for k, v in receipt.get("requirements", {}).items()}
        clients = (receipt.get("requirements", {}).get("cpa", {}).get("evidence") or {}).get("clients")
        http = (receipt.get("requirements", {}).get("cpa", {}).get("evidence") or {}).get("http")
        return reply, reqs, receipt, clients, http

    reply, reqs, receipt, clients, http = verify("rc21-adopted", profile)
    record("integrations.adopted_identity", reqs.get("identity", {}).get("status") == "ok", **reqs.get("identity", {}))
    record("integrations.agent_home", reqs.get("agentHome", {}).get("status") == "ok", **reqs.get("agentHome", {}))
    record("integrations.cpa_work", reqs.get("cpa", {}).get("status") == "ok", **reqs.get("cpa", {}),
           clients=clients, http=http)
    record("integrations.transport_self", "transport" in reqs, **reqs.get("transport", {}))
    record("integrations.desktop_unconfigured", reqs.get("desktop", {}).get("reason") == "desktop_unapproved",
           **reqs.get("desktop", {}))
    record("integrations.no_apply_intent", not receipt.get("applied"))
    record("integrations.overall", reply.get("status") in ("ok", "blocked"), status=reply.get("status"),
           reason=reply.get("reason"), verified=reply.get("verified"))

    # Sem autorização, uma revisão divergente não aplica nada.
    _, reqs, receipt, _, _ = verify("rc21-revision", {**profile, "revision": "0" * 40, "transport": "",
                                                      "cpa": "", "desktop": "optional"})
    record("integrations.revision_mismatch_no_apply", reqs.get("agentHome", {}).get("reason") == "revision_mismatch"
           and not receipt.get("applied"), **reqs.get("agentHome", {}))

    # O binário da app, fixado diretamente, não responde no ambiente limpo do adaptador.
    app = json.loads(json.dumps(policy))
    app["controller"]["tailscale"] = {"path": str(TAILSCALE_APP), "sha256": sha(TAILSCALE_APP)}
    _, reqs, _, _, _ = verify("rc21-app-cli", {**profile, "agentHomeSync": False, "cpa": "", "desktop": "optional"}, app)
    record("integrations.transport_app_binary_pin", "transport" in reqs, **reqs.get("transport", {}))

    # Pool com endereço público é recusado na política.
    public = json.loads(json.dumps(policy))
    public["pools"]["work"]["url"] = "http://8.8.8.8:8317"
    reply, _, _, _, _ = verify("rc21-public", {**profile, "agentHomeSync": False, "transport": "", "desktop": "optional"},
                               public)
    record("integrations.cpa_public_refused", reply.get("reason") == "cpa_route_public", reason=reply.get("reason"))

    # A mesma chamada repetida verifica de novo; outro conteúdo com o mesmo ID é conflito.
    reply, _, receipt, _, _ = verify("rc21-revision", {**profile, "revision": "0" * 40, "transport": "",
                                                       "cpa": "", "desktop": "optional"})
    record("integrations.idempotent_retry", receipt.get("attempt") == 2, attempt=receipt.get("attempt"))
    reply, _, _, _, _ = verify("rc21-revision", {**profile, "transport": "", "cpa": "", "desktop": "optional"})
    record("integrations.request_conflict", reply.get("reason") == "request_conflict", reason=reply.get("reason"))

    receipts = list((state_dir / "receipts").glob("*.json"))
    blob = "".join(p.read_text() for p in receipts)
    record("integrations.receipts_private", all((p.stat().st_mode & 0o777) == 0o600 for p in receipts)
           and not SECRETISH.search(blob) and boot not in blob, receipts=len(receipts))

    if linked_env:
        box = (real.get("data") or {}).get("machines", {}).get("linux-box-1", {})
        record("t3.mac_to_linux_box_1_read", linked_env == box.get("environment"),
               via="t3_environment_read (MCP do T3 do Mac)")
    m1 = h1 = b1 = boot = env_id = None


# ------------------------------------------------------------------- execução


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--t3-linked-env", help="environmentId devolvido por t3_environment_read para a Linux Box 1")
    ap.add_argument("--keep", action="store_true", help="não apagar a pasta temporária (só para depuração)")
    args = ap.parse_args()
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    started = time.time()
    adm = admission()
    before = fingerprint()
    root = Path(tempfile.mkdtemp(prefix="fleet-rc21-int-"))
    try:
        binary, adapter = unpack(root)
        home = snapshot_home(root)
        real = inventory(binary, home)
        integrations(adapter, root, real, args.t3_linked_env)
    finally:
        if not args.keep:
            shutil.rmtree(root, ignore_errors=True)
    after = fingerprint()
    changed = [k for k in before if before[k] != after[k]]
    record("originals.unchanged", not changed, changed=len(changed),
           changedKinds=sorted({Path(k).name for k in changed}))
    record("cleanup.temp_removed", args.keep or not root.exists())
    report = {"run": "rc21-integrations", "seconds": round(time.time() - started, 1), "admission": adm,
              "passed": sum(c["ok"] for c in checks), "total": len(checks), "checks": checks}
    print(json.dumps(report, indent=1, ensure_ascii=False))
    return 0 if all(c["ok"] for c in checks) else 1


if __name__ == "__main__":
    sys.exit(main())

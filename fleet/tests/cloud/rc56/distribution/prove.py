#!/usr/bin/env python3
"""RC56 · ativação e reversão da distribuição com serviço, skills e CLIs reais, num HOME descartável. Só macOS.

Real: os executáveis e o instalador dos pacotes, o Agent Home do último commit, as CLIs do Claude e do Codex e o
serviço do Fleet. Sintético: o modelo (loopback), o launchctl e, se o pacote não trouxer skill, a própria skill.

python3 -IB tests/cloud/rc56/distribution/prove.py --from PACOTE_ATIVO --to PACOTE_CANDIDATO [--out result.json]
"""

import argparse
import contextlib
import gzip
import importlib.util
import io
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


rollout = module("rollout", ROOT / "scripts/install/rollout.py")
rehearsal = module("rehearse", ROOT / "scripts/install/rehearse.py")
model = module("model", HERE / "model.py")
fi, need = rollout.fi, rollout.need

# Corre fleet_service.py do pacote com o launchctl de laboratório. O launchd da conta nunca é chamado.
SERVICE = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location("fleet_service", sys.argv[2])
fs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fs)
fs.LAUNCHCTL, fs.own_home = sys.argv[1], lambda _: True
sys.exit(fs.main(sys.argv[3:]))
"""


def skill(version, use="status"):
    """Skill e marketplaces de laboratório, na disposição que os dois clientes aceitam."""
    plugin = {"name": "fleet", "version": version, "description": "Consulta o Fleet."}
    return {
        ".claude-plugin/marketplace.json": json.dumps({"name": "fleet", "owner": {"name": "Fleet"}, "plugins": [dict(plugin, source="./plugin")]}),
        ".agents/plugins/marketplace.json": json.dumps({"name": "fleet", "interface": {"displayName": "Fleet"}, "plugins": [
            {"name": "fleet", "source": {"source": "local", "path": "./plugin"}, "category": "Developer Tools",
             "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}}]}),
        "plugin/.claude-plugin/plugin.json": json.dumps(plugin),
        "plugin/.codex-plugin/plugin.json": json.dumps(dict(plugin, skills="./skills/")),
        "plugin/skills/consultar/SKILL.md":
            f"---\nname: consultar\ndescription: Consulta o Fleet instalado.\n---\n\nEdição {version}.\n\n```sh\nfleet {use} --json\n```\n",
    }


def derive(source, version, extra, out):
    """Pacote de laboratório com os mesmos ficheiros do candidato, outra versão e os ficheiros de `extra`."""
    blobs = {**source["blobs"], **{n: t.encode() for n, t in extra.items()}}
    files = dict(source["manifest"]["files"], **{n: {"sha256": fi.sha256_bytes(t.encode()), "size": len(t.encode()), "exec": False}
                                                 for n, t in extra.items()})
    manifest = dict(source["manifest"], version=version, files=dict(sorted(files.items())))
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in {**blobs, "manifest.json": (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()}.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755 if files.get(name, {}).get("exec") else 0o644
            tar.addfile(info, io.BytesIO(data))
    data = gzip.compress(raw.getvalue(), mtime=0)
    path = out / f"fleet-{fi.version_name(manifest)}.tar.gz"
    path.write_bytes(data)
    return {"path": path, "sha": fi.sha256_bytes(data), "manifest": manifest, "blobs": blobs}


class Proof:
    def __init__(self, tmp, old, new):
        self.tmp, self.old = tmp, old
        self.lab = lab = rehearsal.Lab(tmp, old, new)
        self.home, self.ctl = lab.home, tmp / "launchd/launchctl"
        self.ctl.parent.mkdir()
        shutil.copy(ROOT / "tests/cloud/rc33/service/lab_launchctl.py", self.ctl)
        self.ctl.chmod(0o700)
        bins = tmp / "bin"
        bins.mkdir()
        for name in ("claude", "codex", "node"):
            exe = shutil.which(name)
            need(exe, f"falta {name} no PATH de quem corre o ensaio")
            (bins / name).symlink_to(os.path.realpath(exe))
        lab.env.update(PATH=f"{self.home}/.local/bin:{bins}:/usr/bin:/bin:/usr/sbin:/sbin", TERM="dumb",
                       CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", LANG="C.UTF-8")
        os.environ.clear()
        os.environ.update(lab.env)
        rollout.command = lambda path: ([sys.executable, "-IB", "-c", SERVICE, str(self.ctl), str(path)]
                                        if Path(path).name == "fleet_service.py" else [sys.executable, "-IB", str(path)])
        self.m = rollout.Machine()

    def run(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            got = rollout.main([*map(str, args), "--json"])
        need(got == code, f"{args[0]}: código {got}: {(err.getvalue() or out.getvalue()).strip()[-700:]}")
        return json.loads(out.getvalue())

    def activate(self, side, *extra, code=0):
        return self.run("activate", side["path"], "--sha256", side["sha"], "--apply", *extra, code=code)

    def service(self, *args, ok=(0,)):
        return self.m.data(self.m.active() / "libexec", "fleet_service.py", *args, ok=ok)

    def tree(self):
        """Ficheiros do operador e do Agent Home, com permissões. O serviço e as caches dos clientes mudam sozinhos."""
        skip = (".local/opt/fleet/service", ".local/state/fleet/live", ".claude", ".codex", ".cache", "Library", ".npm", ".agents/bin/__pycache__")
        return {n: v for n, v in rollout.full_tree(self.home, self.lab.prefix).items() if not n.startswith(skip)}

    def clients(self):
        """Configuração dos clientes, sem as marcas que cada um atualiza ao correr."""
        settings = self.home / ".claude/settings.json"
        config = self.home / ".codex/config.toml"
        doc = json.loads(settings.read_text())
        return {"claude": {k: v for k, v in doc.items() if v != {}}, "codex": config.read_text().strip(),
                "modes": [oct(f.stat().st_mode & 0o777) for f in (settings, config)]}

    def interrupted(self, where, *args):
        """Morte do processo num ponto: nada do que se segue corre, nem a reversão automática."""
        def stop(step):
            if step == where:
                raise KeyboardInterrupt
        keep, rollout.checkpoint = rollout.checkpoint, stop
        try:
            self.run(*args)
        except KeyboardInterrupt:
            pass
        else:
            raise rollout.Failed(f"não parou em {where}")
        finally:
            rollout.checkpoint = keep
        found = self.run("diagnose", code=5)["found"]
        need(any(f["part"] == "ativação" for f in found), f"diagnóstico sem a interrupção em {where}")

    def sessions(self, latest):
        """Uma sessão nova de cada cliente, com o modelo de laboratório."""
        out = {}
        for name in ("claude", "codex"):
            m = model.Model()
            if name == "claude":
                argv = ["claude", "-p", "Consulta o Fleet.", "--output-format", "json", "--allowedTools", "Skill,Bash(fleet:*)"]
                env = {"ANTHROPIC_BASE_URL": m.url, "ANTHROPIC_API_KEY": "sintetica"}
            else:
                argv = ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-m", "laboratorio",
                        "-c", 'model_provider="lab"', "-c",
                        f'model_providers.lab={{name="lab",base_url="{m.url}/v1",wire_api="responses",env_key="LAB_KEY"}}', "Consulta o Fleet."]
                env = {"LAB_KEY": "sintetica"}
            project = self.tmp / "projeto"
            project.mkdir(exist_ok=True)
            try:
                r = subprocess.run(argv, env={**self.lab.env, **env}, cwd=project, capture_output=True, text=True, timeout=120,
                                   check=False, stdin=subprocess.DEVNULL)
            finally:
                m.close()
            seen = m.seen
            need(r.returncode == 0, f"{name}: código {r.returncode}: {r.stderr[-300:]}")
            need(seen.get("listed", "").startswith("fleet:") and seen.get("command"), f"{name}: a skill não chegou ao modelo: {sorted(seen)}")
            answer = seen["result"]
            need('"command":"status"' in answer and '"status":"ok"' in answer, f"{name}: a CLI não respondeu: {answer[-300:]}")
            text = "".join(p.read_text() for p in self.m.harness(name)["copy"].glob("*/SKILL.md"))
            need(("Edição lab2." in text) == latest, f"{name}: skill de outra edição")
            out[name] = {"skill": seen["listed"], "command": seen["command"]}
        return out

    def seed(self):
        lab = self.lab
        rehearsal.seed(lab)
        policy = lab.config / "policy.json"
        doc = json.loads(policy.read_text())
        doc["manager"] = {"id": "lab", "failoverSeconds": 4}
        lab.write(policy, doc)
        root = self.home / ".agents"
        root.mkdir(mode=0o755)
        archive = subprocess.run(["git", "-C", str(REAL_HOME / ".agents"), "archive", "HEAD"], capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(root, filter="data")
        for name, text, mode in ((".claude/settings.json", '{\n  "cleanupPeriodDays": 9\n}\n', 0o600), (".codex/config.toml", 'personality = "pragmatic"\n', 0o600)):
            lab.write(self.home / name, text)
            (self.home / name).chmod(mode)
        self.service("install", "--apply")
        need(self.service("health")["state"] == "holding", "o serviço da versão de partida não é titular")

    def close(self):
        for f in (self.ctl.parent / "jobs").glob("*"):
            job = json.loads(f.read_text())
            for kill, pid in ((os.kill, job["supervisor"]), (os.killpg, job["pid"])):
                with contextlib.suppress(OSError):
                    kill(pid, signal.SIGKILL)


REAL_HOME = Path.home()


def main():
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--from", dest="old", required=True)
    p.add_argument("--to", dest="new", required=True)
    p.add_argument("--out")
    a = p.parse_args()
    if platform.system() != "Darwin":
        sys.exit("só macOS: em Linux falta um systemd de utilizador isolado")
    tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="rc56-", dir="/tmp")))
    old, new = rollout.side(a.old, None), rollout.side(a.new, None)
    packaged = rollout.skill_layout(new["blobs"], new["blobs"].__getitem__)
    steps, begun = [], time.monotonic()
    result = {"from": old["manifest"]["version"], "to": new["manifest"]["version"], "toSha256": new["sha"], "target": "darwin-arm64",
              "skill": "do pacote" if packaged else "sintética", "supervisor": "sintético", "model": "sintético", "ok": False, "steps": steps}
    lab = None

    def step(name, **data):
        steps.append({"step": name, "at": round(time.monotonic() - begun, 1), **data})
        print(f"[{steps[-1]['at']:6.1f} s] {name}", json.dumps(data, ensure_ascii=False) if data else "", flush=True)

    def back(before, clients):
        after = lab.tree()
        diff = sorted(n for n in before.keys() | after.keys() if before.get(n) != after.get(n))
        need(not diff, f"{len(diff)} caminhos diferentes: {diff[:4]}")
        need(lab.clients() == clients, f"configuração dos clientes: {lab.clients()} em vez de {clients}")

    try:
        v = new["manifest"]["version"]
        first = new if packaged else derive(new, f"{v}.lab1", skill("lab1"), tmp)
        wanted = packaged or rollout.skill_layout(first["blobs"], first["blobs"].__getitem__)
        body = next(t for n, t in first["blobs"].items() if rollout.SKILL.match(n)).decode()
        # Segunda edição e edição com um comando que a CLI não tem, ambas a partir da skill em uso.
        name = next(n for n in first["blobs"] if rollout.SKILL.match(n))
        second = derive(first, f"{v}.lab2", {name: body + "\nEdição lab2.\n"}, tmp)
        broken = derive(first, f"{v}.lab3", {name: body + "\n```sh\nfleet inexistente\n```\n"}, tmp)
        lab = Proof(tmp, old, first)
        lab.seed()
        answers = lab.lab.answers()
        before, clients, epoch = lab.tree(), lab.clients(), lab.service("health")["epoch"]
        step("versão de partida com inventário, política, Agent Home, clientes e serviço titular", epoch=epoch)

        flags = ["--agent-home"] + [f for h in wanted["harnesses"] for f in ("--harness", h)]
        lab.run("activate", first["path"], "--sha256", first["sha"], *flags)
        need(lab.tree() == before and lab.clients() == clients, "o plano alterou ficheiros")
        for where in ("harness", "service"):
            lab.interrupted(where, "activate", first["path"], "--sha256", first["sha"], *flags, "--apply")
            lab.run("rollback", "--apply")
            back(before, clients)
        step("ativação interrompida depois dos plugins e depois do serviço: recuperada")
        epoch = lab.service("health")["epoch"]
        lab.activate(first, *flags)
        need(lab.run("diagnose")["found"] == [], "o diagnóstico encontrou divergências")
        h = lab.service("health")
        need(h["state"] == "holding" and h["running"] == first["manifest"]["version"] and h["epoch"] > epoch, f"serviço: {h}")
        step("ativação com ponte, plugins e serviço", epoch=h["epoch"])

        agents = lab.sessions(False)
        need(lab.run("diagnose")["found"] == [], "uma sessão alterou a instalação")
        step("sessões novas do Claude e do Codex abriram a skill e correram a CLI instalada", **agents)

        lab.activate(second)
        lab.sessions(True)
        need(lab.run("diagnose")["found"] == [], "divergências depois da segunda ativação")
        step("atualização: os dois clientes receberam a skill nova")

        reason = lab.activate(broken, code=5)["reason"]
        need("inexistente" in reason and "Repus a versão anterior" in reason, reason)
        need(lab.m.active().name == fi.version_name(second["manifest"]), "ficou outra versão ativa")
        need(lab.run("diagnose")["found"] == [], "divergências depois da reversão automática")
        step("skill incompatível com a CLI: reversão automática")

        os.environ["PATH"] = f"{tmp}/antigo:{os.environ['PATH']}"
        (tmp / "antigo").mkdir()
        (tmp / "antigo/fleet").write_bytes(old["blobs"]["bin/fleet"])
        (tmp / "antigo/fleet").chmod(0o700)
        parts = sorted({f["part"] for f in lab.run("diagnose", code=5)["found"]})
        os.environ["PATH"] = os.environ["PATH"].split(":", 1)[1]
        need(parts == ["PATH", "agente"], str(parts))
        step("CLI antiga à frente no PATH detetada")

        lab.run("rollback", "--apply")
        lab.sessions(False)
        need(lab.run("diagnose")["found"] == [], "divergências depois de reverter para a primeira edição")
        step("reversão: os dois clientes voltaram à skill anterior")

        epoch = lab.service("health")["epoch"]
        lab.interrupted("undo-install", "rollback", "--apply")
        lab.run("rollback", "--apply")
        back(before, clients)
        h = lab.service("health")
        need(h["state"] == "holding" and h["running"] == old["manifest"]["version"] and h["epoch"] > epoch, f"serviço: {h}")
        need([lab.m.harness(n) for n in rollout.HARNESSES] == [None, None], "ficou um plugin instalado")
        # O gestor continua a trabalhar durante o ensaio: pode acrescentar operações, nunca perder as que havia.
        now = lab.lab.answers(answers)
        need(set(answers.pop("live")) <= set(now.pop("live")) and now == answers, "a versão reposta devolve outros estados")
        step("reversão completa, também depois de interrompida: conteúdo, permissões, dados e serviço da versão de partida", epoch=h["epoch"])
        lab.service("uninstall", "--apply")
        result["ok"] = True
    except (rollout.Failed, rehearsal.Failed, fi.Refused, OSError, KeyError, ValueError) as e:
        result["reason"] = str(e).replace(str(tmp), "ENSAIO")
    finally:
        if lab:
            lab.close()
        fi.remove_tree(tmp)
    text = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if a.out:
        Path(a.out).write_text(text)
    print(text)
    return 0 if result["ok"] else 5


if __name__ == "__main__":
    sys.exit(main())

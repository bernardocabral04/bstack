#!/usr/bin/env python3
"""Compila e empacota uma versão a partir de uma cópia congelada do checkout.

O checkout é partilhado e pode mudar durante a compilação. Por isso tudo é
construído a partir de uma cópia com o resumo de cada ficheiro. Sem rede, sem
instalar e sem contactar máquinas. Ver docs/install.md.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TARGETS = (("darwin", "arm64"), ("linux", "amd64"))
TOOLS = (
    "scripts/install/build_release.py",
    "scripts/install/clients.py",
    "scripts/install/fleet_install.py",
    "scripts/install/machines.py",
    "scripts/install/rehearse.py",
    "scripts/install/rollout.py",
    "scripts/images/build.py",
    "scripts/images/channel.py",
    "scripts/images/channel_config.py",
    "scripts/images/with_channel.py",
    "scripts/images/with_t3.py",
    "scripts/images/first_use.py",
    "scripts/images/install.sh.in",
    "scripts/images/openai-go.sh",
    "scripts/images/openai-path.sh",
)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fi = load("fleet_install", HERE / "fleet_install.py")
TOOLS += tuple(fi.HELPERS.values())
images = load("fleet_images", ROOT / "scripts/images/build.py")
Refused = fi.Refused


def go_env(**extra):
    """Ambiente mínimo e offline. O Go 1.26.6 e os módulos têm de estar em cache."""
    keep = ("HOME", "PATH", "TMPDIR", "GOPATH", "GOMODCACHE", "GOCACHE")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    return dict(env, GOTOOLCHAIN=images.GO, GOENV="off", GOFLAGS="", GOWORK="off", GOPROXY="off", CGO_ENABLED="0",
                GOAMD64="v1", PYTHONDONTWRITEBYTECODE="1", **extra)


def needed(root):
    """Ficheiros que determinam o resultado: fontes Go dos destinos, adaptadores, controlador e ferramentas."""
    files = set(TOOLS)
    os.environ["GOTOOLCHAIN"] = images.GO
    for target_os, arch in TARGETS:
        files |= {str(f.relative_to(root)) for f in images.go_files(root, target_os, arch)}
    entries = fi.adapter_files(root)
    missing = sorted(set(fi.LAYOUT) - {"/".join(Path(n).parts[:2]) for n, _, _ in entries})
    if missing:
        raise Refused(f"faltam componentes: {', '.join(missing)}")
    return sorted(files | {name for name, _, _ in entries + fi.controller_files(root)})


GO_SCHEMA = "internal/control/jobs.go"


def check_schema(root):
    """O manifest declara o formato da base que a CLI lê. O Go só lê os formatos que schemaVersion devolve."""
    try:
        text = (root / GO_SCHEMA).read_text()
    except (OSError, ValueError):
        raise Refused(f"não consegui ler {GO_SCHEMA}")
    body = re.search(r"^func \(s State\) schemaVersion\(\) int \{\n(.*?)^\}", text, re.M | re.S)
    found = [int(n) for n in re.findall(r"\breturn (\d+)\b", body[1])] if body else []
    if not found:
        raise Refused(f"não encontrei os formatos de State.schemaVersion em {GO_SCHEMA}")
    if max(found) != fi.STATE_SCHEMA:
        raise Refused(f"o Go usa a base até ao formato {max(found)} e STATE_SCHEMA em fleet_install.py declara {fi.STATE_SCHEMA}")


def digests(root, names):
    out = {}
    for name in names:
        f = root / name
        if f.is_symlink() or not f.is_file():
            raise Refused(f"falta ou não é ficheiro regular: {name}")
        out[name] = {"sha256": fi.sha256_file(f), "exec": bool(f.stat().st_mode & 0o100)}
    return out


def freeze(root, dest):
    """Copia as fontes e confirma que o checkout não mudou entretanto."""
    before = digests(root, needed(root))
    for name, info in before.items():
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((root / name).read_bytes())
        target.chmod(0o700 if info["exec"] else 0o600)
    if digests(dest, before) != before or digests(root, needed(root)) != before:
        raise Refused("o checkout mudou durante a cópia: repete quando as outras frentes terminarem")
    return before


def drift(root, sources):
    """Diferenças entre uma versão congelada e o checkout atual."""
    now = digests(root, needed(root))
    return {
        "changed": sorted(n for n in now if n in sources and now[n] != sources[n]),
        "added": sorted(set(now) - set(sources)),
        "removed": sorted(set(sources) - set(now)),
    }


REFERENCE = re.compile(rb"""["'`]((?:adapters|contracts|examples|executor|scripts|tests)/[A-Za-z0-9_./-]+)["'`]""")


def clean(text):
    """Diagnóstico sem o caminho do checkout nem do HOME."""
    return fi.public(str(text).replace(f"{ROOT}/", "").replace(str(ROOT), "."))


def survey(root):
    """Como needed, mas junta todos os problemas em vez de parar no primeiro. Devolve (ficheiros, problemas, avisos)."""
    problems, warnings, names = [], [], set(TOOLS)
    os.environ["GOTOOLCHAIN"] = images.GO
    for target_os, arch in TARGETS:
        try:
            names |= {str(f.relative_to(root)) for f in images.go_files(root, target_os, arch)}
        except (ValueError, OSError, subprocess.SubprocessError) as e:
            problems.append(clean(f"fontes Go de {target_os}/{arch}: {e}"))
    try:
        check_schema(root)
    except Refused as e:
        problems.append(clean(e))
    listed = {n for n, _, _ in fi.layout_files(root, problems)}
    problems += [f"falta o componente {rel}" for rel in sorted(set(fi.LAYOUT) - {"/".join(Path(n).parts[:2]) for n in listed})]
    problems += [f"código por classificar em LAYOUT, CONTROLLER ou EXCLUDED: {n}"
                 for n in fi.unclassified(root, listed | set(fi.CONTROLLER))]
    names |= listed | set(fi.CONTROLLER)
    files = {}
    for name in sorted(names):
        try:
            files.update(digests(root, [name]))
        except (Refused, OSError):
            problems.append(f"falta ou não é ficheiro regular: {name}")
    for name in [*fi.CONTROLLER, *fi.HELPERS.values()]:
        if name.endswith(".py") and name in files:
            try:
                problems += [f"{name} importa {rel}, fora do pacote" for rel in fi.outside_imports(root, name)]
            except Refused as e:
                problems.append(clean(e))
    # Um caminho escrito no código não prova uma dependência em execução. Fica como aviso para revisão.
    found = {}
    for name in files:
        if name not in TOOLS and not name.endswith((".md", ".json", ".yaml", ".sum")):
            for rel in {m.decode() for m in REFERENCE.findall((root / name).read_bytes())} - set(files):
                if (root / rel).is_file():
                    found.setdefault(rel, []).append(name)
    warnings += [f"{', '.join(sorted(where))} refere {rel}, fora do pacote" for rel, where in sorted(found.items())]
    # scripts/ tem ensaios antigos. As subpastas usadas pelo pacote têm de estar classificadas.
    folders = {Path(n).parent for n in [*fi.CONTROLLER, *fi.HELPERS.values()] if n.startswith("scripts/")} - {Path("scripts")}
    for folder in sorted(folders):
        for f in sorted((root / folder).glob("*")):
            rel = str(folder / f.name)
            code = f.is_file() and (f.suffix in (".py", ".sh") or f.stat().st_mode & 0o111)
            if code and rel not in files and rel not in found and not f.name.startswith("test_"):
                warnings.append(f"{rel} está ao lado de ficheiros do pacote e fica de fora")
    return files, problems, warnings


def git_state(root, names):
    """Situação de cada ficheiro face ao commit atual, só com leituras. None fora de um repositório."""
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0"}

    def git(*args):
        r = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=root, env=env, capture_output=True, timeout=60, check=False)
        return r.stdout.decode("utf-8", "surrogateescape") if r.returncode == 0 else None

    try:
        prefix, head = git("rev-parse", "--show-prefix"), git("rev-parse", "HEAD")
        listing = git("status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all", "--ignored=matching", "--", ".")
    except (OSError, subprocess.SubprocessError):
        return None
    if prefix is None or not head or listing is None:
        return None
    # Porcelain v1 paths are always relative to the Git worktree root.
    prefix = prefix.rstrip("\n")
    codes = {e[3 + len(prefix):]: e[:2] for e in listing.split("\0") if e and e[3:].startswith(prefix)}
    folders = tuple(n for n in codes if n.endswith("/"))
    out = {"commit": head.strip(), "committed": 0, "modified": [], "untracked": [], "ignored": []}
    for name in names:
        code = codes.get(name) or next((codes[d] for d in folders if name.startswith(d)), "")
        if not code:
            out["committed"] += 1
        else:
            # Um ficheiro só no índice também falta num clone.
            out[{"??": "untracked", "!!": "ignored"}.get(code, "untracked" if code[0] == "A" else "modified")].append(name)
    return out


def tree_digest(files):
    return fi.sha256_bytes(json.dumps(files, sort_keys=True, separators=(",", ":")).encode())


def check(root, committed=False):
    """Diz se o checkout tem tudo o que a versão precisa e o que um clone do commit perderia."""
    files, problems, warnings = survey(root)
    git = git_state(root, files)
    outside = None if git is None else len(git["modified"]) + len(git["untracked"]) + len(git["ignored"])
    if git is None:
        text = "sem leitura do Git: não sei que ficheiros estão num commit"
    elif outside:
        text = f"{outside} de {len(files)} ficheiros diferem do commit: um clone não reproduz esta versão"
        if git["ignored"]:
            warnings.append(f"o .gitignore esconde ficheiros da versão: {', '.join(git['ignored'])}")
    if git is None or outside:
        (problems if committed else warnings).append(text)
    if survey(root)[0] != files:
        problems.append("o checkout mudou durante a verificação: repete quando as outras frentes terminarem")
    return {"format": 1, "kind": "fleet-release-check", "ready": not problems, "files": len(files), "treeSha256": tree_digest(files),
            "components": fi.index(package_files(root, files))[1],
            "reproducibleFromCommit": None if git is None else not outside, "git": git, "problems": problems, "warnings": warnings}


def package_files(root, files):
    """Nomes e resumos dentro do pacote, sem a CLI, para as fontes já lidas em `files`."""
    out = {f"libexec/{dest}": dict(files[src], exec=True) for dest, src in
           {"fleet_install.py": "scripts/install/fleet_install.py", **fi.HELPERS}.items() if src in files}
    for name, _, exe in fi.layout_files(root, []) + [(n, None, exe) for n, exe in fi.CONTROLLER.items()]:
        if name in files:
            out[name] = {"sha256": files[name]["sha256"], "exec": exe}
    return out


def read_base(prefix=None, bundle=None, sha=None):
    """Manifest da versão de partida: a instalada, só com leituras, ou a de um pacote."""
    if bundle:
        manifest, _ = fi.read_bundle(bundle, sha)
        return manifest, {"origin": "bundle", "bundleSha256": sha, "problems": []}
    layout = fi.Layout(prefix)
    layout.check_prefix()
    current = fi.read_link(layout.current)
    if not current or Path(current).parent != layout.versions:
        raise Refused("não há versão instalada nesse prefixo: indica --from")
    try:
        manifest = json.loads((Path(current) / "manifest.json").read_bytes(), object_pairs_hook=fi.unique)
        known = layout.load_state()["versions"].get(Path(current).name, {})
        problems = fi.version_problems(current, manifest)
        if known.get("manifest") != manifest_digest(manifest):
            problems.append("manifest.json difere do registado na instalação")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise Refused(f"versão instalada ilegível: {type(e).__name__}")
    return manifest, {"origin": "installed", "bundleSha256": known.get("bundle"), "problems": problems}


def manifest_digest(manifest):
    return fi.sha256_bytes((json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())


def changes(old, new):
    return {"added": sorted(set(new) - set(old)), "removed": sorted(set(old) - set(new)),
            "changed": sorted(n for n in set(old) & set(new) if any(old[n].get(k) != new[n].get(k) for k in ("sha256", "exec")))}


def adapter_changes(old, new):
    """Adaptadores cujo digest da política muda, com a mesma regra de cobertura do Fleet."""
    def covered(files):
        listdir = fi.blob_listdir(files)
        return {key: (rel, [(p.name, files.get(str(p), {}).get("sha256")) for p in fi.digest_parts(Path(rel), listdir)])
                for key, rel in fi.index(files)[0].items()}

    a, b = covered(old), covered(new)
    return {"added": sorted(set(b) - set(a)), "removed": sorted(set(a) - set(b)), "changed": sorted(k for k in set(a) & set(b) if a[k] != b[k])}


def compare(root, base, origin, sources=None, bundle=None, sha=None):
    """Diferenças entre a versão de partida e a candidata, que pode ser um pacote ou o checkout."""
    old = dict(base["files"])
    old_cli = old.pop("bin/fleet")
    out = {"format": 1, "kind": "fleet-release-diff",
           "base": {"version": base["version"], "target": f"{base['os']}-{base['arch']}", "manifestSha256": manifest_digest(base), **origin},
           "go": None, "warnings": []}
    if bundle:
        manifest, _ = fi.read_bundle(bundle, sha)
        if (manifest["os"], manifest["arch"]) != (base["os"], base["arch"]):
            raise Refused("os dois pacotes são de destinos diferentes")
        new = dict(manifest["files"])
        out["cli"] = "igual" if new.pop("bin/fleet")["sha256"] == old_cli["sha256"] else "muda"
        out["candidate"] = {"origin": "bundle", "version": manifest["version"], "manifestSha256": manifest_digest(manifest), "bundleSha256": sha}
    else:
        files, problems, _ = survey(root)
        new = package_files(root, files)
        for name, data in fi.plugin_metadata(base["version"]).items():
            new[name] = {"sha256": fi.sha256_bytes(data), "exec": False}
        out["cli"] = "por compilar"
        out["candidate"] = {"origin": "checkout", "version": None, "treeSha256": tree_digest(files), "incomplete": len(problems)}
        if problems:
            out["warnings"].append(f"o checkout tem {len(problems)} problema(s): corre check")
        if sources:
            was = sources["files"]
            if sources.get("version") != base["version"] or any(was[n]["sha256"] != old[n]["sha256"] for n in set(was) & set(old)):
                raise Refused("sources.json não corresponde à versão de partida")
            go = changes(*({n: i for n, i in s.items() if n.startswith("go.") or n not in new and n not in old and n not in TOOLS}
                           for s in (was, files)))
            out["go"] = go
            out["cli"] = "muda" if any(go.values()) else "mesmas fontes"
        else:
            out["warnings"].append("sem --sources da versão de partida não comparo as fontes Go")
    out["package"], out["adapters"] = changes(old, new), adapter_changes(old, new)
    if out["adapters"]["removed"]:
        out["warnings"].append(f"deixa de haver {', '.join(out['adapters']['removed'])}: --pin-policy recusa se a política os fixar")
    out["different"] = out["cli"] not in ("igual", "mesmas fontes") or any(out["package"].values())
    return out


def compile_target(src, target, out, jobs, cache=None):
    env = go_env(GOOS=target[0], GOARCH=target[1], **({"GOCACHE": str(cache)} if cache else {}))
    subprocess.run(["go", "build", "-p", str(jobs), *images.FLAGS, "-o", str(out), "./cmd/fleet"], cwd=src, env=env, check=True)
    if fi.binary_target(out.read_bytes()[:64]) not in (target, "script"):
        raise Refused(f"o executável não corresponde a {'/'.join(target)}")
    return fi.sha256_file(out)


def tool(src, script, *args):
    r = subprocess.run([sys.executable, "-I", "-B", str(src / script), *map(str, args)], env=go_env(), check=False,
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise Refused(f"{script}: {(r.stderr or r.stdout).strip()}")
    return r.stdout


def pack(src, fleet, version, target, out):
    out.mkdir()
    tool(src, "scripts/install/fleet_install.py", "bundle", "--source", src, "--fleet", fleet, "--version", version,
         "--os", target[0], "--arch", target[1], "--out", out)
    return next(out.glob("*.tar.gz"))


def rebuild(src, version, binaries, bundles, jobs):
    """Repete tudo noutra pasta e com a cache de compilação vazia. Tem de dar os mesmos bytes."""
    with tempfile.TemporaryDirectory(prefix="fleet-rebuild-") as d:
        d = Path(os.path.realpath(d))
        shutil.copytree(src, d / "src")
        for target in TARGETS:
            key = "-".join(target)
            fleet = d / f"fleet-{key}"
            if compile_target(d / "src", target, fleet, jobs, d / "cache") != fi.sha256_file(binaries[target]):
                raise Refused(f"a segunda compilação de {key} difere")
            again = pack(d / "src", fleet, version, target, d / key)
            if fi.sha256_file(again) != fi.sha256_file(bundles[target]):
                raise Refused(f"o segundo pacote de {key} difere")


def build(out, version, with_images=True, twice=False, jobs=3, *, channel_authority=None,
          destinations=(), staged=False, t3=False):
    if not fi.VERSION.match(version):
        raise Refused("versão inválida")
    if channel_authority is not None or destinations or staged or t3:
        if not with_images or not re.fullmatch("[0-9a-f]{64}", channel_authority or "") or not 2 <= len(destinations) <= 4:
            raise Refused("o canal exige imagens, a chave pública e dois a quatro destinos HTTPS")
    if fi.host_target() not in TARGETS:
        raise Refused("compila numa máquina que seja um dos destinos")
    out = Path(os.path.realpath(out))
    if out == ROOT or ROOT in out.parents:
        raise Refused("usa uma pasta nova fora do checkout")
    try:
        out.mkdir(mode=0o700)
    except (FileExistsError, FileNotFoundError):
        raise Refused(f"{out} tem de ser uma pasta nova numa pasta existente")
    src = out / "src"
    files = freeze(ROOT, src)
    check_schema(src)
    sources = out / "sources.json"
    record = {"format": 1, "kind": "fleet-sources", "version": version, "go": images.GO, "files": files}
    sources.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    binaries, bundles = {}, {}
    for target in TARGETS:
        key = "-".join(target)
        print(f"a compilar {key}", flush=True)
        binaries[target] = out / f"fleet-{key}"
        compile_target(src, target, binaries[target], jobs)
        bundles[target] = pack(src, binaries[target], version, target, out / key)
    if twice:
        print("a repetir a compilação", flush=True)
        rebuild(src, version, binaries, bundles, jobs)
    profile = fi.run_profile(binaries[fi.host_target()])
    extra = ["--profile", profile]
    if with_images:
        print("a preparar as imagens", flush=True)
        img = out / "images"
        img.mkdir(mode=0o700)
        base = img
        if channel_authority:
            base = out / "base-images"
            base.mkdir(mode=0o700)
        reviewed = json.loads(tool(src, "scripts/images/build.py", "--sources"))["sourceSha256"]
        tool(src, "scripts/images/build.py", base, "--version", version, "--fleet", binaries[("linux", "amd64")],
             "--profile", profile, "--source-sha", reviewed, "--check-build", "--split")
        if channel_authority:
            options = ["--authority", channel_authority]
            for url in destinations:
                options.extend(["--destination", url])
            if staged:
                options.extend(["--staged-fleet", binaries[("linux", "amd64")]])
            if t3:
                options.append("--t3")
            tool(src, "scripts/images/with_channel.py", base, img, *options)
        else:
            tool(src, "scripts/images/first_use.py", img)
        extra += ["--images", img / "deployed.json"]
    release = out / f"fleet-{version}-release.json"
    tool(src, "scripts/install/fleet_install.py", "release", *bundles.values(), "--sources", sources, "--out", release, *extra)
    if digests(src, files) != files:
        raise Refused("a cópia congelada mudou durante a compilação")
    listed = [release, sources, *bundles.values(), *sorted((out / "images").glob("*"))]
    sums = "".join(f"{fi.sha256_file(f)}  {f.relative_to(out)}\n" for f in listed)
    (out / "SHA256SUMS").write_text(sums)
    print(sums, end="")
    return release


def load_sources(path):
    try:
        record = json.loads(Path(path).read_bytes(), object_pairs_hook=fi.unique)
        if record["kind"] != "fleet-sources" or not all(isinstance(i["sha256"], str) for i in record["files"].values()):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Refused("sources.json não suportado")
    return record


def listing(label, names, limit=12):
    """Uma linha por ficheiro até ao limite. A lista completa fica em --json."""
    for name in names[:limit]:
        print(f"  {label} {name}")
    if len(names) > limit:
        print(f"  {label} … e mais {len(names) - limit}")


def show_check(r):
    print(f"{r['files']} ficheiros, árvore {r['treeSha256']}")
    if r["git"]:
        g = r["git"]
        print(f"commit {g['commit'][:12]}: {g['committed']} iguais, {len(g['modified'])} alterados, "
              f"{len(g['untracked'])} por acrescentar, {len(g['ignored'])} ignorados")
        folders = {}
        for name in g["modified"] + g["untracked"] + g["ignored"]:
            key = "/".join(Path(name).parts[:-1][:2]) or "."
            folders[key] = folders.get(key, 0) + 1
        for key, count in sorted(folders.items()):
            print(f"  fora do commit: {key} ({count})")
    for w in r["warnings"]:
        print(f"AVISO: {w}")
    for p in r["problems"]:
        print(f"PROBLEMA: {p}")
    print("pronta para congelar" if r["ready"] else "NÃO pronta")


def show_diff(r):
    b, c = r["base"], r["candidate"]
    print(f"de {b['version']} {b['target']} ({'instalada' if b['origin'] == 'installed' else 'pacote'}) "
          f"para {c['version'] or 'checkout'}")
    print(f"CLI: {r['cli']}")
    for label, group in (("Go", r["go"]), ("pacote", r["package"]), ("adaptador", r["adapters"])):
        if group:
            print(f"{label}: {len(group['added'])} novos, {len(group['changed'])} alterados, {len(group['removed'])} retirados")
            for mark, key in (("+", "added"), ("~", "changed"), ("-", "removed")):
                listing(mark, group[key], 60)
    for w in r["warnings"]:
        print(f"AVISO: {w}")
    for p in b["problems"]:
        print(f"PROBLEMA: versão instalada: {p}")
    print("diferente" if r["different"] else "igual")


def main(argv=None):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    p = argparse.ArgumentParser(description="Compila e empacota uma versão a partir de uma cópia congelada.")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="congelar, compilar, empacotar e criar o manifesto comum")
    b.add_argument("out", help="pasta nova fora do checkout")
    b.add_argument("--version", required=True)
    b.add_argument("--no-images", action="store_true")
    b.add_argument("--channel-authority", help="chave pública de verificação do canal, em hexadecimal")
    b.add_argument("--channel-destination", action="append", default=[], help="destino HTTPS estável do canal, repetir 2 a 4 vezes")
    b.add_argument("--staged-fleet", action="store_true", help="transportar a CLI comprimida em ficheiro privado em vez de variáveis")
    b.add_argument("--channel-t3", action="store_true", help="instalar também o T3 fixado na imagem Anthropic")
    b.add_argument("--rebuild", action="store_true", help="compilar e empacotar duas vezes e comparar")
    b.add_argument("--jobs", type=int, default=3, help="compilações Go em paralelo")
    d = sub.add_parser("drift", help="comparar o checkout com sources.json de uma versão")
    d.add_argument("sources")
    k = sub.add_parser("check", help="confirmar que o checkout tem tudo e o que falta no Git, sem compilar")
    k.add_argument("--committed", action="store_true", help="recusar ficheiros fora do commit atual")
    k.add_argument("--json", action="store_true")
    f = sub.add_parser("diff", help="comparar a versão instalada ou um pacote com a candidata, sem alterar nada")
    f.add_argument("--prefix", help="prefixo da versão instalada")
    f.add_argument("--from", dest="base", help="pacote de partida, em vez da versão instalada")
    f.add_argument("--from-sha256")
    f.add_argument("--sources", help="sources.json da versão de partida, para comparar as fontes Go")
    f.add_argument("--to", help="pacote candidato, em vez do checkout")
    f.add_argument("--to-sha256")
    f.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    try:
        if a.cmd == "build":
            build(a.out, a.version, not a.no_images, a.rebuild, a.jobs,
                  channel_authority=a.channel_authority, destinations=a.channel_destination,
                  staged=a.staged_fleet, t3=a.channel_t3)
            return 0
        if a.cmd == "check":
            result = check(ROOT, a.committed)
            print(json.dumps(result, indent=2)) if a.json else show_check(result)
            return 0 if result["ready"] else 5
        if a.cmd == "diff":
            base, origin = read_base(a.prefix, a.base, a.from_sha256)
            result = compare(ROOT, base, origin, load_sources(a.sources) if a.sources else None, a.to, a.to_sha256)
            print(json.dumps(result, indent=2)) if a.json else show_diff(result)
            return 5 if result["different"] or result["base"]["problems"] else 0
        record = load_sources(a.sources)
        result = drift(ROOT, record["files"])
        for label, names in result.items():
            for name in names:
                print(f"{label}: {name}")
        print("diferente" if any(result.values()) else f"igual a {record['version']}")
        return 5 if any(result.values()) else 0
    except (Refused, ValueError, OSError, subprocess.SubprocessError) as e:
        reason = clean(e)
        if getattr(a, "json", False):
            print(json.dumps({"format": 1, "kind": "fleet-refused", "reason": reason}, indent=2))
        print(f"recusado: {reason}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

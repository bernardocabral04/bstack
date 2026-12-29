"""Cria uma configuração privada fora do repositório, com uma credencial por emissor."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit


def write_private(path, value):
    with open(path, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
        json.dump(value, file, indent=2)
        file.write("\n")


def generate(folder, origin, readers, names):
    url = urlsplit(origin)
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
            or url.path not in ("", "/") or url.query or url.fragment or url.port == 0):
        raise ValueError("Indica só a origem HTTPS do serviço.")
    if not names or len(set(names)) != len(names) or not all(re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", n) for n in names):
        raise ValueError("Indica nomes de máquina válidos e distintos.")
    if not readers or not all(r.strip() for r in readers):
        raise ValueError("Indica pelo menos um leitor.")
    folder = folder.resolve()
    if Path(__file__).resolve().parents[1] in (folder, *folder.parents):
        raise ValueError("Guarda a configuração fora do repositório.")
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    machines = []
    for name in names:
        token = secrets.token_urlsafe(32)
        machines.append({"id": name, "name": name, "tokenSHA256": hashlib.sha256(token.encode()).hexdigest()})
        write_private(folder / ("sender-" + name + ".json"), {"origin": origin, "token": token})
    write_private(folder / "collector.json", {"readers": readers, "machines": machines})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--reader", action="append", required=True)
    parser.add_argument("machines", nargs="+")
    args = parser.parse_args()
    generate(args.output, args.origin, args.reader, args.machines)

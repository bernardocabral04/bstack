"""Recetor local atrás de Tailscale Serve. Só guarda a última amostra de cada emissor."""

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import re
import threading
import time


PERCENTAGES = {"cpuPercent", "cpuPressurePercent", "memoryPressurePercent", "diskPressurePercent"}
RATES = {"receivedBytesPerSecond", "sentBytesPerSecond", "diskReadBytesPerSecond", "diskWriteBytesPerSecond"}
CAPACITIES = (("usedMemoryBytes", "totalMemoryBytes"), ("freeDiskBytes", "totalDiskBytes"),
              ("usedSwapBytes", "totalSwapBytes"))
PRESSURE_LEVELS = {"cpuPressureEstimate": "cpuPressurePercent", "diskPressureEstimate": "diskPressurePercent",
                   "memoryPressure": "memoryPressurePercent"}
METRICS = PERCENTAGES | RATES | set().union(*CAPACITIES) | set(PRESSURE_LEVELS)
ICONS = ("server", "cloud", "linux", "desktop", "laptop", "mac-mini", "mac-studio")
MAX_BODY = 4096


def valid_sample(data):
    if not isinstance(data, dict) or not data.keys() & METRICS or data.keys() - (METRICS | {"icon"}):
        return False
    if "icon" in data and data["icon"] not in ICONS:
        return False
    for field in data.keys() & (PERCENTAGES | RATES):
        value = data[field]
        limit = 100 if field in PERCENTAGES else 10**15
        if type(value) not in (int, float) or not 0 <= value <= limit or not math.isfinite(value):
            return False
    for part_key, total_key in CAPACITIES:
        if part_key not in data and total_key not in data:
            continue
        part, total = data.get(part_key), data.get(total_key)
        if type(part) is not int or type(total) is not int or not 0 <= part <= total < 2**64:
            return False
        if total == 0 and total_key != "totalSwapBytes":
            return False
    for level, percent in PRESSURE_LEVELS.items():
        if level in data and (data[level] not in ("normal", "warning", "critical") or percent in data):
            return False
    return True


class Collector:
    """A identidade vem da credencial, nunca do corpo enviado pela máquina."""

    def __init__(self, config, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.latest = {}
        self.readers = set(config["readers"])
        if not self.readers or not all(isinstance(s, str) and s.strip() for s in self.readers):
            raise ValueError("É necessário indicar os leitores autorizados.")
        self.names = {}
        self.tokens = {}
        for machine in config["machines"]:
            key, name, digest = machine["id"], machine["name"], machine["tokenSHA256"]
            if not (re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", key) and name.strip()
                    and name.isprintable() and len(name.encode()) <= 256
                    and re.fullmatch(r"[a-f0-9]{64}", digest)):
                raise ValueError("Configuração de máquina inválida.")
            if key in self.names or digest in self.tokens:
                raise ValueError("Identificador ou credencial repetidos.")
            self.names[key] = name
            self.tokens[digest] = key

    def identify(self, authorization):
        if not authorization.startswith("Bearer "):
            return None
        digest = hashlib.sha256(authorization[7:].encode()).hexdigest()
        return self.tokens.get(digest)

    def receive(self, key, body):
        if key not in self.names or len(body) > MAX_BODY:
            return False
        try:
            sample = json.loads(body)
        except (ValueError, RecursionError):
            return False
        if not valid_sample(sample):
            return False
        with self.lock:
            self.latest[key] = (self.clock(), sample)
        return True

    def snapshot(self):
        rows = []
        with self.lock:
            now = self.clock()
            for key, name in self.names.items():
                row = {"id": key, "name": name}
                if key in self.latest:
                    received, sample = self.latest[key]
                    row["ageSeconds"] = int(now - received)
                    if row["ageSeconds"] < 45:
                        row.update(sample)
                    elif "icon" in sample:
                        row["icon"] = sample["icon"]
                rows.append(row)
        return {"machines": rows}


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        # Os registos de pedidos não devem guardar nomes, caminhos nem endereços.
        pass

    def reply(self, status, data=None):
        body = b"" if data is None else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        if self.path != "/v1/resources":
            return self.reply(404)
        logins = self.headers.get_all("Tailscale-User-Login", [])
        if len(logins) != 1 or logins[0] not in self.server.collector.readers:
            return self.reply(403)
        self.reply(200, self.server.collector.snapshot())

    def do_POST(self):
        if self.path != "/v1/sample":
            return self.reply(404)
        key = self.server.collector.identify(self.headers.get("Authorization", ""))
        if key is None:
            return self.reply(403)
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,5}", lengths[0]):
            return self.reply(400)
        size = int(lengths[0])
        if size > MAX_BODY:
            return self.reply(413)
        if self.headers.get_content_type() != "application/json":
            return self.reply(415)
        body = self.rfile.read(size)
        if len(body) != size or not self.server.collector.receive(key, body):
            return self.reply(400)
        self.reply(204)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    collector = Collector(json.loads(args.config.read_bytes()))
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.collector = collector
        server.serve_forever()

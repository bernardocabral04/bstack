"""Uma instalação fictícia do CPA em pastas temporárias: configuração, pools, contas e Keepers."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import runpy
import sqlite3
import sys
import tempfile
import types
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
SERVER = "cpa-server"
ALIAS = "cpa-alias"
# O fuso de quem testa não entra nos testes: cada um diz o seu, e sem ele vale o UTC.
os.environ.pop("CPA_TIMEZONE", None)

try:
    import yaml  # noqa: F401
    MODULES = {}
except ImportError:
    # Sem o PyYAML, a configuração do pool lê-se como JSON, que também é YAML.
    MODULES = {"yaml": types.SimpleNamespace(safe_load=json.loads)}


def load(command):
    return runpy.run_path(str(SCRIPTS / command))


@contextmanager
def home():
    """Troca a pasta pessoal por uma pasta temporária, ainda sem configuração."""
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        with patch.dict(os.environ, HOME=str(root)), patch.dict(sys.modules, MODULES):
            yield root


def configure(root, data, mode=0o600):
    path = root / ".config/cpa-management/config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    path.chmod(mode)
    return path


def client(root, pools=("alpha", "beta-2")):
    return configure(root, {"server": SERVER, "ssh": ALIAS, "pools": list(pools)})


def add_pool(root, name, port, accounts=()):
    """Cria um pool em pastas sem relação com o nome e devolve a sua entrada da configuração."""
    base = root / "srv" / ("pool-of-" + name)
    auth = base / "auth"
    keeper = root / "keepers" / (name + "-history")
    auth.mkdir(parents=True)
    (keeper / "data").mkdir(parents=True)
    for filename, record in accounts:
        (auth / filename).write_text(json.dumps(record))
    (base / "config.yaml").write_text(json.dumps({
        "server": {"host": "localhost", "port": port}, "oauth": {"auth-dir": str(auth)},
        "routing": {"strategy": "round-robin", "session-affinity": True}}))
    (keeper / ".env").write_text(f"CPA_BASE_URL=http://localhost:{port}\nCPA_MANAGEMENT_KEY=test\n")
    with closing(sqlite3.connect(keeper / "data/app.db")) as db:
        db.executescript("""
            CREATE TABLE usage_identities (id, identity, provider, file_name, is_deleted);
            CREATE TABLE usage_events (provider, auth_index, model, failed, total_tokens, timestamp,
                                       status_code, request_id, execution_id, trace_id);
            CREATE TABLE usage_events_archive (provider, auth_index, model, failed, total_tokens, timestamp,
                                               status_code, request_id, execution_id, trace_id);
            CREATE TABLE quota_cycles (id, auth_index, quota_key, window_seconds, reset_at, last_observed_at);
            CREATE TABLE quota_percent_segments (id, cycle_id, last_observed_at, remaining_percent);
        """)
    return {"name": name, "config": str(base / "config.yaml"), "keeper": str(keeper),
            "unit": "unit-of-" + name + ".service"}


def server(root, pools):
    return configure(root, {"server": SERVER, "pools": pools})


def systemd(state="active"):
    """O falso do systemctl: regista as unidades perguntadas e responde sempre o mesmo estado."""
    asked = []

    def run(command, **options):
        asked.append(command)
        return types.SimpleNamespace(stdout=state + "\n", returncode=0)

    return asked, run


def ssh(report, code=0, errors=""):
    """O falso do SSH: regista o comando e responde o relatório que o servidor daria."""
    sent = []

    def run(command, **options):
        sent.append(command)
        return types.SimpleNamespace(stdout=json.dumps(report), stderr=errors, returncode=code)

    return sent, run

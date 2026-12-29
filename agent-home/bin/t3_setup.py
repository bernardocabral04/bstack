"""Plan local T3 integration without reading the server's settings or credentials."""
from pathlib import Path
import json
import re
import shutil
import subprocess

import agy_adapter
import native_plugins
import workspace_adapter

BIN = Path(__file__).resolve().parent
ADAPTERS = {"codex": "agent-home-codex", "claude": "agent-home-claude",
            "opencode": "opencode-plugin.js", "agy": "t3/agy"}


def catalogs(active, apply=False):
    changed = []
    if "claude" in active:
        # Keep additional workspaces that T3 has already registered.
        state = workspace_adapter.STATE / "installed_plugins.json"
        entries = native_plugins.Plan().read_json(state).get("plugins", {})
        roots = {row["projectPath"] for key, rows in entries.items() if key.endswith("@inline")
                 for row in rows if row.get("scope") == "project"}
        if workspace_adapter.claude_catalog(roots, apply):
            changed.append("claude")
    if "agy" in active and agy_adapter.publish(apply):
        changed.append("agy")
    return changed


def probe(active):
    cli = shutil.which("t3")
    if not cli:
        raise ValueError("Install T3 Code and put t3 on PATH.")
    version = subprocess.check_output([cli, "--version"], text=True, timeout=15).strip()
    if not re.fullmatch(r"t3 v?\d+\.\d+\.\d+(?:[-+][\w.-]+)?", version):
        raise ValueError("Unexpected t3 --version output. Check your T3 Code installation.")
    print(version)
    for name in active:
        path = BIN / ADAPTERS[name]
        if not path.is_file():
            raise ValueError(f"Missing adapter: {path}")
        if name == "opencode":
            config = json.dumps({"plugins": [str(BIN)]})
            print(f"OPENCODE_CONFIG_CONTENT={config}")
        else:
            print(f"{name} · {path}")
    print(f"AGENT_HOME_DIR={workspace_adapter.ROOT}")
    if "claude" in active:
        print(f"CLAUDE_CODE_PLUGIN_CACHE_DIR={workspace_adapter.STATE}")

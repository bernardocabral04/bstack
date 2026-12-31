"""Private smoke adapter. Only the exact stand-in and the disposable smoke HOME are accepted."""
import os
from pathlib import Path
import stat
import sys

HERE = Path(__file__).resolve().parent
TESTS = HERE


def install(home, release):
    home = Path(home)
    source = (Path(release) / "adapters/anthropic").resolve(strict=True)
    st = home.lstat()
    if not (home.is_absolute() and home == home.resolve() and stat.S_ISDIR(st.st_mode)
            and st.st_uid == os.getuid() and not st.st_mode & 0o077 and home != Path.home().resolve()):
        raise ValueError("private_disposable_home_required")
    script = home / "test-anthropic"
    body = f"""#!{sys.executable} -IB
import json
import os
from pathlib import Path
import sys

home = Path({str(home)!r})
if not __debug__ or len(sys.argv) != 1 or Path.home().resolve() != home:
    raise SystemExit(2)
os.environ["FLEET_CLI_ONLY"] = "1"
os.environ.pop("FLEET_ANTHROPIC_CONFIG", None)
sys.path[:0] = [{str(source)!r}, {str(TESTS)!r}]
from fleet_anthropic import cli, config
from anthropic_double import Adapter, check_client
assert Path(cli.__file__).resolve().parent.parent == Path({str(source)!r})
config_path = home / config.DEFAULT_PATH
raw = json.loads(config_path.read_bytes())
for target in raw["targets"].values():
    if "cli" in target:
        spec = target["cli"]
        assert set(spec) == {{"path", "version", "configDir", "account", "organization", "replies", "create"}}
        check_client(home, Path(spec["path"]))
out = cli.handle(sys.stdin.buffer.read(1 << 20), adapter_factory=Adapter)
print(json.dumps(out, separators=(",", ":")))
"""
    with script.open("x", encoding="utf-8") as out:
        out.write(body)
    script.chmod(0o700)
    return script

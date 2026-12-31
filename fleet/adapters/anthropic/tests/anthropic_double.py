"""An explicitly injected sender for the offline fixtures only. Not a distribution entry point."""
from functools import partial
import http.client
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

if __name__ == "__main__":
    os.environ["FLEET_CLI_ONLY"] = "1"
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from fake_claude import FakeClaude
from fake_cli import CLIENT
from fleet_anthropic import actions, cli, commands, config, handoff, routine


def check_client(home, path):
    if (path != home / "client/claude" or path.resolve() != path or not path.is_file()
            or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o022
            or path.read_bytes() != (CLIENT % sys.executable).encode()):
        raise ValueError("synthetic_client_required")


class FakeEmitter:
    @staticmethod
    def post(client, args, *, text, timeout, cwd=None):
        check_client(client.cli.home, client.cli.path)
        return subprocess.run([str(client.cli.path), *args], input=text, capture_output=True, text=True,
                              errors="replace", timeout=timeout, cwd=cwd or client.cwd, env=client.environ(),
                              start_new_session=True)

    @staticmethod
    async def click(ui, target):
        if not isinstance(ui.chrome, FakeClaude):
            raise ValueError("synthetic_browser_required")
        await ui.call("browser_click", target=target)

    @staticmethod
    def connect(timeout):
        link = routine.connect(timeout)
        if not (isinstance(link, Mock) or type(link) is http.client.HTTPConnection and link.host == "127.0.0.1"):
            raise ValueError("loopback_or_mock_required")
        return link

    async def routine(self, spec, marker, mark, timeout):
        return await routine.fire(spec, marker, mark, timeout, emitter=self)

    @staticmethod
    def handoff(client, path, text):
        check_client(client.home, client.path)
        handoff._write(path, text)


class Adapter(actions.Adapter):
    def __init__(self, cfg, **options):
        super().__init__(cfg, emitter=FakeEmitter(), **options)


def main():
    home = Path.home().resolve()
    check_client(home, home / "client/claude")
    for target in config.load().targets.values():
        if target.cli:
            check_client(home, target.cli.path)
    fake = FakeEmitter()
    if len(sys.argv) > 1:
        entries = {name: (partial(op, emitter=fake), low, high)
                   for name, (op, low, high) in commands.COMMANDS.items() if name in ("handoff", "check")}
        with patch.dict(commands.COMMANDS, entries):
            return commands.run(sys.argv[1:])
    with patch.object(cli, "handle", partial(cli.handle, adapter_factory=Adapter)):
        return cli.main()


if __name__ == "__main__":
    sys.exit(main())

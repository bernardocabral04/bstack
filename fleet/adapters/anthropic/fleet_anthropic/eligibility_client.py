"""Read the configured, pinned Claude Code client. No login, session management or operator overrides."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import tempfile
import time

from . import config, usage
from .protocol import Stop, blocked

VERSION = "2.1.346"
PROFILE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
# downloads.claude.ai/claude-code-releases/2.1.346/manifest.json, signature verified with
# 31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE. A version string alone is not sufficient.
DIGESTS = {
    ("Linux", "x86_64"): "b76dfbed1b73751a5485bb8d44ea15325854909ac82010a77143b6210c220d06",
    ("Darwin", "arm64"): "65f4f3b6c732e4207d2aec33a56242f7d56174de531c76ac7ac5af402dc62136",
}
MANAGED = (Path("/etc/claude-code"), Path("/Library/Application Support/ClaudeCode"),
           Path("/Library/Managed Preferences/com.anthropic.claudecode.plist"))
EXTENSIONS = ("settings.json", "settings.local.json", "settings.d", "settings.local.d", "managed-settings.json",
              "managed-settings.d", "managed-mcp.json", "commands", "hooks", "skills", "agents", ".mcp.json",
              "plugins", "workflows", "rules", "agent-memory", "output-styles", "themes", "keybindings.json",
              "CLAUDE.md", "CLAUDE.local.md")
DISABLED = ("NONESSENTIAL_TRAFFIC", "TERMINAL_TITLE", "CLAUDE_MDS", "BUNDLED_SKILLS", "CRON", "AUTO_MEMORY",
            "BACKGROUND_TASKS", "FILE_CHECKPOINTING", "AGENT_PROGRESS_SUMMARIES", "AGENT_VIEW",
            "OFFICIAL_MARKETPLACE_AUTOINSTALL")
MAX_BYTES = 1 << 20


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError
    return result


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def settings(name):
    """Read only the requested profile. The launcher passes a name, never a path or a fallback."""
    home = Path.home().resolve()
    profile = os.environ.get("FLEET_PROVIDER_PROFILE")
    if profile is not None and not PROFILE.fullmatch(profile):
        blocked("config_invalid")
    default = home / config.DEFAULT_PATH
    path = default if profile is None else default.with_name(f"anthropic-{profile}.json")
    try:
        if path.resolve() != path or path.is_relative_to(config.CHECKOUT):
            blocked("config_not_private")
        for folder in (path.parent, path.parent.parent):
            config._owned(folder, directory=True)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as file:
            info = os.fstat(file.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                    or info.st_nlink != 1 or not 0 < info.st_size <= 65536):
                blocked("config_insecure")
            raw = file.read(65537)
            if len(raw) != info.st_size or _stamp(info) != _stamp(path.lstat()):
                blocked("config_changed")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(data, dict) or type(data.get("version")) is not int:
            blocked("config_invalid")
        cli = config.parse(data, home, {"FLEET_CLI_ONLY":"1"}).target(name).cli
        folder = data["targets"][name]["cli"]["configDir"]
        if (home / folder[2:] if folder.startswith("~/") else Path(folder)) != cli.configDir:
            blocked("config_not_private")
        return cli, raw, _stamp(info), path
    except FileNotFoundError:
        blocked("config_missing")
    except OSError:
        blocked("config_insecure")
    except (ValueError, RecursionError, RuntimeError, OverflowError):
        blocked("config_invalid")


def _pin(cli):
    if cli.version != VERSION:
        blocked("cli_version_mismatch")
    try:
        profile = cli.configDir.lstat()
        if (not stat.S_ISDIR(profile.st_mode) or profile.st_uid != os.getuid() or profile.st_mode & 0o077
                or cli.configDir.resolve() != cli.configDir):
            blocked("cli_insecure")
        with os.fdopen(os.open(cli.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
            info = os.fstat(file.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022
                    or not os.access(cli.path, os.X_OK)):
                blocked("cli_insecure")
            digest = hashlib.sha256()
            for chunk in iter(lambda: file.read(1 << 20), b""):
                digest.update(chunk)
            if (DIGESTS.get((platform.system(), platform.machine())) != digest.hexdigest()
                    or _stamp(info) != _stamp(cli.path.lstat())):
                blocked("cli_digest_unconfirmed")
        return _stamp(info), profile.st_dev, profile.st_ino
    except FileNotFoundError:
        blocked("cli_missing")
    except OSError:
        blocked("cli_insecure")


def _isolated(folder):
    # Inspect only entry metadata. Never follow a plugins link or walk a skills directory.
    for path in (*MANAGED, *(folder / entry for entry in EXTENSIONS)):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            pass
        blocked("usage_isolation_unconfirmed")
    try:
        login = (folder / ".credentials.json").lstat()
    except FileNotFoundError:
        pass  # The macOS client can use the Keychain. Only the official client reads credentials.
    except OSError:
        blocked("cli_credentials_exposed")
    else:
        if (not stat.S_ISREG(login.st_mode) or login.st_uid != os.getuid() or login.st_mode & 0o077
                or login.st_nlink != 1):
            blocked("cli_credentials_exposed")


class Client:
    def __init__(self, name, original, deadline):
        self.name, self.original, self.deadline = name, original, deadline
        self.cli = original[0]
        self.pin = _pin(self.cli)

    def verify(self):
        try:
            if settings(self.name) != self.original:
                blocked("config_changed")
        except Stop:
            blocked("config_changed")
        try:
            info, folder = self.cli.path.lstat(), self.cli.configDir.lstat()
            if (self.pin != (_stamp(info), folder.st_dev, folder.st_ino)
                    or folder.st_mode & 0o077 or self.cli.configDir.resolve() != self.cli.configDir):
                blocked("cli_digest_unconfirmed")
        except OSError:
            blocked("cli_digest_unconfirmed")
        _isolated(self.cli.configDir)

    def _read(self, arguments, timeout):
        arguments = tuple(arguments)
        if arguments not in (("--version",), ("auth", "status", "--json"), usage.ARGS):
            blocked("usage_isolation_unconfirmed")
        self.verify()
        # Leave time for subprocess.run to kill and reap a timed-out client before
        # the outer SIGALRM. Two simultaneous timeouts can interrupt that cleanup.
        remaining = self.deadline - time.monotonic() - 0.5
        if remaining <= 0:
            raise TimeoutError
        with tempfile.TemporaryDirectory(prefix="fleet-eligibility-") as directory:
            # Even a local /usage can create a plugin root. Keep it out of the checked profile.
            env = dict(HOME=directory, TMPDIR=directory, CLAUDE_CONFIG_DIR=str(self.cli.configDir),
                       CLAUDE_CODE_PLUGIN_CACHE_DIR=os.path.join(directory, "plugin-cache"),
                       PATH="/usr/bin:/bin:/usr/sbin:/sbin", LANG="C.UTF-8", DISABLE_AUTOUPDATER="1",
                       DISABLE_UPDATES="1", CLAUDE_CODE_RESTRICTED="1", DISABLE_LOGIN_COMMAND="1",
                       DISABLE_LOGOUT_COMMAND="1", CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS="1",
                       CLAUDE_CODE_SAFE_MODE="1", ENABLE_CLAUDEAI_MCP_SERVERS="false")
            env.update({"CLAUDE_CODE_DISABLE_" + key: "1" for key in DISABLED})
            # Stay in the doctor's process group, so cancellation also reaches the official client.
            try:
                result = subprocess.run([str(self.cli.path), *arguments], cwd=directory, env=env, text=True,
                                        encoding="utf-8", stdin=subprocess.DEVNULL, capture_output=True,
                                        timeout=min(timeout, remaining), start_new_session=False)
            except (TimeoutError, subprocess.TimeoutExpired):
                # The outer alarm can fire during a second read at the same deadline.
                # No client result is available, so discard this attempt immediately.
                raise
            except (OSError, ValueError, subprocess.SubprocessError):
                self.verify()
                raise
            self.verify()
            return result

    def version(self):
        try:
            result = self._read(["--version"], 4)
        except (OSError, ValueError, subprocess.SubprocessError):
            blocked("cli_unavailable")
        if result.returncode or result.stderr or result.stdout.strip() != VERSION + " (Claude Code)":
            blocked("cli_version_mismatch")

    def account(self):
        try:
            result = self._read(["auth", "status", "--json"], 5)
            if len(result.stdout) > 65536 or result.stderr:
                blocked("cli_status_unexpected")
            status = json.loads(result.stdout, object_pairs_hook=_unique)
            if not isinstance(status, dict):
                blocked("cli_status_unexpected")
            if result.returncode or status.get("loggedIn") is not True or status.get("authMethod") != "claude.ai":
                blocked("cli_login_required")
            if status.get("apiProvider") != "firstParty":
                blocked("provider_unconfirmed")
            if status.get("configDirectory") != str(self.cli.configDir):
                blocked("cli_config_mismatch")
            if (str(status.get("email", "")).casefold() != self.cli.account.casefold()
                    or status.get("orgId") != self.cli.organization):
                blocked("cli_account_mismatch")
            expiry = status.get("loginExpiresAt")
            if expiry is not None:
                ends = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
                if ends.tzinfo is None:
                    blocked("cli_status_unexpected")
                if ends <= datetime.now(timezone.utc):
                    blocked("cli_login_expired")
            return status.get("subscriptionType"), expiry
        except (OSError, ValueError, TypeError, AttributeError, RecursionError, OverflowError, subprocess.SubprocessError):
            blocked("cli_status_unexpected")

    def quota(self):
        try:
            result = self._read(usage.ARGS, 12)
        except (OSError, ValueError, subprocess.SubprocessError):
            blocked("quota_unconfirmed")
        if result.stderr or len(result.stdout) > MAX_BYTES:
            blocked("quota_unconfirmed")
        return result

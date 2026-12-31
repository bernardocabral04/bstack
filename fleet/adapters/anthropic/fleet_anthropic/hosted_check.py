"""Run the approved command of check.json on a throwaway copy of project/, with no network, no root and no other process
in sight. Prints one line. If any part of that isolation is missing, the command does not run.
"""
import base64
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib

NOBODY = 65534
WRAP = ["unshare", "--net", "--ipc", "--uts", "--pid", "--fork", "--kill-child", "--mount-proc", "--",
        "setpriv", f"--reuid={NOBODY}", f"--regid={NOBODY}", "--clear-groups", "--no-new-privs", "--inh-caps=-all",
        "--bounding-set=-all", "--"]
# Runs inside the same wrapper as the command, and names the first thing that is not as expected.
PROBE = r'''
import os, re, socket, sys
def reachable():
    with socket.socket() as link:
        link.settimeout(2)
        return link.connect_ex(("1.1.1.1", 443)) == 0
def writable(path):
    try:
        os.close(os.open(os.path.join(path, "probe"), os.O_CREAT | os.O_WRONLY)); return True
    except OSError:
        return False
rows = dict(re.findall(r"^(\w+):\s*(\S+)", open("/proc/self/status").read(), re.M))
found = [name for name, bad in (
    ("user", 0 in (os.getuid(), os.geteuid(), os.getgid()) or os.getgroups() != []),
    ("capabilities", any(int(rows[key], 16) for key in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"))),
    ("privileges", rows["NoNewPrivs"] != "1"),
    ("processes", len([name for name in os.listdir("/proc") if name.isdigit()]) > 3),
    ("interfaces", [name for _, name in socket.if_nameindex()] != ["lo"]),
    ("network", reachable()),
    ("repository", writable(sys.argv[1]) or writable(os.path.join(sys.argv[1], ".git"))),
    ("folder", not writable("."))) if bad]
print(found[0] if found else "isolated")
'''
MOST = 64 << 20


def limits():
    resource.setrlimit(resource.RLIMIT_FSIZE, (MOST, MOST))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def run(argv, box, seconds, wrap):
    """(result, output). Everything the command starts dies with it."""
    log = box / "output"
    env = {"PATH": f"{box}/bin:{search_path()}", "HOME": str(box / "home"), "TMPDIR": str(box / "tmp"), "LANG": "C.UTF-8", "CI": "1"}
    with log.open("wb") as out:
        try:
            child = subprocess.Popen([*wrap, *argv], cwd=box / "project", env=env, stdin=subprocess.DEVNULL, stdout=out,
                                     stderr=subprocess.STDOUT, start_new_session=True, preexec_fn=limits)
        except OSError:
            return "not_started", b""
        try:
            code = child.wait(seconds)
        except subprocess.TimeoutExpired:
            code = None
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        child.wait()
    result = "timeout" if code is None else f"exit{code}" if code >= 0 else f"signal{-code}"
    return result, log.read_bytes()


def session_path():
    try:
        rows = Path(f"/proc/{os.getppid()}/environ").read_bytes().decode(errors="replace").split("\0")
        return next((row[5:] for row in rows if row.startswith("PATH=")), "")
    except OSError:
        return ""


def search_path():
    """The PATH of the session, without folders that this user may not read."""
    kept = [name for name in session_path().split(":") if name.startswith("/") and not name.startswith(("/root", "/home"))]
    return ":".join(dict.fromkeys([*kept, "/usr/local/bin", "/usr/bin", "/bin"]))


def closed(path):
    """Another user cannot run this file, for itself or for a folder above it."""
    return not path.stat().st_mode & 0o005 == 0o005 or any(not folder.stat().st_mode & 0o001 for folder in path.parents)


def bring(name, folder):
    """A tool installed for root only, such as Bun, is copied for this run. One file: its own libraries do not follow."""
    found = shutil.which(name, path=session_path())
    if found and closed(real := Path(found).resolve()):
        shutil.copyfile(real, folder / name)
        (folder / name).chmod(0o755)


def unpack(archive, project):
    """Dependencies that came with the approved commit. `filter` refuses a path or a link that leaves the folder."""
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        for owner in {member.name.partition("node_modules/")[0] if "node_modules/" in member.name else None for member in members}:
            # The project itself or one of its workspaces, and never on top of something that was approved as code.
            if owner is None or owner.startswith("/") or ".." in owner.split("/") or (owner and not (project / owner / "package.json").is_file()) \
                    or (project / owner / "node_modules").exists():
                raise ValueError("dependencies_unexpected")
        tar.extractall(project, members, filter="data")


def tail(data):
    """The end of the output, packed so that its text cannot be read as an instruction on the way."""
    size = 6000
    while True:
        text = base64.urlsafe_b64encode(zlib.compress(data[-size:], 9)).decode()
        if len(text) <= 2400:
            return text
        size = size * 3 // 4


def line(**fields):
    return "FLEET_CHECK " + ";".join(f"{name}={value}" for name, value in fields.items())


def check(root, wrap=WRAP, probe=PROBE):
    plan = json.loads((root / "check.json").read_bytes())
    with tempfile.TemporaryDirectory(prefix="fleet-check-") as name:
        box = Path(name)
        shutil.copytree(root / "project", box / "project")
        for path in plan.get("executable", []):
            (box / "project" / path).chmod(0o755)
        if (root / "dependencies.tar.gz").exists():
            unpack(root / "dependencies.tar.gz", box / "project")
        for extra in ("home", "tmp", "bin"):
            (box / extra).mkdir()
        bring(plan["command"][0], box / "bin")
        box.chmod(0o711)
        if os.getuid() == 0:
            for folder, folders, files in os.walk(box):
                for path in (folder, *(os.path.join(folder, item) for item in folders + files)):
                    os.chown(path, NOBODY, NOBODY, follow_symlinks=False)
            os.chown(box, 0, 0)
        result, output = run([sys.executable, "-ISB", "-c", probe, str(root)], box, 15, wrap)
        state = output.decode(errors="replace").strip()
        if result != "exit0" or state != "isolated":
            return line(isolation=state if state.isalpha() and len(state) < 20 else "unavailable", result="not_run")
        begun = time.monotonic()
        result, output = run(plan["command"], box, plan["seconds"], wrap)
        return line(isolation="ok", result=result, seconds=round(time.monotonic() - begun), bytes=len(output), tail=tail(output))


if __name__ == "__main__":
    print(check(Path.cwd()))

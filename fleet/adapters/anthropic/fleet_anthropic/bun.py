"""The bun-test-v1 workload: its fixed VM script and the receipt that binds the outcome.

The project travels as compressed base64 inside the quoted JSON argument, never as shell or prompt text.
The VM checks its SHA-256 before writing a file. Test output stays in the VM. Only numbers come back:
counts, the exit code and the position of failed tests, which the adapter maps to its own file list.
"""

from collections import namedtuple
import hashlib
import re

TASK = "bun-test-v1"
LIMIT = 30  # seconds for the whole bun test run, inside the coordinator's 90 second call
CODE = (r"bun_v[0-9]{1,3}-[0-9]{1,3}-[0-9]{1,3}_[et][0-9]{1,3}_[cr]_(?:x|[0-9]{1,4}p[0-9]{1,4}f[0-9]{1,4}s)_"
        r"(?:x|[0-9]{1,2}l[0-9]{1,5}(?:-[0-9]{1,2}l[0-9]{1,5}){0,7})_[0-9a-f]{64}")
# The VM reserved the receipt and then proved that bun test never started. It never will for this receipt.
NOT_STARTED = {"project_mismatch", "bun_missing", "bun_launch_failed"}

GUEST = r"""
if MODE != "bun" or sid != P["sid"] or boot != P["boot"] or eid() != P["eid"]:
    out("identity_mismatch")
E = eid()
if not P["seal"] or sealed() != P["seal"] or not http_ok() or image() != "ok":
    out("unavailable", E)
os.umask(0o077)
# Reserve the receipt before anything else: a duplicate delivery never runs the tests again.
try:
    (home / ("work-" + P["receipt"])).touch(exist_ok=False)
except FileExistsError:
    out("duplicate", E)
import base64, re, zlib
import xml.etree.ElementTree as ET
try:
    z = zlib.decompressobj()
    raw = z.decompress(base64.b64decode(P["data"], validate=True), 1 << 18)
    if not z.eof or hashlib.sha256(raw).hexdigest() != P["project"]:
        raise ValueError
    files = json.loads(raw)["files"]
except Exception:
    out("project_mismatch", E)
bun = shutil.which("bun")
if not bun:
    out("bun_missing", E)
tmp = Path(tempfile.mkdtemp(prefix="bun-", dir=home))
ver = p = end = None
counts = where = "x"
quiet = dict(stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    work, report = tmp / "project", tmp / "report.xml"
    for d in (work, tmp / "home", tmp / "tmp"):
        d.mkdir()
    for name, text in files:
        f = work / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(text.encode())
    quiet.update(cwd=work, env={"PATH": "/usr/bin:/bin", "HOME": str(tmp / "home"), "TMPDIR": str(tmp / "tmp"),
                                "LANG": "C.UTF-8", "CI": "1", "NO_COLOR": "1",
                                "BUN_RUNTIME_TRANSPILER_CACHE_PATH": "0"})
    bun = os.path.realpath(bun)
    ver = re.match(rb"(\d{1,3})\.(\d{1,3})\.(\d{1,3})", subprocess.run(
        [bun, "--version"], stdout=subprocess.PIPE, timeout=10, **quiet).stdout)
    if ver:
        p = subprocess.Popen([bun, "test", "--no-install", "--reporter=junit", "--reporter-outfile=%s" % report],
                             stdout=subprocess.DEVNULL, start_new_session=True, **quiet)
        try:
            code = p.wait(timeout=P["limit"])
            end = "e%d" % (code if code >= 0 else 128 - code)
        except subprocess.TimeoutExpired:
            end = "t124"
        # Background children of the tests end with them.
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        p.wait(timeout=10)
        try:
            if report.stat().st_size > 1 << 20:
                raise ValueError
            root = ET.parse(report).getroot()
            n, bad, skip = (min(9999, int(root.get(k))) for k in ("tests", "failures", "skipped"))
            names, at = [name for name, _ in files], []
            for case in root.iter("testcase"):
                if case.find("failure") is not None and case.get("file") in names and len(at) < 8:
                    at.append("%dl%d" % (names.index(case.get("file")), min(99999, int(case.get("line") or 0))))
            counts, where = "%dp%df%ds" % (max(0, n - bad - skip), bad, skip), "-".join(at) or "x"
        except Exception:
            counts = where = "x"
except Exception:
    pass
shutil.rmtree(tmp, ignore_errors=True)
if not ver:
    out("bun_missing", E)
if not p:
    out("bun_launch_failed", E)
if not end:
    out("bun_interrupted", E)
head = "bun_v%s_%s_%s_%s_%s" % (b"-".join(ver.groups()).decode(), end, "r" if tmp.exists() else "c", counts, where)
bound = ":".join(("fleet-bun-v1", P["receipt"], E, boot, P["project"], head))
print("FLEET_%s %s %s %s %s %s" % (P["kind"], P["marker"], sid, boot, E,
                                   head + "_" + hashlib.sha256(bound.encode()).hexdigest()))
"""

Outcome = namedtuple("Outcome", "status reason exit logs")


def outcome(q, project, files, code):
    """Check the receipt against this request and read the result. None when it proves nothing."""
    title = f"{TASK} project=sha256:{project}"
    if code in NOT_STARTED:
        return Outcome("failed", "launch_failed", None, f"{title}\nnot started: {code}")
    if not isinstance(code, str) or not re.fullmatch(CODE, code):
        return None
    head, seal = code.rsplit("_", 1)
    bound = ":".join(("fleet-bun-v1", q["receiptId"], q["environmentId"], q["bootId"], project, head))
    if hashlib.sha256(bound.encode()).hexdigest() != seal:
        return None
    _, version, end, residue, counts, where = head.split("_")
    exit_code = int(end[1:])
    at = [] if where == "x" else [tuple(map(int, item.split("l"))) for item in where.split("-")]
    if exit_code > 255 or any(index >= len(files) for index, _ in at):
        return None
    if end[0] == "t":
        status, reason = "failed", "time_limit"
    elif exit_code:
        status, reason = "failed", "exit_nonzero"
    elif counts == "x":
        # A test that calls process.exit(0) ends the run early. Without a report it is not a success.
        status, reason = "failed", "report_missing"
    else:
        status, reason = "succeeded", "verified"
    rows = [f"{title} bun={version[1:].replace('-', '.')} exit={exit_code} reason={reason}"]
    if counts != "x":
        rows.append("pass={} fail={} skip={}".format(*re.findall("[0-9]+", counts)))
    rows += [f"failed: {files[index]}:{line}" for index, line in at]
    if residue == "r":
        rows.append("residue: temporary folder left until the machine is destroyed")
    return Outcome(status, reason, exit_code, "\n".join([*rows, "receipt=" + code]))

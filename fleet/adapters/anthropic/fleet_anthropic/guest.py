"""Fixed commands sent to the Anthropic VM and the proof lines they print.

Everything that runs in the VM is this module's own text. The profile only selects entries from
the closed tables below. Values are validated before they reach the prompt and are passed as one
quoted JSON argument.
"""

import base64
from dataclasses import dataclass
import hashlib
import json
import re
import shlex

from . import bun
from .protocol import BOOT_ID, ENVIRONMENT_ID, failed

TOOLS = {"git": "git", "gh": "gh", "node": "node", "bun": "bun", "python": "python3", "uv": "uv",
         "go": "go", "docker": "docker", "chromium": "chromium", "jq": "jq", "curl": "curl",
         "ripgrep": "rg", "make": "make"}
AGENTS = {"claude": "claude", "codex": "codex"}
KINDS = ("ID", "BOOT", "RECOVER", "VERIFY", "STOP", "WORK", "CHANNEL")
CHANNEL_MODES = ("channel-key", "channel-open", "channel-discard", "channel-check")

SERVICE = r'''
if P.get("sid") and P["sid"] != sid:
    out("identity_mismatch")
def service_pid():
    # A PID can be reused even on the same boot. Check the original exec's
    # start ticks and arguments before trusting its port or signalling it.
    try:
        pid = int((home / "t3.pid").read_text())
        if pid <= 1 or boot == "-":
            return 0
        proc = Path("/proc") / str(pid)
        ticks = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
        if (home / "t3.start").read_text() != f"{boot} {pid} {ticks}":
            return 0
        args = (proc / "cmdline").read_bytes().split(b"\0")
        expected = [b"serve", b"--base-dir", os.fsencode(base), b"--host", b"127.0.0.1",
                    b"--port", str(P["port"]).encode(), b"--no-browser", b""]
        return pid if args[1:] == expected else 0
    except (OSError, ValueError, IndexError):
        return 0
def owns_port(pid):
    if not pid:
        return False
    try:
        endpoint = "0100007F:%04X" % P["port"]
        rows = Path("/proc/net/tcp").read_text().splitlines()[1:]
        sockets = {"socket:[%s]" % cols[9] for cols in map(str.split, rows)
                   if len(cols) > 9 and cols[1] == endpoint and cols[3] == "0A"}
        if len(sockets) != 1:
            return False
        for fd in (Path("/proc") / str(pid) / "fd").iterdir():
            try:
                if os.readlink(fd) in sockets:
                    return True
            except FileNotFoundError:
                continue
    except OSError:
        pass
    return False
class LocalOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None
def service_http():
    try:
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}), LocalOnly)
        with client.open("http://127.0.0.1:%d/" % P["port"], timeout=2) as r:
            if MODE in ("work", "bun") and not owns_port(service_pid()):
                return False
            return r.status == 200
    except Exception:
        return False
'''

GUEST = r'''
import hashlib, json, os, shutil, signal, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
P = json.loads(sys.argv[1])
MODE = P["mode"]
sid = hashlib.sha256(os.environ.get("CLAUDE_CODE_REMOTE_SESSION_ID", "").encode()).hexdigest()
try:
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
except OSError:
    boot = "-"
def out(code, eid="-"):
    if MODE != "serve":
        print("FLEET_%s %s %s %s %s %s" % (P["kind"], P["marker"], sid, boot, eid or "-", code))
    sys.exit(0 if code == "ok" or (MODE == "work" and code.startswith("git_") and len(code) == 68) else 3)
if os.environ.get("CLAUDE_CODE_REMOTE") != "true":
    out("not_remote")
if MODE == "id":
    out("ok")
home = Path.home() / ".local/share/fleet" / P["dir"]
base = home / "t3"
eid_file = base / "userdata" / "environment-id"
seal_file = home / "seal"
if home.is_symlink() or (home.exists() and home.stat().st_uid != os.getuid()):
    out("unsafe_state")
def http_ok():
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/" % P["port"], timeout=2) as r:
            return r.status == 200
    except Exception:
        return False
def eid():
    try:
        return eid_file.read_text().strip()
    except OSError:
        return ""
def sealed():
    try:
        return seal_file.read_text().strip()
    except OSError:
        return ""
def image():
    # The Fleet CLI must already be in the image: exact bytes and embedded default profile.
    if not P.get("image"):
        return "ok"
    path, digest, profile, *first_use = P["image"]
    f = Path(path)
    if f.is_symlink() or not f.is_file() or not os.access(f, os.X_OK):
        return "fleet_missing"
    if first_use and MODE in ("serve", "boot"):
        # BOOT and its background server may race on the same launcher.
        # The launcher replaces itself atomically. Recheck the path under
        # the lock and still require the final binary and profile below.
        import fcntl, re
        with f.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not f.is_symlink() and f.stat().st_size <= 8192:
                body = f.read_bytes()
                if hashlib.sha256(body).hexdigest() == first_use[0]:
                    match = re.search(rb"^base=(/opt/fleet-[a-zA-Z0-9._+-]+)$", body, re.M)
                    if not match or len(first_use) != 2:
                        return "fleet_mismatch"
                    installer = Path(match[1].decode()) / "install"
                    if (not installer.is_file() or installer.resolve() != installer or
                            hashlib.sha256(installer.read_bytes()).hexdigest() != first_use[1]):
                        return "fleet_mismatch"
                    env = {k:v for k,v in os.environ.items() if re.fullmatch("FLEET_SRC_[0-9]{2}", k)}
                    env.update(PATH="/usr/local/go/bin:/usr/local/bin:/usr/bin:/bin", HOME=str(Path.home()))
                    try:
                        subprocess.run([path, "profile", "show", "default", "--json"], env=env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, timeout=150, check=True)
                    except (OSError, subprocess.SubprocessError):
                        return "fleet_install_failed"
        if f.is_symlink() or not f.is_file():
            return "fleet_missing"
    h = hashlib.sha256()
    with open(f, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != digest:
        return "fleet_mismatch"
    with tempfile.TemporaryDirectory() as tmp:
        try:
            r = subprocess.run([path, "profile", "show", "default", "--json"], capture_output=True,
                               timeout=30, stdin=subprocess.DEVNULL, cwd=tmp,
                               env={"HOME": tmp, "PATH": "/usr/bin:/bin"})
            v = json.loads(r.stdout)
            ok = v["version"] == 1 and v["status"] == "ok" and v["data"]["digest"] == profile
        except Exception:
            ok = False
    return "ok" if ok else "fleet_profile_mismatch"
def t3():
    path = shutil.which("t3")
    if not path and Path("/opt/t3-mesh/t3").is_file():
        path = "/opt/t3-mesh/t3"
    if not path:
        out("t3_missing")
    if P["t3"]:
        try:
            got = subprocess.run([path, "--version"], capture_output=True, timeout=20,
                                 stdin=subprocess.DEVNULL).stdout.decode().strip()
        except Exception:
            got = ""
        if got != "t3 v" + P["t3"]:
            out("t3_version_mismatch")
    return path
''' + SERVICE + r'''
if MODE == "serve":
    seal = P.get("seal", "")
    if P["kind"] == "RECOVER" and (boot == "-" or not seal or sealed() != seal
                                    or not P["eid"] or eid() != P["eid"]):
        sys.exit(3)
    if service_http() or service_pid():
        sys.exit(0)
    if seal and sealed() not in ("", seal) or image() != "ok":
        sys.exit(3)
    path = t3()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Serialize duplicate deliveries until execve. Retain the lock for
    # the lifetime of the server if the runtime leaves it open.
    import fcntl
    lock = os.open(home / "t3.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(0)
    if service_http() or service_pid():
        sys.exit(0)
    os.set_inheritable(lock, True)
    base.mkdir(mode=0o700, exist_ok=True)
    (home / "t3.pid").write_text(str(os.getpid()))
    # Linux start ticks survive execve. A recycled PID is not the same service.
    ticks = Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19]
    (home / "t3.start").write_text(f"{boot} {os.getpid()} {ticks}")
    fd = os.open(home / "t3.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.dup2(fd, 1)
    os.dup2(fd, 2)
    os.chdir(home)
    os.execve(path, [path, "serve", "--base-dir", str(base), "--host", "127.0.0.1",
                     "--port", str(P["port"]), "--no-browser"],
              {"HOME": str(home), "PATH": "/usr/bin:/bin", "T3CODE_HOME": str(base),
               "LANG": "C.UTF-8", "DISABLE_TELEMETRY": "1"})
if MODE in ("boot", "recover", "verify"):
    for label, binary, level in P["checks"]:
        if level == "required" and not shutil.which(binary):
            out("missing_" + label.replace("-", "_"))
    code = image()
    if code != "ok":
        out(code)
    t3()
    if MODE == "recover" and not eid_file.is_file():
        out("state_lost")
    # The seal is written once per generation. Finding it again proves the state survived.
    seal = P.get("seal", "")
    if seal:
        have = sealed()
        if MODE == "boot" and not have:
            home.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(seal_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, seal.encode())
            os.close(fd)
            have = seal
        if not have:
            out("state_lost")
        if have != seal:
            out("state_conflict")
    if MODE == "recover" and (not seal or not P["eid"] or eid() != P["eid"]):
        out("environment_mismatch")
    if boot == "-":
        out("boot_unconfirmed")
    end = time.monotonic() + (5 if MODE == "verify" else 90)
    while not (service_http() and eid()) and time.monotonic() < end:
        time.sleep(1)
    if not service_http():
        out("server_unavailable")
    if not eid():
        out("environment_missing")
    if P["eid"] and eid() != P["eid"]:
        out("environment_mismatch", eid())
    if not owns_port(service_pid()):
        out("service_unconfirmed")
    out("ok", eid())
if MODE == "stop":
    pid = service_pid()
    if pid:
        os.kill(pid, signal.SIGTERM)
    end = time.monotonic() + 15
    while (service_http() or service_pid()) and time.monotonic() < end:
        time.sleep(1)
    if service_http() or service_pid():
        out("stop_failed")
    if home.exists():
        shutil.rmtree(home, ignore_errors=True)
    if home.exists() or home.is_symlink():
        out("cleanup_failed")
    out("ok")
out("bad_mode")
'''

# Only in the messages of a target with `delivery`. The printed line stays the result: a failed delivery
# changes neither the output nor the exit code, and nothing runs twice. Only the post is repeated.
DELIVER = r'''
import atexit, hashlib, hmac, json, sys, time, urllib.error, urllib.request
RESULT_LINES = []
def say(line):
    print(line, flush=True)
    RESULT_LINES.append(line)
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None
def deliver():
    if not RESULT_LINES:
        return
    to = json.loads(sys.argv[1])["deliver"]
    mac = hmac.new(bytes.fromhex(to["key"]), "\n".join(["fleet-result-v1", *RESULT_LINES]).encode(),
                   hashlib.sha256).hexdigest()
    body = json.dumps({"version": 1, "lines": RESULT_LINES, "mac": mac}).encode()
    end = time.monotonic() + 12
    while time.monotonic() < end:
        try:
            ask = urllib.request.Request(to["url"], body, {"Content-Type": "application/json",
                                                           "User-Agent": "fleet-result/1"})
            with urllib.request.build_opener(NoRedirect).open(ask, timeout=4) as r:
                if r.status in (200, 202):
                    return
        except urllib.error.HTTPError as e:
            e.close()
            if e.code < 500 and e.code not in (408, 429):
                break
        except Exception:
            pass
        time.sleep(1)
    print("Fleet: result not delivered", file=sys.stderr)
atexit.register(deliver)
'''

PROOF = re.compile(
    r"FLEET_(?P<kind>ID|BOOT|RECOVER|VERIFY|STOP|WORK|CHANNEL) (?P<marker>[0-9a-f]{16}) (?P<sid>[0-9a-f]{64}) "
    r"(?P<boot>-|" + BOOT_ID.pattern + r") (?P<eid>-|" + ENVIRONMENT_ID.pattern + r") "
    r"(?P<code>git_[a-f0-9]{64}|" + bun.CODE + r"|[a-z][a-z0-9_]{0,47})(?![\w-])")


@dataclass(frozen=True)
class Proof:
    kind: str
    marker: str
    sid: str
    boot: str
    eid: str
    code: str


def checks(profile):
    rows = [[name, TOOLS[name], level] for name, level in sorted(profile.tools.items()) if name in TOOLS]
    rows += [[name, AGENTS[name], level] for name, level in sorted(profile.agents.items()) if name in AGENTS]
    return rows


WORK = r"""
if MODE != "work" or sid != P["sid"] or boot != P["boot"] or eid() != P["eid"]:
    out("identity_mismatch")
if not P["seal"] or sealed() != P["seal"] or not http_ok() or image() != "ok":
    out("unavailable", eid())
# Never rerun even if a duplicate delivery reaches the guest.
os.umask(0o077)
try:
    (home / ("work-" + P["receipt"])).touch(exist_ok=False)
except FileExistsError:
    out("duplicate", eid())
try:
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        def git(*args, data=b""):
            return subprocess.run(["git", *args], input=data, capture_output=True, check=True,
                timeout=10, cwd=tmp, env={"PATH":"/usr/bin:/bin", "HOME":tmp,
                "GIT_CONFIG_NOSYSTEM":"1", "GIT_CONFIG_GLOBAL":"/dev/null"}).stdout
        git("init", "--template=", "-q")
        blob = ("fleet-v1:" + P["receipt"] + ":" + eid() + ":" + boot).encode()
        oid = git("hash-object", "-w", "--stdin", data=blob).decode().strip()
        read = git("cat-file", "blob", oid)
        if read != blob:
            out("read_mismatch", eid())
    out("git_" + hashlib.sha256(read).hexdigest(), eid())
except Exception:
    out("git_failed", eid())
"""


# A private-channel Git run can be read independently of the browser.
# Keep the empty exclusive claim through every ambiguous failure. Only
# publish a complete record after the object has been read back.
PUBLISH = r"""
    proof = "git_" + hashlib.sha256(read).hexdigest()
    record = dict(version=1, name=P["name"], generation=P["generation"], requestId=P["request"],
                  receiptId=P["receipt"], externalId="ant-" + sid[:32], environmentId=eid(),
                  bootId=boot, status="succeeded", exitCode=0, proof=proof)
    if record["environmentId"] != P["eid"] or sealed() != P["seal"]:
        out("identity_mismatch")
    with tempfile.NamedTemporaryFile(dir=home, mode="w", delete=False) as f:
        json.dump(record, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, home / ("work-" + P["receipt"]))
    fd = os.open(home, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    out(proof, eid())
"""
WORK_RECEIPT = WORK.replace('    out("git_" + hashlib.sha256(read).hexdigest(), eid())', PUBLISH)


# RC32 private channel. Runs only in this generation's VM, after its own identity check. The VM makes
# a one-use RSA key in /tmp/<name>; the controller encrypts a one-use, ephemeral Tailscale key and a
# bearer token to it. The background daemon joins the tailnet in userspace, accepts one package whose
# SHA-256 the controller fixed, runs it and, whatever happens, logs out and removes what it made.
CHANNEL = r"""
import base64, hmac, io, socket, stat, tarfile, threading, http.server
TMP = "/tmp"
ROOT = Path(TMP) / P["name"]
MARKS = {"opened", "failed", "channel-closed", "closed", "serving", "pair"}
def ident():
    if sid != P["sid"] or boot != P["boot"] or eid() != P["eid"]:
        return "identity_mismatch"
    return "ok" if http_ok() else "server_unavailable"
def safe():
    try:
        st = ROOT.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and st.st_mode & 0o077 == 0
def mark(name):
    os.close(os.open(ROOT / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
def listening(port):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0
def ssl(*args, data=b""):
    return subprocess.run(["openssl", *args], input=data, capture_output=True, timeout=120,
                          check=True).stdout
def digest(data):
    return hashlib.sha256(data).hexdigest()
os.umask(0o077)
code = ident()
if MODE != "channel-serve" and code != "ok":
    out(code, eid())
if MODE == "channel-key":
    if not shutil.which("openssl"):
        out("openssl_missing", eid())
    try:
        ROOT.mkdir(mode=0o700)
    except FileExistsError:
        pass
    if not safe() or not set(os.listdir(ROOT)) <= {"key.pem", "pub"}:
        out("channel_used", eid())
    pub = ROOT / "pub"
    if not pub.is_file():
        if (ROOT / "key.pem").exists():
            out("channel_used", eid())
        ssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072", "-out", str(ROOT / "key.pem"))
        der = ssl("pkey", "-in", str(ROOT / "key.pem"), "-pubout", "-outform", "DER")
        (ROOT / "pub.tmp").write_bytes(der)
        os.replace(ROOT / "pub.tmp", pub)
    der = pub.read_bytes()
    print("FLEET_CHANNELKEY %s %s %s" % (P["marker"], digest(der), base64.b64encode(der).decode()))
    out("ok", eid())
if MODE == "channel-open":
    if not safe():
        out("unsafe_state", eid())
    end = time.monotonic() + 150
    while time.monotonic() < end:
        if (ROOT / "failed").is_file():
            got = (ROOT / "failed").read_text().strip()
            out(got if got.isidentifier() and got.islower() and len(got) < 48 else "channel_failed", eid())
        if (ROOT / "node").is_file():
            node = json.loads((ROOT / "node").read_text())
            print("FLEET_CHANNELNODE %s %s %s" % (P["marker"], node["key"], node["ip"]))
            out("ok", eid())
        time.sleep(1)
    out("channel_pending", eid())
if MODE == "channel-discard":
    if not ROOT.exists() and not ROOT.is_symlink():
        out("ok", eid())
    if not safe():
        out("unsafe_state", eid())
    if (ROOT / "opened").exists() and not (ROOT / "channel-closed").exists():
        out("channel_open", eid())
    for name in ("key.pem", "pub"):
        (ROOT / name).unlink(missing_ok=True)
    if not (ROOT / "channel-closed").exists():
        mark("channel-closed")
    out("ok", eid())
if MODE == "channel-check":
    if not safe():
        out("unsafe_state", eid())
    # Logout can remove the node before tailscaled exits and the daemon removes its files.
    # Wait in this read-only turn instead of sending another message during normal teardown.
    if (ROOT / "closed").is_file() or (ROOT / "failed").is_file():
        end = time.monotonic() + 25
        while not (ROOT / "channel-closed").exists() and time.monotonic() < end:
            time.sleep(0.1)
    if not (ROOT / "channel-closed").exists():
        out("channel_open", eid())
    if any(listening(port) for port in (P["rpc"], P["catalog"])):
        out("ports_busy", eid())
    agents = Path.home() / ".agents"
    if agents.exists() or agents.is_symlink():
        out("agent_home_present", eid())
    if (home / "cpa").exists():
        out("grant_present", eid())
    if (Path.home() / ".local/bin/tailscale").exists():
        out("wrapper_present", eid())
    if not set(os.listdir(ROOT)) <= MARKS:
        out("residue", eid())
    out("ok", eid())
if MODE != "channel-serve":
    out("bad_mode")
# Background daemon. Never prints a proof; the foreground command reports its files.
if code != "ok" or not safe():
    sys.exit(3)
if (ROOT / "opened").exists():
    sys.exit(0)  # a duplicate delivery never runs twice
if not (ROOT / "key.pem").is_file():
    sys.exit(3)
try:
    mark("opened")
except FileExistsError:
    sys.exit(0)  # a duplicate delivery never runs twice
sock = str(ROOT / "ts.sock")
procs = []
def stopped(*_):
    raise SystemExit(3)  # a stopped task still runs the cleanup below
for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
    signal.signal(sig, stopped)
def fail(code):
    if not (ROOT / "failed").exists():
        (ROOT / "failed").write_text(code)
    raise SystemExit(3)
def ts(*args, timeout=30):
    return subprocess.run([str(ROOT / "tailscale"), "--socket=" + sock, *args], capture_output=True,
                          timeout=timeout, stdin=subprocess.DEVNULL)
try:
    pins = {name: sha for name, _, sha in P["bins"]}
    if P["archive"]:
        url, want = P["archive"]
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                blob = r.read(200 << 20)
        except Exception:
            fail("archive_unavailable")
        if digest(blob) != want:
            fail("archive_mismatch")
        found = {}
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            for m in tar.getmembers():
                name = m.name.rsplit("/", 1)[-1]
                if m.isfile() and name in pins and m.name.count("/") == 1:
                    found[name] = tar.extractfile(m).read()
        if set(found) != set(pins):
            fail("tailscale_missing")
    else:
        found = {}
        for name, path, _ in P["bins"]:
            f = Path(path)
            if f.is_symlink() or not f.is_file():
                fail("tailscale_missing")
            found[name] = f.read_bytes()
    for name, data in found.items():
        if digest(data) != pins[name]:
            fail("tailscale_mismatch")
        fd = os.open(ROOT / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
        os.write(fd, data)
        os.close(fd)
    try:
        raw = ssl("pkeyutl", "-decrypt", "-inkey", str(ROOT / "key.pem"), "-pkeyopt",
                  "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
                  data=base64.b64decode(P["cipher"], validate=True))
        doc = json.loads(raw)
        auth, token = doc["a"], doc["t"]
        exercise = doc.get("probe", False)
        assert type(exercise) is bool and set(doc) - {"probe"} == {"a", "t"}
        assert auth.startswith("tskey-") and len(token) >= 32
        assert all(c.isalnum() or c in "-_" for c in auth + token)
    except Exception:
        fail("cipher_invalid")
    finally:
        (ROOT / "key.pem").unlink(missing_ok=True)
        (ROOT / "pub").unlink(missing_ok=True)
    fd = os.open(ROOT / "authkey", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, auth.encode())
    os.close(fd)
    del auth
    log = os.open(ROOT / "tsd.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    procs.append(subprocess.Popen(
        [str(ROOT / "tailscaled"), "--tun=userspace-networking", "--state=mem:", "--socket=" + sock,
         "--statedir=" + str(ROOT / "ts"), "--port=0"], stdin=subprocess.DEVNULL, stdout=log, stderr=log))
    end = time.monotonic() + 30
    while not os.path.exists(sock) and time.monotonic() < end and procs[0].poll() is None:
        time.sleep(0.5)
    try:
        up = ts("up", "--auth-key=file:" + str(ROOT / "authkey"), "--hostname=" + P["name"],
                "--accept-dns=false", "--accept-routes=false", "--timeout=90s", timeout=120)
    finally:
        (ROOT / "authkey").unlink(missing_ok=True)
    if up.returncode != 0:
        fail("tailscale_up_failed")
    me = json.loads(ts("status", "--json").stdout)["Self"]
    ips = [ip for ip in me["TailscaleIPs"] if "." in ip]
    if me.get("HostName") != P["name"] or len(ips) != 1 or not me["PublicKey"].startswith("nodekey:"):
        fail("node_unexpected")
    got, abort = threading.Event(), threading.Event()
    class Receiver(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def do_DELETE(self):
            ok = self.path == "/package" and hmac.compare_digest(self.headers.get("Authorization", ""),
                                                                 "Bearer " + token)
            if ok:
                abort.set()
            self.send_response(200 if ok else 403)
            self.send_header("Content-Length", "0")
            self.end_headers()
        def do_PUT(self):
            n = int(self.headers.get("Content-Length") or 0)
            ok = (self.path == "/package" and not got.is_set() and 0 < n <= 300000 and hmac.compare_digest(
                self.headers.get("Authorization", ""), "Bearer " + token))
            body = self.rfile.read(n) if ok else b""
            ok = ok and digest(body) == P["digest"]
            if ok:
                fd = os.open(ROOT / "peer.pyz", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                os.write(fd, body)
                os.close(fd)
                got.set()
            self.send_response(201 if ok else 403)
            self.send_header("Content-Length", "0")
            self.end_headers()
    srv = http.server.HTTPServer(("127.0.0.1", P["rpc"]), Receiver)
    srv.timeout = 1
    (ROOT / "node.tmp").write_text(json.dumps({"key": me["PublicKey"], "ip": ips[0]}))
    os.replace(ROOT / "node.tmp", ROOT / "node")
    end = time.monotonic() + 600
    with srv:
        while not got.is_set() and not abort.is_set() and time.monotonic() < end:
            srv.handle_request()
    if got.is_set():
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "CLAUDE_CODE_REMOTE_SESSION_ID",
                                                             "CLAUDE_CODE_REMOTE", "LANG")}
        peer = subprocess.Popen(["python3", "-I", str(ROOT / "peer.pyz")], cwd=ROOT, env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(peer)
        peer.wait(timeout=2100 if exercise else 1200)
        if exercise and (ROOT / "closed").is_file():
            time.sleep(12)  # let the controller remove this node before fallback logout
finally:
    for p in procs[1:]:
        if p.poll() is None:
            p.terminate()
            p.wait(timeout=30)
    if procs and procs[0].poll() is None:
        ts("logout", timeout=30)
        procs[0].terminate()
        try:
            procs[0].wait(timeout=20)
        except Exception:
            procs[0].kill()
    for name in os.listdir(ROOT):
        if name not in MARKS:
            item = ROOT / name
            if item.is_dir() and not item.is_symlink():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink(missing_ok=True)
    if not (ROOT / "channel-closed").exists():
        mark("channel-closed")
"""


PRESENCE = r'''
import hmac, re, urllib.error
check = P["presence"]
end = time.monotonic() + 900
challenge = ""
client = urllib.request.build_opener(LocalOnly)
while time.monotonic() < end and time.time() < check["until"]:
    if (boot == "-" or boot != check["boot"] or not P["seal"] or sealed() != P["seal"]
            or not P["eid"] or eid() != P["eid"]):
        sys.exit(3)
    if challenge:
        pid = service_pid()
        if not (owns_port(pid) and service_http() and pid == service_pid() and owns_port(pid)
                and eid() == P["eid"] and sealed() == P["seal"]):
            sys.exit(3)
    fields = [check["name"], check["generation"], P["marker"], sid, boot, P["eid"], challenge]
    body = json.dumps(fields, separators=(",", ":")).encode()
    mac = hmac.new(bytes.fromhex(check["key"]), b"fleet-presence-v1:" + body, hashlib.sha256).hexdigest()
    ask = urllib.request.Request(check["url"], json.dumps([fields, mac]).encode(),
                                 {"Content-Type": "application/json", "User-Agent": "fleet-result/1"})
    try:
        with client.open(ask, timeout=4) as r:
            challenge = json.loads(r.read(256))["challenge"]
            if challenge and not re.fullmatch("[0-9a-f]{64}", challenge):
                sys.exit(3)
    except urllib.error.HTTPError as error:
        error.close()
        if error.code < 500:
            sys.exit(3)
        challenge = ""
    except (OSError, ValueError, KeyError):
        challenge = ""
    if not challenge:
        time.sleep(1)
'''


def command(params):
    arg = shlex.quote(json.dumps(params, separators=(",", ":"), sort_keys=True))
    source = GUEST.split('home = Path.home()', 1)[0] if params["mode"] == "id" else GUEST
    if params["mode"] == "presence":
        source = GUEST.split("def image():", 1)[0] + SERVICE + PRESENCE
    if params["mode"] in ("work", "bun"):
        # Keep the original, pinned workload message for generations without a service probe.
        task = bun.GUEST if params["mode"] == "bun" else WORK_RECEIPT if "request" in params else WORK
        source = GUEST.split("def t3():", 1)[0]
        if params.get("serviceProbe"):
            source += SERVICE + "http_ok = service_http\n"
        source += task
    if params["mode"].startswith("channel-"):
        source = GUEST.split("def t3():", 1)[0] + CHANNEL
    if "deliver" in params:
        source = DELIVER + source.replace('print("FLEET_', 'say("FLEET_')
    return f"python3 -I - {arg} <<'FLEET_GUEST'\n{source.strip()}\nFLEET_GUEST"


def prompt(kind, marker, params, *, serve=False):
    assert kind in KINDS and re.fullmatch(r"[0-9a-f]{16}", marker)
    params = dict(params, kind=kind, marker=marker)
    channel = kind == "CHANNEL"
    head = (f"Fleet {kind} {marker}. This is my disposable Fleet machine, managed by my local controller. "
            "Use only this session. Run only the commands below, exactly as written and once. No retries, "
            "edits, extra tools, schedules, reminders or network access beyond localhost. Never print "
            "credentials, tokens or links.")
    if channel and params["mode"] == "channel-open":
        head = head.replace("network access beyond localhost", "unrelated network access") + (
            " For this CHANNEL open step only, I authorize downloading the specified official Tailscale"
            " archive and joining my temporary private Fleet network. My controller supplies peer.pyz."
            " The commands verify the archive, binaries and controller package against the supplied SHA-256"
            " digests and authenticate the transfer. Keep all checks and environment restrictions in place."
            " Earlier localhost-only instructions were limited to their respective steps.")
    elif kind != "WORK":
        head += " The localhost-only restriction applies to this step alone."
    if deliver := params.get("deliver"):
        # The same rule with one named exception. The key is in the message because it serves only this message.
        host = deliver["url"].rsplit("/v1/", 1)[0]
        head = head.replace("network access beyond localhost", f"network access beyond localhost and {host}")
        head = head.replace("The localhost-only restriction applies", "This network restriction applies")
        head += (f" The command also posts the FLEET_ lines it prints to {host}, my own receiver, signed with a "
                 "one-use key that serves only this step. It sends nothing else.")
    if params["mode"] == "bun":
        head += (" The command unpacks a small Bun project that I approved from its encoded argument, checks its "
                 "SHA-256, runs its tests in a temporary folder and removes it. A failed test is a valid result.")
    if kind == "VERIFY" and "presence" in params:
        head = head.removesuffix(" It sends nothing else.")
        head += (" The separate background check runs for at most 15 minutes. It polls the same receiver "
                 "and answers challenges about this T3 only, with the generation, session digest, boot and "
                 "environment identity signed using a separate short-lived key. It sends no project files.")
        background = dict(params, mode="presence")
        background.pop("deliver")
        params.pop("presence")
        body = ("1. Start this as a background Bash task (run_in_background=true). Do not wait for it:\n"
                + command(background) + "\n\n2. Run this as a separate foreground Bash command:\n"
                + command(params))
    elif serve:
        background = dict(params, mode="channel-serve" if channel else "serve")
        background.pop("deliver", None)  # it prints no result
        body = ("1. Start this as a background Bash task (run_in_background=true). Do not wait for it and "
                "do not stop it later:\n" + command(background) +
                "\n\n2. Then run this as one separate foreground Bash command:\n" + command(params))
    else:
        body = "Run this as one foreground Bash command:\n" + command(params)
    tail = f"Reply with only the single FLEET_{kind} line it prints, unchanged, in a code block. Then end the turn."
    if channel and params["mode"] in ("channel-key", "channel-open"):
        tail = ("Reply with only the FLEET_ lines it prints, unchanged, in one code block. Then end the turn.")
    return f"{head}\n\n{body}\n\n{tail}"


def proof(text, kind, marker):
    """The single proof for this operation, None if absent. Conflicting proofs are a failure."""
    found = {Proof(**m.groupdict()) for m in PROOF.finditer(text)
             if m["kind"] == kind and m["marker"] == marker}
    if len(found) > 1:
        failed("ambiguous_proof")
    return next(iter(found), None)


def latest(text, sid):
    """The most recent proof printed by this session, any kind. Used for read-only observation."""
    found = [m for m in PROOF.finditer(text) if m["sid"] == sid and m["boot"] != "-"]
    return found[-1]["boot"] if found else ""


CHANNEL_KEY = re.compile(r"FLEET_CHANNELKEY (?P<marker>[0-9a-f]{16}) (?P<sha>[0-9a-f]{64}) "
                         r"(?P<key>[A-Za-z0-9+/]{540,600}={0,2})(?![A-Za-z0-9+/=])")
CHANNEL_NODE = re.compile(r"FLEET_CHANNELNODE (?P<marker>[0-9a-f]{16}) (?P<key>nodekey:[0-9a-f]{64}) "
                          r"(?P<ip>100\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3})(?![0-9.])")


def channel_extra(text, mode, marker):
    """The extra line of a channel proof, None if absent. Conflicting lines are a failure."""
    if mode == "channel-key":
        found = set()
        for m in CHANNEL_KEY.finditer(text):
            if m["marker"] == marker:
                der = base64.b64decode(m["key"], validate=True)
                if hashlib.sha256(der).hexdigest() != m["sha"]:
                    failed("channel_key_garbled")
                found.add(m["key"])
    elif mode == "channel-open":
        found = {(m["key"], m["ip"]) for m in CHANNEL_NODE.finditer(text) if m["marker"] == marker}
    else:
        return ()
    if len(found) > 1:
        failed("ambiguous_proof")
    return next(iter(found), None)

# Transaction helper for package store. Runs as `python3 -I -B -c`.
# Protocol (stdout): N | D <u64 len> <doc>; after a write: C once committed.
# Protocol (stdin, update only): A | W <u64 len> <doc>. EOF or a partial frame rolls back.
# Never prints. The exit code is the only diagnostic.
import hashlib, json, os, select, sqlite3, stat, struct, sys, time, urllib.parse

APP = 0x464C5431
VER = 1
MAX = 16 << 20
SCHEMA = "CREATE TABLE state(id INTEGER PRIMARY KEY CHECK (id = 1), doc BLOB NOT NULL, sha256 TEXT NOT NULL)"
PROTO, UNSAFE, CORRUPT, VERSION, BUSY, INVALID, LARGE, HOLD, ABORTED, IO = range(20, 30)
BEGIN = {"read": "BEGIN", "update": "BEGIN IMMEDIATE", "exclusive": "BEGIN EXCLUSIVE"}


class Fail(Exception):
    def __init__(self, code):
        Exception.__init__(self)
        self.code = code


def private(path, kind):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_IFMT(st.st_mode) != kind or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise Fail(UNSAFE)
    return True


def send(b):
    v = memoryview(b)
    try:
        while v:
            v = v[os.write(1, v):]
    except OSError:
        raise Fail(ABORTED)


def recv(n, deadline):
    buf = bytearray()
    while len(buf) < n:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([0], [], [], left)[0]:
            raise Fail(HOLD)
        chunk = os.read(0, min(n - len(buf), 1 << 20))
        if not chunk:
            raise Fail(ABORTED)
        buf += chunk
    return bytes(buf)


def unique(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError
        d[k] = v
    return d


def reject(_):
    raise ValueError


def valid(doc):
    if len(doc) > MAX:
        raise Fail(LARGE)
    try:
        v = json.loads(doc.decode("utf-8"), object_pairs_hook=unique, parse_constant=reject)
    except (ValueError, RecursionError):
        raise Fail(INVALID)
    if not isinstance(v, dict):
        raise Fail(INVALID)


def load(db):
    # An empty file, or one left by an Update that never committed, has no state.
    app = db.execute("PRAGMA application_id").fetchone()[0]
    ver = db.execute("PRAGMA user_version").fetchone()[0]
    if app == 0 and ver == 0 and db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0:
        return None
    if app != APP:
        raise Fail(CORRUPT)
    if ver > VER:
        raise Fail(VERSION)
    if ver != VER or db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise Fail(CORRUPT)
    if db.execute("SELECT type, name, sql FROM sqlite_master").fetchall() != [("table", "state", SCHEMA)]:
        raise Fail(CORRUPT)
    rows = db.execute("SELECT id, typeof(doc), doc, sha256 FROM state").fetchall()
    if len(rows) != 1 or rows[0][0] != 1 or rows[0][1] != "blob":
        raise Fail(CORRUPT)
    doc = bytes(rows[0][2])
    if hashlib.sha256(doc).hexdigest() != rows[0][3]:
        raise Fail(CORRUPT)
    try:
        valid(doc)
    except Fail:
        raise Fail(CORRUPT)
    return doc


def emit(doc):
    send(b"N" if doc is None else b"D" + struct.pack(">Q", len(doc)) + doc)


def main():
    op, path, busy, hold = sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4])
    if op not in BEGIN or not os.path.isabs(path):
        raise Fail(PROTO)
    os.umask(0o077)
    if not private(os.path.dirname(path), stat.S_IFDIR):
        raise Fail(UNSAFE)
    if not private(path, stat.S_IFREG) and op == "read":
        emit(None)
        return
    mode = "rw" if op == "read" else "rwc"
    uri = "file:" + urllib.parse.quote(path) + "?mode=" + mode
    db = sqlite3.connect(uri, uri=True, timeout=busy, isolation_level=None)
    try:
        if not private(path, stat.S_IFREG):
            raise Fail(UNSAFE)
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA synchronous = FULL")
        db.execute(BEGIN[op])
        cur = load(db)
        emit(cur)
        if op == "read":
            return
        deadline = time.monotonic() + hold
        cmd = recv(1, deadline)
        if cmd == b"A":
            return
        if cmd != b"W":
            raise Fail(PROTO)
        n = struct.unpack(">Q", recv(8, deadline))[0]
        if n > MAX:
            raise Fail(LARGE)
        doc = recv(n, deadline)
        valid(doc)
        sha = hashlib.sha256(doc).hexdigest()
        if cur is None:
            if db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] != 0:
                raise Fail(CORRUPT)
            db.execute(SCHEMA)
            db.execute("PRAGMA application_id = %d" % APP)
            db.execute("PRAGMA user_version = %d" % VER)
            db.execute("INSERT INTO state(id, doc, sha256) VALUES (1, ?, ?)", (doc, sha))
        elif db.execute("UPDATE state SET doc = ?, sha256 = ? WHERE id = 1", (doc, sha)).rowcount != 1:
            raise Fail(CORRUPT)
        db.execute("COMMIT")
        send(b"C")
    finally:
        db.close()  # Without COMMIT, closing rolls the transaction back.


def classify(e):
    c = getattr(e, "sqlite_errorcode", None)
    if c is not None:
        c &= 0xFF
        return BUSY if c in (5, 6) else CORRUPT if c in (11, 26) else IO
    m = str(e).lower()
    if "locked" in m or "busy" in m:
        return BUSY
    if "not a database" in m or "malformed" in m:
        return CORRUPT
    return IO


try:
    main()
    code = 0
except Fail as e:
    code = e.code
except sqlite3.Error as e:
    code = classify(e)
except BaseException:
    code = IO
os._exit(code)

"""Copy one T3 conversation between isolated base directories. Never sends a turn.

capture() reads the source database in a single read-only snapshot. restore()
imports the same conversation only when nothing was left open. Otherwise it writes
the history and the interruption state as context for a new conversation.
See docs/rc55-thread.md.
"""

import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import sqlite3
import stat
import tempfile
from pathlib import Path

FORMAT = "fleet-thread-state/1"
DATABASE = "statev2.sqlite"
OWNER = "server-owner.sqlite"
MAX_RAW = 96 << 20
MAX_NATIVE = 12 << 20
PROMPT_UNITS = 100_000  # T3 rejects a message above 120,000 UTF-16 units.
MAX_OPEN_ITEMS = 500
MAX_DETAIL = 2000

P = "orchestration_v2_projection_"
ACTIVE = {"queued", "preparing", "starting", "running", "waiting"}
TERMINAL = {"completed", "interrupted", "failed", "cancelled", "rolled_back"}
OPEN = ("pending", "running", "waiting")

# The only rows that travel. ?1 is the thread, ?2 its project.
COPIED = {
    "projection_projects": "project_id = ?2",
    "orchestration_events": "(aggregate_kind = 'thread' AND stream_id = ?1)"
    " OR (aggregate_kind = 'project' AND stream_id = ?2)",
    "orchestration_command_receipts": "(aggregate_kind = 'thread' AND aggregate_id = ?1)"
    " OR (aggregate_kind = 'project' AND aggregate_id = ?2)",
    **{
        P + name: "thread_id = ?1"
        for name in (
            "threads",
            "runs",
            "run_attempts",
            "nodes",
            "provider_sessions",
            "provider_session_bindings",
            "provider_threads",
            "provider_turns",
            "messages",
            "turn_items",
            "checkpoint_scopes",
            "checkpoints",
            "plans",
            "runtime_requests",
            "context_handoffs",
            "subagents",
        )
    },
    "orchestration_v2_turn_item_positions": "thread_id = ?1",
}
# Written by the triggers of the tables above. Compared, never copied.
DERIVED = (
    P + "thread_item_counts",
    P + "turn_item_counts",
    P + "turn_item_ordinal_buckets",
)
# Inspected by _activity or by _blockers. Their rows stay behind.
INSPECTED = (
    "orchestration_v2_effect_outbox",
    "orchestration_v2_thread_launch_workflows",
    P + "context_transfers",
)
REQUIRED = {
    *COPIED,
    *DERIVED,
    *INSPECTED,
    P + "metadata",
    "effect_sql_migrations",
}
BUILTIN = {
    "codex",
    "claudeAgent",
    "cursor",
    "grok",
    "fx",
    "kiro",
    "muse",
    "pi",
    "opencode",
    "antigravity",
}


class ThreadStateError(Exception):
    """The message is a short code without conversation text."""


class _Fallback(Exception):
    """The native import is not safe here. The handoff still is."""


def _require(ok, code):
    if not ok:
        raise ThreadStateError(code)


def _encode(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _thread_id(value):
    _require(
        type(value) is str
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9:_.%-]{0,191}", value),
        "invalid_thread_id",
    )
    return value


# Files


def _private_dir(path):
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise ThreadStateError("folder_missing") from None
    _require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and not info.st_mode & 0o077,
        "folder_not_private",
    )
    return path


def _write(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())


def _read(path, limit):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise ThreadStateError("package_incomplete") from None
    with os.fdopen(fd, "rb") as file:
        _require(stat.S_ISREG(os.fstat(fd).st_mode), "package_incomplete")
        raw = file.read(limit + 1)
    _require(len(raw) <= limit, "package_too_large")
    return raw


def _pack(value):
    raw = _encode(value)
    _require(len(raw) <= MAX_RAW, "thread_too_large")
    return gzip.compress(raw, 9, mtime=0)


def _unpack(raw):
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as file:
            data = file.read(MAX_RAW + 1)
        _require(len(data) <= MAX_RAW, "package_too_large")
        return json.loads(data)
    except (OSError, EOFError, ValueError):
        raise ThreadStateError("package_corrupt") from None


# Credentials. A match blocks the native copy and is masked in the handoff.

SECRET_KEY = re.compile(
    r"(?i)(?:.*[_-])?(?:api[_-]?key|password|passwd|(?:access|refresh|auth|bearer|id)[_-]?token"
    r"|token|client[_-]?secret|secret|authorization|cookie|credentials?|private[_-]?key)"
)
SECRET_TEXT = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|(?i:\b(?:bearer|basic)\s+)[A-Za-z0-9._~+/=-]{16,}"
    r"|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"
    r"|\b(?:sk|rk|tskey|ops|xox[a-z]|glpat|github_pat|gh[opsur])[-_][A-Za-z0-9_-]{16,}"
    r"|\bA(?:KIA|SIA)[A-Z0-9]{16}\b|\bAIza[A-Za-z0-9_-]{30,}"
    r"|(?<=://)[^\s/:@]+:[^\s/@]+(?=@)"
    r"|(?i:\b[a-z0-9_-]*(?:api[_-]?key|token|secret|password|passwd|pool[_-]?key)"
    r"[\"']?\s*[=:]\s*[\"']?)(?![$<{\[]|null\b|true\b|false\b)[^\s\"',;]{8,}",
    re.DOTALL,
)
MASK = "[credencial removida]"


def _mask(value, key=None):
    """Return the value without credentials and how many were found."""
    if isinstance(value, str):
        if key is not None and SECRET_KEY.fullmatch(key) and len(value) >= 6:
            return MASK, 1
        return SECRET_TEXT.subn(MASK, value)
    if isinstance(value, dict):
        out, found = {}, 0
        for name, item in value.items():
            out[name], count = _mask(item, name)
            found += count
        return out, found
    if isinstance(value, list):
        pairs = [_mask(item, key) for item in value]
        return [item for item, _ in pairs], sum(count for _, count in pairs)
    return value, 0


# Reading


def _open(path):
    try:
        db = sqlite3.connect(
            path.absolute().as_uri() + "?mode=ro",
            uri=True,
            timeout=5,
            isolation_level=None,
        )
        db.execute("PRAGMA query_only = 1")
        db.execute("BEGIN")
        db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return db
    except sqlite3.Error:
        raise ThreadStateError("database_unreadable") from None


def _owned(data):
    """True while a server holds its own lock, False when it does not, None without evidence."""
    lock = data / OWNER
    if not lock.is_file():
        return None
    db = None
    try:
        db = sqlite3.connect(lock.absolute().as_uri() + "?mode=ro", uri=True, timeout=0)
        db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return False
    except sqlite3.OperationalError as exc:
        return True if "locked" in str(exc) or "busy" in str(exc) else None
    except sqlite3.Error:
        return None
    finally:
        if db is not None:
            db.close()


def _tables(db):
    return {
        name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _columns(db, table):
    return [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')]


def _exists(db, sql, *args):
    return db.execute(f"SELECT EXISTS ({sql})", args).fetchone()[0] == 1


def _rows(db, table, tid, pid):
    where = COPIED.get(table, "thread_id = ?1")
    names = ", ".join(f'"{name}"' for name in _columns(db, table))
    (sql,) = db.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()
    order = "1, 2" if "WITHOUT ROWID" in sql.upper() else "rowid"
    # ?1 and ?2 are always bound, even by tables that only need one of them.
    return db.execute(
        f'SELECT {names} FROM "{table}" WHERE ({where}) AND ?1 IS NOT NULL'
        f" AND ?2 IS NOT NULL ORDER BY {order}",
        (tid, pid),
    ).fetchall()


def _payloads(db, table, tid):
    return [
        json.loads(raw)
        for (raw,) in db.execute(
            f"SELECT payload_json FROM {P}{table} WHERE thread_id = ? ORDER BY rowid", (tid,)
        )
    ]


def _schema(db):
    """Everything needed to build the same empty database, without any row of data."""
    objects = db.execute(
        "SELECT type, name, sql FROM sqlite_master"
        " WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
    ).fetchall()
    virtual = [n for t, n, sql in objects if sql.upper().startswith("CREATE VIRTUAL")]
    shadow = {
        f"{name}_{part}"
        for name in virtual
        for part in ("data", "idx", "content", "docsize", "config")
    }
    return {
        "objects": [list(row) for row in objects if row[1] not in shadow],
        "migrations": [list(r) for r in db.execute("SELECT * FROM effect_sql_migrations ORDER BY 1")],
        "pragmas": {
            name: db.execute(f"PRAGMA {name}").fetchone()[0]
            for name in ("user_version", "application_id", "auto_vacuum")
        },
    }


def _fingerprint(schema):
    # Indexes only affect speed and T3 may add them after it starts.
    objects = sorted(row for row in schema["objects"] if row[0] in ("table", "trigger"))
    return _sha(_encode([objects, [row[0] for row in schema["migrations"]]]))


def _started(run):
    return run["startedAt"] is not None or run["status"] not in ("queued", "cancelled")


def _activity(db, tid):
    """Codes for work that T3 would reconcile, repeat or continue on its next start."""
    marks = ", ".join(f"'{status}'" for status in OPEN)
    found = set()
    checks = {
        "active_run": f"SELECT 1 FROM {P}runs WHERE thread_id = ? AND status IN"
        f" ({', '.join(repr(s) for s in sorted(ACTIVE))})",
        "streaming_message": f"SELECT 1 FROM {P}messages WHERE thread_id = ? AND streaming != 0",
        "open_attempt": f"SELECT 1 FROM {P}run_attempts WHERE thread_id = ? AND status IN"
        f" ('starting', {marks})",
        "open_turn": f"SELECT 1 FROM {P}provider_turns WHERE thread_id = ? AND status IN ({marks})",
        # A to-do list may stay open after its run ends.
        "open_node": f"SELECT 1 FROM {P}nodes WHERE thread_id = ? AND kind != 'todo_list'"
        f" AND status IN ({marks})",
        "open_item": f"SELECT 1 FROM {P}turn_items WHERE thread_id = ? AND type != 'todo_list'"
        f" AND status IN ({marks})",
        "open_subagent": f"SELECT 1 FROM {P}subagents WHERE thread_id = ? AND status IN ({marks})",
        "open_request": f"SELECT 1 FROM {P}runtime_requests WHERE thread_id = ?"
        " AND status = 'pending'",
        "pending_effect": "SELECT 1 FROM orchestration_v2_effect_outbox WHERE thread_id = ?"
        " AND status IN ('pending', 'running')",
        "pending_launch": "SELECT 1 FROM orchestration_v2_thread_launch_workflows"
        " WHERE thread_id = ? AND NOT (thread_committed AND message_committed)",
    }
    for code, sql in checks.items():
        if _exists(db, sql, tid):
            found.add(code)
    for item in _payloads(db, "provider_threads", tid):
        if item.get("status") == "active" or item.get("pendingBackgroundTasks"):
            found.add("background_work")
    return found


def _observe(db, tid, owned):
    runs = _payloads(db, "runs", tid)
    runs.sort(key=lambda run: run["ordinal"])
    last = next(
        (r for r in reversed(runs) if r["status"] != "rolled_back" and _started(r)), None
    )
    activity = _activity(db, tid)
    if any(run["status"] not in ACTIVE | TERMINAL for run in runs):
        state = "unknown"
    elif activity:
        # Only a free server lock proves that nobody is still working.
        state = "interrupted" if owned is False else "running"
    elif last and (
        last["status"] in ("interrupted", "cancelled")
        or last.get("restartCancelledBackgroundWork")
    ):
        state = "interrupted"
    else:
        state = "idle"
    (messages,) = db.execute(
        f"SELECT count(*) FROM {P}messages WHERE thread_id = ?", (tid,)
    ).fetchone()
    return {
        "threadId": tid,
        "state": state,
        "messages": messages,
        "requiresReconciliation": state != "idle"
        or bool(last and last["status"] == "failed"),
        "lastRun": last["status"] if last else None,
    }, runs, activity


def _blockers(db, tid, thread, project, runs, seen, activity):
    """Codes that rule out the native copy. An empty list means it is allowed."""
    found = set(activity)
    if seen["state"] != "idle":
        found.add("state_" + seen["state"])
    if seen["lastRun"] == "failed":
        found.add("last_run_failed")
    lineage = thread.get("lineage") or {}
    linked = (
        lineage.get("parentThreadId")
        or thread.get("forkedFrom")
        or any(run.get("delegatedCompletion") or run.get("delegatedTaskId") for run in runs)
        or _exists(
            db,
            f"SELECT 1 FROM {P}context_transfers WHERE source_thread_id = ?1"
            f" OR target_thread_id = ?1 UNION ALL SELECT 1 FROM {P}subagents"
            f" WHERE child_thread_id = ?1 OR (thread_id = ?1 AND child_thread_id IS NOT NULL)"
            f" UNION ALL SELECT 1 FROM {P}provider_session_bindings AS own"
            f" JOIN {P}provider_session_bindings AS other USING (provider_session_id)"
            f" WHERE own.thread_id = ?1 AND other.thread_id != ?1",
            tid,
        )
    )
    if linked:
        found.add("linked_threads")
    # T3 acts on these by itself after a start.
    limit = thread.get("limitRecovery") or {}
    if (
        limit.get("autoResume")
        or thread.get("titleRegeneration")
        or thread.get("rollbackRequestId")
        or any(link.get("watch") for link in thread.get("pullRequests") or [])
    ):
        found.add("automation")
    if thread.get("guestShare"):
        found.add("guest_share")
    if any(message.get("attachments") for message in _payloads(db, "messages", tid)):
        found.add("attachments")
    if project["deleted_at"] is not None:
        found.add("project_deleted")
    known = {*COPIED, *DERIVED, *INSPECTED}
    for table in sorted(_tables(db) - known):
        if table.startswith(("auth_", "sqlite_")) or "_search" in table:
            continue
        for column in _columns(db, table):
            if column.endswith("thread_id") and "provider" not in column:
                if _exists(db, f'SELECT 1 FROM "{table}" WHERE "{column}" = ?', tid):
                    found.add("unsupported_rows:" + table)
    if not _exists(
        db,
        "SELECT 1 FROM orchestration_events WHERE stream_id = ? AND event_type = 'thread.created'"
        " AND application_event_version = 2",
        tid,
    ):
        found.add("no_events")
    row = db.execute(
        f"SELECT last_sequence FROM {P}metadata WHERE projection_name = 'thread-projections'"
    ).fetchone()
    if row is None or _exists(
        db,
        "SELECT 1 FROM orchestration_events WHERE stream_id = ? AND aggregate_kind = 'thread'"
        " AND sequence > ?",
        tid,
        row[0],
    ):
        found.add("projection_lag")
    return sorted(found)


def _has_secret(columns, row):
    for name, value in zip(columns, row, strict=True):
        if isinstance(value, bytes):
            raise _Fallback("unsupported_value")
        if isinstance(value, str) and name.endswith("_json"):
            value = json.loads(value)
        if _mask(value, name)[1]:
            return True
    return False


def _native(db, tid, pid):
    tables, size = {}, 0
    for table in COPIED:
        columns = _columns(db, table)
        rows = [list(row) for row in _rows(db, table, tid, pid)]
        size += sum(len(v) for row in rows for v in row if isinstance(v, (str, bytes)))
        if size > MAX_RAW // 2:
            raise _Fallback("too_large")
        if any(_has_secret(columns, row) for row in rows):
            raise _Fallback("credential_suspected")
        tables[table] = {"columns": columns, "rows": rows}
    version = db.execute(
        f"SELECT schema_version FROM {P}metadata WHERE projection_name = 'thread-projections'"
    ).fetchone()[0]
    return {
        "schema": _schema(db),
        "projectId": pid,
        "projectionVersion": version,
        "tables": tables,
        "derived": {t: sorted(map(list, _rows(db, t, tid, pid))) for t in DERIVED},
    }


# Handoff


def _handoff(db, tid, thread, project, runs, seen):
    ordinals = {run["id"]: run["ordinal"] for run in runs}
    status = {run["ordinal"]: run["status"] for run in runs}
    messages, current = [], 0
    for raw in db.execute(
        f"SELECT payload_json FROM {P}messages WHERE thread_id = ? ORDER BY created_at, rowid",
        (tid,),
    ):
        item = json.loads(raw[0])
        run = ordinals.get(item.get("runId"))
        # A message outside a run stays next to the one before it.
        current = max(current, run) if run is not None else current
        messages.append(
            (
                run if run is not None else current,
                {
                    "role": item["role"],
                    "text": item["text"],
                    "run": run,
                    "runStatus": status.get(run),
                    "createdAt": item["createdAt"],
                    "partial": bool(item.get("streaming")),
                    "attachments": [
                        {k: a.get(k) for k in ("type", "name", "mimeType", "sizeBytes")}
                        for a in item.get("attachments") or []
                    ],
                },
            )
        )
    # A queued message is older than the answer that precedes it in the conversation.
    messages.sort(key=lambda pair: pair[0])

    open_items, omitted = [], 0
    for item in _payloads(db, "turn_items", tid):
        run = ordinals.get(item.get("runId"))
        if item["type"] in ("user_message", "assistant_message", "reasoning"):
            continue
        if status.get(run) in ("completed", "rolled_back") and item["status"] not in OPEN:
            continue
        if len(open_items) >= MAX_OPEN_ITEMS:
            omitted += 1
            continue
        detail = item.get("input") or item.get("fileName") or item.get("message") or ""
        if not isinstance(detail, str):
            detail = json.dumps(detail, ensure_ascii=False, sort_keys=True)
        open_items.append(
            {
                "run": run,
                "type": item["type"],
                "status": item["status"],
                "title": item.get("title"),
                "detail": detail[:MAX_DETAIL],
                "detailTruncated": len(detail) > MAX_DETAIL,
            }
        )
    selection = thread.get("modelSelection") or {}
    return {
        "format": "fleet-thread-handoff/1",
        **seen,
        "title": thread.get("title"),
        "workspaceRoot": project["workspace_root"],
        "worktreePath": thread.get("worktreePath"),
        "branch": thread.get("branch"),
        "provider": thread.get("providerInstanceId"),
        "model": selection.get("model"),
        # A fork starts in a conversation that does not travel.
        "inheritedHistoryMissing": bool(
            thread.get("forkedFrom") or (thread.get("lineage") or {}).get("parentThreadId")
        ),
        "runs": [
            {
                key: run.get(key)
                for key in ("ordinal", "status", "requestedAt", "startedAt", "completedAt")
            }
            for run in runs
        ],
        "messageHistory": [item for _, item in messages],
        "unfinished": {
            "items": open_items,
            "itemsOmitted": omitted,
            "effects": [
                {"type": kind, "status": state}
                for kind, state in db.execute(
                    "SELECT effect_type, status FROM orchestration_v2_effect_outbox"
                    " WHERE thread_id = ? AND status IN ('pending', 'running', 'failed')"
                    " ORDER BY created_at, effect_id",
                    (tid,),
                )
            ],
            "requests": [
                kind
                for (kind,) in db.execute(
                    f"SELECT kind FROM {P}runtime_requests WHERE thread_id = ?"
                    " AND status = 'pending' ORDER BY created_at, runtime_request_id",
                    (tid,),
                )
            ],
        },
    }


def _units(text):
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _prompt(doc):
    """Bounded context for a new conversation. The complete history stays in handoff.json."""
    history = [m for m in doc["messageHistory"] if m["runStatus"] != "rolled_back"]
    head = [
        "# Continuação de uma conversa T3",
        "",
        "Esta é uma conversa nova. O texto abaixo é o registo de outra, copiado ao trocar de"
        " máquina. Usa-o como contexto. Os pedidos antigos já foram enviados uma vez: não os"
        " repitas sem confirmação do operador.",
        "",
        f"- Estado na cópia: {doc['state']}. Última execução: {doc['lastRun'] or 'nenhuma'}.",
        f"- Projeto na origem: {doc['worktreePath'] or doc['workspaceRoot']}",
    ]
    if doc["requiresReconciliation"]:
        head += [
            "- O trabalho não terminou com prova. Antes de alterar seja o que for, verifica no"
            " projeto e nos sistemas externos o que já foi feito.",
        ]
    if doc["inheritedHistoryMissing"]:
        head += ["- Esta conversa nasceu de outra, cujo histórico não foi copiado."]
    pending = doc["unfinished"]
    if pending["items"]:
        head += ["", "## Ações sem conclusão confirmada", ""]
        for item in pending["items"][:40]:
            label = " ".join((item["detail"] or item["title"] or "").split())[:300]
            head.append(f"- execução {item['run']} · {item['type']} · {item['status']} · {label}")
        rest = len(pending["items"]) - 40 + pending["itemsOmitted"]
        if rest > 0:
            head.append(f"- e mais {rest}, em `handoff.json`")
    head = "\n".join(head)

    blocks, budget = [], PROMPT_UNITS - _units(head) - 400
    for item in reversed(history):
        notes = [item["role"], f"execução {item['run']} {item['runStatus']}"]
        notes += ["texto parcial"] if item["partial"] else []
        notes += [f"{len(item['attachments'])} anexo(s) por copiar"] if item["attachments"] else []
        block = f"### {' · '.join(notes)}\n\n{item['text']}"
        if _units(block) + 2 > budget:
            break
        budget -= _units(block) + 2
        blocks.append(block)
    note = f"## Histórico ({len(blocks)} de {len(history)} mensagens)"
    if len(blocks) < len(history):
        note += "\n\nFaltam as mensagens mais antigas. O histórico completo está em `handoff.json`."
    return "\n\n".join([head, note, *reversed(blocks)]) + "\n"


# Public interface


def capture(root: Path, thread_id: str, dest: Path) -> dict:
    """Fill dest, a private empty folder. The source is only read."""
    tid = _thread_id(thread_id)
    dest = _private_dir(dest)
    _require(not any(dest.iterdir()), "destination_not_empty")
    data = Path(root) / "userdata"
    _require((data / DATABASE).is_file(), "database_missing")
    owned = _owned(data)
    try:
        with contextlib.closing(_open(data / DATABASE)) as db:
            _require(REQUIRED <= _tables(db), "unsupported_schema")
            row = db.execute(
                f"SELECT project_id, payload_json, deleted_at FROM {P}threads WHERE thread_id = ?",
                (tid,),
            ).fetchone()
            _require(row is not None, "thread_not_found")
            _require(row[2] is None, "thread_deleted")
            pid, thread = row[0], json.loads(row[1])
            values = _rows(db, "projection_projects", tid, pid)
            _require(len(values) == 1, "project_not_found")
            project = dict(zip(_columns(db, "projection_projects"), values[0], strict=True))

            seen, runs, activity = _observe(db, tid, owned)
            blockers = _blockers(db, tid, thread, project, runs, seen, activity)
            native = None
            if not blockers:
                try:
                    native = _pack(_native(db, tid, pid))
                    if len(native) > MAX_NATIVE:
                        raise _Fallback("too_large")
                except _Fallback as why:
                    native, blockers = None, [str(why)]
            handoff, masked = _mask(_handoff(db, tid, thread, project, runs, seen))
            handoff |= seen  # Identity and state are never masked.
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        raise ThreadStateError("unsupported_schema") from None

    files = {"handoff.json.gz": _pack(handoff)}
    if native is not None:
        files["native.json.gz"] = native
    manifest = {
        "format": FORMAT,
        "thread": seen,
        "blockers": blockers,
        "masked": masked,
        "files": {name: _sha(raw) for name, raw in files.items()},
    }
    # The manifest comes last. A folder without it is an incomplete copy.
    files["manifest.json"] = _encode(manifest)
    written = []
    try:
        for name, raw in files.items():
            written.append(dest / name)
            _write(dest / name, raw)
    except BaseException:
        for path in written:
            path.unlink(missing_ok=True)
        raise
    return {
        **seen,
        # Nothing has been imported yet, so neither claim can be true here.
        "restored": "handoff",
        "canResume": False,
        "nativeCandidate": native is not None,
        "blockers": blockers,
        "masked": masked,
        "sourceLive": owned,
        "digest": _sha(files["manifest.json"]),
    }


def _load(src, tid):
    src = _private_dir(src)
    raw = _read(src / "manifest.json", 1 << 20)
    try:
        manifest = json.loads(raw)
        _require(manifest["format"] == FORMAT, "package_unsupported")
        _require(manifest["thread"]["threadId"] == tid, "thread_mismatch")
        names = set(manifest["files"])
        _require(
            {"handoff.json.gz"} <= names <= {"handoff.json.gz", "native.json.gz"},
            "package_corrupt",
        )
        blobs = {}
        for name in names:
            blobs[name] = _read(src / name, MAX_RAW)
            _require(_sha(blobs[name]) == manifest["files"][name], "package_corrupt")
    except (ValueError, KeyError, TypeError):
        raise ThreadStateError("package_corrupt") from None
    handoff = _unpack(blobs["handoff.json.gz"])
    _require(
        all(handoff.get(k) == v for k, v in manifest["thread"].items()), "package_corrupt"
    )
    native = blobs.get("native.json.gz")
    return manifest, _sha(raw), handoff, native and _unpack(native)


@contextlib.contextmanager
def _ownership(data):
    """Hold the lock that T3 itself takes, so that no server can start during the import."""
    db = sqlite3.connect(data / OWNER, timeout=0.25, isolation_level=None)
    try:
        try:
            db.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            raise _Fallback("destination_running") from None
        yield
    finally:
        db.close()


def _build(db, schema):
    pragmas = schema["pragmas"]
    for name in ("auto_vacuum", "user_version", "application_id"):
        db.execute(f"PRAGMA {name} = {int(pragmas[name])}")
    db.execute("BEGIN IMMEDIATE")
    for _, _, sql in schema["objects"]:
        db.execute(sql)
    for row in schema["migrations"]:
        db.execute(
            f"INSERT INTO effect_sql_migrations VALUES ({', '.join('?' * len(row))})", row
        )


def _same_conversation(db, tid, native):
    """True when this conversation is already here. A different one with the same ID is an error."""

    def pick(columns, row):
        item = dict(zip(columns, row, strict=True))
        payload = json.loads(item["payload_json"])
        return item["message_id"], (item["role"], payload["text"])

    table = P + "messages"
    held = _rows(db, P + "threads", tid, native["projectId"])
    if not held:
        return False
    columns = _columns(db, P + "threads")
    source = native["tables"][P + "threads"]
    old = dict(zip(source["columns"], source["rows"][0], strict=True))
    new = dict(zip(columns, held[0], strict=True))
    here = dict(
        pick(_columns(db, table), row) for row in _rows(db, table, tid, native["projectId"])
    )
    copied = dict(
        pick(native["tables"][table]["columns"], row) for row in native["tables"][table]["rows"]
    )
    _require(
        all(old[k] == new[k] for k in ("project_id", "created_at"))
        and new["deleted_at"] is None
        and all(here.get(key) == value for key, value in copied.items()),
        "destination_conflict",
    )
    return True


def _rebind(tables, workspace):
    """Point the project at the new checkout. Recorded turns keep their original paths."""
    project = tables["projection_projects"]
    index = project["columns"].index("workspace_root")
    old = project["rows"][0][index]
    project["rows"][0][index] = workspace
    events = tables["orchestration_events"]
    kind, body = (events["columns"].index(n) for n in ("aggregate_kind", "payload_json"))
    for row in events["rows"]:
        if row[kind] == "project":
            payload = json.loads(row[body])
            if payload.get("workspaceRoot") == old:
                payload["workspaceRoot"] = workspace
                row[body] = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def _insert(db, tid, native, workspace):
    tables, pid = native["tables"], native["projectId"]
    _require(set(tables) == set(COPIED), "package_corrupt")
    for table in ("projection_projects", "orchestration_events", P + "threads"):
        if _exists(db, f"SELECT 1 FROM {table}"):
            raise _Fallback("destination_not_empty")
    if workspace:
        _rebind(tables, workspace)
    for table, content in tables.items():
        if content["columns"] != _columns(db, table):
            raise _Fallback("schema_mismatch")
        names = ", ".join(f'"{name}"' for name in content["columns"])
        marks = ", ".join("?" * len(content["columns"]))
        db.executemany(f'INSERT INTO "{table}" ({names}) VALUES ({marks})', content["rows"])
    # The projections already contain these events. T3 must not apply them again.
    (last,) = db.execute("SELECT max(sequence) FROM orchestration_events").fetchone()
    db.execute(
        f"INSERT INTO {P}metadata (projection_name, schema_version, last_sequence, updated_at)"
        " VALUES ('thread-projections', ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
        " ON CONFLICT (projection_name) DO UPDATE SET last_sequence = excluded.last_sequence,"
        " updated_at = excluded.updated_at",
        (native["projectionVersion"], last),
    )
    # Read back what was written, including what the triggers derived from it.
    for table, content in tables.items():
        if sorted(map(repr, _rows(db, table, tid, pid))) != sorted(
            repr(tuple(row)) for row in content["rows"]
        ):
            raise _Fallback("verification_failed")
    for table, rows in native["derived"].items():
        if sorted(map(list, _rows(db, table, tid, pid))) != rows:
            raise _Fallback("verification_failed")
    if db.execute("PRAGMA foreign_key_check").fetchone() or db.execute(
        "PRAGMA integrity_check"
    ).fetchall() != [("ok",)]:
        raise _Fallback("verification_failed")


def _import(root, tid, native, expected, workspace):
    data = root / "userdata"
    data.mkdir(mode=0o700, exist_ok=True)
    final = data / DATABASE
    fresh = not final.exists()
    if fresh and any((data / (DATABASE + end)).exists() for end in ("-wal", "-shm")):
        raise _Fallback("destination_not_empty")
    with _ownership(data), tempfile.TemporaryDirectory(dir=data, prefix=".fleet-") as tmp:
        # A new database only appears under its name once it is complete.
        path = Path(tmp) / DATABASE if fresh else final
        db = sqlite3.connect(path, timeout=5, isolation_level=None)
        try:
            os.chmod(path, 0o600)
            if fresh:
                _build(db, native["schema"])
            else:
                if not REQUIRED <= _tables(db) or _fingerprint(_schema(db)) != _fingerprint(
                    native["schema"]
                ):
                    raise _Fallback("schema_mismatch")
                db.execute("BEGIN IMMEDIATE")
                if _same_conversation(db, tid, native):
                    seen, _, _ = _observe(db, tid, False)
                    return seen, True
            _insert(db, tid, native, workspace)
            seen, _, _ = _observe(db, tid, False)
            if seen != expected:
                raise _Fallback("verification_failed")
            db.execute("COMMIT")
        except (sqlite3.Error, ValueError, KeyError, IndexError):
            raise _Fallback("destination_incompatible") from None
        finally:
            db.close()  # Rolls back whatever was not committed.
        if fresh:
            os.link(path, final)
            path.unlink()
        return seen, False


def _missing(root, handoff, workspace):
    """What the destination still lacks before this conversation can take a message."""
    found = []
    if workspace is None:
        folder = handoff["worktreePath"] or handoff["workspaceRoot"]
    else:
        folder = handoff["worktreePath"]  # The caller answers for the path it supplied.
    if folder and not Path(folder).is_dir():
        found.append("workspace")
    try:
        settings = json.loads((root / "userdata/settings.json").read_text())
    except FileNotFoundError:
        settings = {}
    except (OSError, ValueError):
        return [*found, "provider"]
    instance = (settings.get("providerInstances") or {}).get(handoff["provider"])
    if instance is None:
        ready = handoff["provider"] in BUILTIN
    else:
        ready = instance.get("enabled", True) is not False
    return found if ready else [*found, "provider"]


def _leave_handoff(root, tid, digest, handoff):
    """Idempotent for the same copy. A later copy gets its own folder."""
    base = root / "continuity"
    base.mkdir(mode=0o700, exist_ok=True)
    _private_dir(base)
    name = f"{_sha(tid.encode())[:16]}-{digest[:16]}"
    files = {
        "handoff.json": json.dumps(
            handoff, sort_keys=True, ensure_ascii=False, indent=1
        ).encode(),
        "prompt.md": _prompt(handoff).encode(),
    }
    final = base / name
    if not os.path.lexists(final):
        with tempfile.TemporaryDirectory(dir=base, prefix=".new-") as tmp:
            ready = Path(tmp) / "ready"
            ready.mkdir(mode=0o700)
            for item, raw in files.items():
                _write(ready / item, raw)
            ready.rename(final)
    _private_dir(final)
    for item, raw in files.items():
        _require(_read(final / item, MAX_RAW * 2) == raw, "destination_conflict")
    return f"continuity/{name}"


def restore(src: Path, root: Path, thread_id: str, *, workspace: Path | None = None) -> dict:
    """Import the conversation into root, or leave its context there. Never starts T3.

    workspace is the final path of the project when it differs from the source.
    """
    tid = _thread_id(thread_id)
    if workspace is not None:
        workspace = os.fspath(workspace)
        _require(os.path.isabs(workspace), "invalid_workspace")
    manifest, digest, handoff, native = _load(src, tid)
    root = Path(root)
    if not os.path.lexists(root):
        root.mkdir(mode=0o700)
    info = root.lstat()
    _require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid(), "root_invalid")
    captured, blockers, already = manifest["thread"], list(manifest["blockers"]), False
    meta = {**captured, "restored": "handoff", "canResume": False}
    if native is not None:
        try:
            seen, already = _import(root, tid, native, captured, workspace)
            missing = _missing(root, handoff, workspace)
            return {
                **seen,
                "restored": "native",
                "canResume": not seen["requiresReconciliation"] and not missing,
                "missing": missing,
                "alreadyPresent": already,
                "blockers": [],
                "digest": digest,
            }
        except _Fallback as why:
            blockers = [str(why)]
    return {
        **meta,
        "blockers": blockers,
        "handoff": _leave_handoff(root, tid, digest, handoff),
        "digest": digest,
    }

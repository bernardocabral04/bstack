"""Create an Anthropic-hosted session on any plan by firing a saved routine over its documented API.

https://platform.claude.com/docs/en/api/claude-code/routines-fire (experimental). A person creates the
routine and its token once on the web. The API has no idempotency key: every accepted call is another
session. So one request is written at most once, and any answer that does not prove a refusal is uncertain.
"""

import http.client
import json
import os
import re
import stat

from . import turns
from . import claude
from .protocol import Refused, blocked, uncertain

HOST = "api.anthropic.com"
TOKEN = re.compile(r"sk-ant-oat01-[A-Za-z0-9_-]{8,512}")
SESSION_ID = re.compile(r"(?:session|cse)_([A-Za-z0-9]{24})")
SESSION_URL = re.compile(re.escape(claude.CLOUD) + r"/((?:session|cse)_[A-Za-z0-9]{24})/?(?:\?([^#\s]{0,512}))?(?:#\S{0,256})?")
HEADERS = {"Content-Type": "application/json", "anthropic-version": "2023-06-01",
           "anthropic-beta": "experimental-cc-routine-2026-04-01"}
# The documented errors that come before any session exists. 500 and 503 do not say, so they are not here.
REFUSALS = {400: ("invalid_request_error", "routine_refused"), 401: ("authentication_error", "routine_token_invalid"),
            403: ("permission_error", "routine_forbidden"), 404: ("not_found_error", "routine_missing"),
            429: ("rate_limit_error", "routine_rate_limited")}


def token(routine):
    try:
        fd = os.open(routine.tokenFile, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        blocked("routine_token_missing")
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or info.st_mode & 0o077):
            blocked("routine_token_exposed")
        return bearer(f.read(1024))


def bearer(data):
    value = data.decode("ascii", "replace").strip()
    if not TOKEN.fullmatch(value):
        blocked("routine_token_invalid")
    return value


def connect(timeout):
    return http.client.HTTPSConnection(HOST, timeout=timeout)


def identity(doc, routine_id):
    """The session that each official field of a response names, as a session_ ID. Nothing else is kept.

    This is not yet proof of a session. A caller may use it only together with independent evidence. Two
    different sessions, or a link that names another routine, are a conflict."""
    raw, url = doc.get("claude_code_session_id"), doc.get("claude_code_session_url")
    link = SESSION_URL.fullmatch(url) if isinstance(url, str) else None
    canonical = lambda value: "session_" + m[1] if isinstance(value, str) and (m := SESSION_ID.fullmatch(value)) else None
    found = {"id": canonical(raw), "url": canonical(link and link[1])}
    other = any(v != routine_id for v in re.findall(r"(?:^|&)trigger=([^&]*)", link and link[2] or ""))
    return {**found, "conflict": other or None not in found.values() and found["id"] != found["url"]}


async def fire(routine, marker, mark, timeout, *, observe=None, identify=None, secret=None, emitter=None):
    """One new session. The text is only a reference for the person who looks for a lost answer:
    the service delivers it as untrusted data, so it never carries a command.

    `secret` holds the token in memory instead of a file. `identify` receives identity() of an HTTP 200
    whose fields name a session, before this function decides whether they are enough."""
    sender = turns.require(emitter)
    headers = {**HEADERS, "Authorization": "Bearer " + (token(routine) if secret is None else bearer(secret))}
    link = sender.connect(timeout)
    try:
        try:
            link.connect()
        except OSError:
            blocked("routine_unreachable")
        await mark()
        status = None
        try:
            link.request("POST", f"/v1/claude_code/routines/{routine.id}/fire",
                         json.dumps({"text": f"Fleet {marker}"}), headers)
            reply = link.getresponse()
            status = reply.status
            doc = json.loads(reply.read(64 << 10))
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            if observe:
                observe({"http": status, "json": False})
            uncertain("create_unconfirmed")
    finally:
        link.close()
    fields = doc if isinstance(doc, dict) else {}
    raw_session = fields.get("claude_code_session_id")
    # The remote client uses cse_ for a session_ URL. Accept this alias only
    # when the API also provides the matching canonical web URL.
    alias = isinstance(raw_session, str) and raw_session.startswith("cse_")
    named = identity(fields, routine.id)
    session = named["id"]
    valid_id = session is not None
    url = fields.get("claude_code_session_url")
    paired = valid_id and url == f"{claude.CLOUD}/{session}"
    if observe:
        # No response body, headers, IDs, URLs or server-supplied diagnostic strings.
        form = ("missing" if "claude_code_session_id" not in fields else
                "other" if not valid_id else "cse" if alias else "session")
        observe({"http": status, "json": True, "routineFire": fields.get("type") == "routine_fire",
                 "validSession": valid_id, "matchingUrl": paired, "sessionForm": form,
                 "idLength": min(len(raw_session), 999) if isinstance(raw_session, str) else None,
                 "urlPresent": "claude_code_session_url" in fields, "urlNamesSession": named["url"] is not None,
                 "validUrl": isinstance(url, str) and bool(claude.SESSION.fullmatch(url))})
    if not isinstance(doc, dict):
        uncertain("create_unconfirmed")
    if identify and status == 200 and doc.get("type", "routine_fire") == "routine_fire" and (named["id"] or named["url"]):
        identify(named)
    # The API guide includes type. The shorter example in the Claude Code
    # routines guide only returns the ID and URL. Never accept conflicting IDs.
    typed = doc.get("type") == "routine_fire" and ("claude_code_session_url" not in doc or paired)
    if status == 200 and valid_id and (not alias or paired) and (typed or "type" not in doc and paired):
        return session
    kind, reason = REFUSALS.get(status, (None, ""))
    error = doc.get("error")
    if kind and doc.get("type") == "error" and isinstance(error, dict) and error.get("type") == kind:
        raise Refused("blocked", reason)
    uncertain("create_unconfirmed")

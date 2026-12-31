"""One-shot gate for session project senders and independent archived command audit.

The trusted caller owns the transport, locks the session batch, and provides only
approved request IDs, checked drafts and expected outputs. No shell is run here.
"""
import asyncio
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import time

from . import journal
from .protocol import REQUEST_ID


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _path(root, name):
    root = Path(root)
    require(root.resolve(strict=True) == root and root.is_dir() and root.stat().st_uid == os.getuid()
            and not root.stat().st_mode & 0o077, "private coordinator directory required")
    return root / name


def _once(path, **data):
    with path.open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        out.write(json.dumps(data, sort_keys=True).encode())
        out.flush()
        os.fsync(out.fileno())
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def now():
    return time.time_ns() // 1_000_000


def _key(request):
    require(type(request) is str and REQUEST_ID.fullmatch(request), "invalid request ID")
    return journal.digest(request)


async def coordinate(root, requests, launch):
    """Prepare sequentially. Release all prepared processes only once. Never retry a click."""
    require(1 <= len(requests) <= 2 and len(set(requests)) == len(requests), "invalid batch")
    keys = [_key(r) for r in requests]
    release = _path(root, "release.json")
    require(not release.exists(), "batch already released")
    children, ready = [], []
    try:
        for request, key in zip(requests, keys):
            child = await launch(request)
            children.append(child)
            line = await asyncio.wait_for(child.stdout.readline(), timeout=150)
            require(line == (key+"\n").encode(), "draft not ready")
            ready.append(now())
        require(all(p.returncode is None for p in children), "sender exited")
        _once(release, keys=keys, ready=ready, at=now())
        for p, key in zip(children, keys):
            p.stdin.write((key+"\n").encode())
    finally:
        # EOF before release disarms waiting senders, even on supervisor loss.
        for child in children:
            child.stdin.close()
        await asyncio.gather(*(p.wait() for p in children))
    return children


def ready(root, request):
    """Child: call only after confirming the draft in the owned tab."""
    key = _key(request)
    print(key, flush=True)
    require(sys.stdin.buffer.readline() == (key+"\n").encode(), "batch cancelled")
    require(key in json.loads(_path(root, "release.json").read_bytes())["keys"], "wrong release")


async def deliver(root, request, click):
    """One child per request. click must recheck tab ownership and draft before sending."""
    key = _key(request)
    with _path(root, "delivery.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        require(key in json.loads(_path(root, "release.json").read_bytes())["keys"], "wrong release")
        _once(_path(root, key+".intent"), at=now())
        require(await click() is True, "delivery uncertain")
        _once(_path(root, key+".returned"), at=now())
        return True


# The caller first reopens the bound archive, confirms the account and expands
# the single tool output. Untrusted transcript content is only compared as data.
_COMMAND = r"""
const more = page.locator('[data-testid=assistant-message]').first().locator('button').filter({hasText:/^Show all [0-9]+ lines$/});
if (await more.count() === 1) await more.click();
return page.evaluate(input => {
  const users = document.querySelectorAll('[data-testid=user-message]');
  const responses = [...document.querySelectorAll('[data-testid=assistant-message]')];
  const outputs = document.querySelectorAll('[aria-label="Tool output"]');
  if (location.href !== 'https://claude.ai/code/' + input.session ||
      !document.body.innerText.includes('This session is archived.') ||
      users.length !== 1 || !users[0].innerText.startsWith(input.marker) ||
      !responses.length || responses.some(r=>r.closest('[data-perf-row-streaming]')?.dataset.perfRowStreaming !== 'false') ||
      outputs.length !== 1 || !responses[0].contains(outputs[0]) ||
      outputs[0].innerText.trim() !== input.output) return null;
  // A collapsed action has no visible output. Count the activity rows too.
  const rows = responses.map(r=>[...r.querySelectorAll('button[data-cds-row-toggle]')].map(b=>
    [document.getElementById(b.getAttribute('aria-labelledby'))?.innerText,b.ariaExpanded]));
  const command = rows[0].filter(([title])=>title!=='Initialized session');
  if (rows[0].length>3 || command.length!==2 || command[0][0]!=='Ran a command' ||
      !command[1][0] || command.some(([,expanded])=>expanded!=='true')) return null;
  const rest = rows.slice(1).filter(row=>row.length);
  if (rest.length && JSON.stringify(rest)!==JSON.stringify([[['Used wrap up','true']]])) return null;
  const blocks = [...responses[0].querySelectorAll('diffs-container')];
  return blocks.map(b=>[...b.shadowRoot.querySelectorAll('[data-line]')].map(e=>e.textContent));
}, input);
"""


async def audit(script, session, marker, output, head, body, tail):
    """Compare the archived shell wrapper, program and receipt with trusted local inputs."""
    require(re.fullmatch(r"session_[A-Za-z0-9]{24}", session)
            and re.fullmatch(r"Fleet project [0-9a-f]{64}\. ", marker)
            and all(type(s) is str and s for s in (output, head, body, tail)), "invalid audit")
    data = dict(session=session, marker=marker, output=output)
    blocks = await script("const input=" + json.dumps(data) + ";\n" + _COMMAND)
    require(type(blocks) is list and len(blocks) == 3 and blocks[0] == head.splitlines()
            and blocks[2] == (head + tail).splitlines() and type(blocks[1]) is list
            and ["" if s == "\n" else s for s in blocks[1]] == body.splitlines(), "archive mismatch")
    return journal.digest(blocks)

"""Authenticated, bounded transport for one operation in each direction."""

import http.client
import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Channel:
    phases = (
        "requested",
        "active",
        "streaming",
        "revoked",
        "cancelled",
        "closed",
        "done",
    )

    def __init__(self, public, role, bearer=None):
        host = public["host"]
        if not re.fullmatch(r"fleet-rc23-[a-f0-9]{12}\.[a-z0-9-]+\.workers\.dev", host):
            raise ValueError("unapproved host")
        self.trial, self.ops = public["trial"], public["ops"]
        if (
            role not in ("a", "b", "work")
            or set(self.ops) != {"a", "b"}
            or len(set(self.ops.values())) != 2
            or not host.startswith("fleet-rc23-" + self.trial[:12] + ".")
            or not all(
                re.fullmatch("[a-f0-9]{32}", x)
                for x in [self.trial, *self.ops.values()]
            )
        ):
            raise ValueError("bad binding")
        self.role = role
        self.url = "https://" + host + "/v1/"
        self.reserve = None
        self.promoted = False
        self._switch = threading.Lock()
        if "reserve" in public:
            expected = host.replace(".", "-r.", 1)
            if public["reserve"] != expected:
                raise ValueError("unapproved reserve")
            self.reserve = "https://" + expected + "/v1/"
        self.headers = {
            "Content-Type": "application/json",
            "User-Agent": "Fleet-RC23/1.0",
        }
        if bearer:
            self.headers["Authorization"] = "Bearer " + bearer
        elif role != "a":
            raise ValueError("missing scoped secret")

    def call(self, action, **data):
        if action not in (
            "hello",
            "request",
            "active",
            "stream",
            "revoke",
            "cancel",
            "closed",
            "done",
            "status",
            "close",
        ):
            raise ValueError("invalid action")
        if not self.reserve:
            return self._post(self.url, action, data)
        if not self.promoted:
            try:
                response = self._post(self.url, action, data)
            except urllib.error.HTTPError as error:
                if error.code not in (404, 500, 502, 503, 504):
                    raise
                error.close()
            except (OSError, http.client.IncompleteRead) as error:
                if isinstance(getattr(error, "reason", error), ssl.SSLError):
                    raise
            else:
                if not self.promoted:
                    return response
        # Only replay immutable event envelopes. No inference or user command
        # is reissued. A status read fences any surviving old writer.
        with self._switch:
            if not self.promoted:
                if self._post(self.reserve, "hello", {}) != {
                    "trial": self.trial,
                    "role": self.role,
                }:
                    raise RuntimeError("wrong reserve identity")
                self._post(self.reserve, "status", {})
                self.promoted = True
        return self._post(self.reserve, action, data)

    def admin(self, action, *, reserve=False):
        if (
            self.role != "work"
            or action not in ("audit", "loss", "close")
            or not self.reserve
        ):
            raise PermissionError("operator only")
        if reserve and action == "loss":
            raise PermissionError("primary only")
        return self._post(self.reserve if reserve else self.url, action, {})

    def _post(self, url, action, data):
        req = urllib.request.Request(
            url + action,
            headers=self.headers,
            data=json.dumps(dict(trial=self.trial, **data)).encode(),
        )
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=8) as response:
            if response.status != 200:
                raise RuntimeError("queue unavailable")
            return json.loads(response.read(8193))

    def verify(self):
        if self.call("hello") != {"trial": self.trial, "role": self.role}:
            raise RuntimeError("wrong endpoint or role")

    def send(self, dst, action, **payload):
        row = self.call(action, dst=dst, id=self.ops[dst], **payload)
        expected = dict(
            zip(
                ("request", "active", "stream", "revoke", "cancel", "closed", "done"),
                self.phases,
            )
        )[action]
        if (row["dst"], row["id"], row["phase"], row["token"]) != (
            dst,
            self.ops[dst],
            expected,
            payload.get("token"),
        ):
            raise RuntimeError("invalid acknowledgement")
        return row

    def read(self):
        rows = self.call("status")
        if not isinstance(rows, list) or len(rows) > 14:
            raise RuntimeError("bad length")
        jobs = {"a": {}, "b": {}}
        for seq, row in enumerate(rows, 1):
            dst, phase = row["dst"], row["phase"]
            if row["seq"] != seq or row["id"] != self.ops[dst] or phase in jobs[dst]:
                raise RuntimeError("invalid event binding")
            # A revocation can skip admission or the first text. Never accept
            # a delayed active/stream event after that tombstone.
            previous = next(reversed(jobs[dst]), None)
            index = self.phases.index(previous) + 1 if previous else 0
            if index >= len(self.phases):
                raise RuntimeError("event after terminal state")
            expected = self.phases[index]
            if phase != expected and not (
                phase == "revoked" and expected in self.phases[:3]
            ):
                raise RuntimeError("out of order")
            if phase == "requested":
                if not re.fullmatch("[0-9a-f]{16}", row["token"]):
                    raise RuntimeError("invalid request")
            elif row["token"] is not None:
                raise RuntimeError("unexpected data")
            jobs[dst][phase] = row
        return jobs

    def wait(self, dst, phase, seconds, stop=None):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and not (stop and stop.is_set()):
            events = self.read()[dst]
            if "revoked" in events and phase in self.phases[:3]:
                raise PermissionError("revoked before admission")
            if phase in events:
                return events[phase]
            time.sleep(0.16 if events else 1)
        raise TimeoutError(phase)

"""RC32 controller side of the private channel: node proof, peer calls, lab Desktop and catalog relay."""

import contextlib
import http.client
import ipaddress
import json
import sys
import threading
import time

from rc32_cloud_hooks import CGNAT, Halt, check


def verify_node(net, tailnet, name, suffix, tag, node_key, address):
    """The node the VM reported is the only one with this name, seen alike by the controller's
    Tailscale, by name resolution, by whois and by the control-plane hook. Returns the pin."""
    ts = net.status()
    check(ts.get("BackendState") == "Running", "blocked", "controller_transport_unavailable")
    check(str(ts.get("MagicDNSSuffix", "")).rstrip(".") == suffix, "blocked", "tailnet_mismatch")
    peers = [p for p in (ts.get("Peer") or {}).values() if p.get("HostName") == name]
    check(len(peers) == 1, "blocked", "node_missing" if not peers else "node_ambiguous")
    (p,) = peers
    check(p.get("PublicKey") == node_key, "failed", "node_key_mismatch")
    check(p.get("Online") is True, "blocked", "node_offline")
    check(tag in (p.get("Tags") or []), "failed", "node_untagged")
    v4 = [ip for ip in p.get("TailscaleIPs") or [] if "." in ip]
    check(v4 == [address] and ipaddress.ip_address(address) in CGNAT, "failed", "node_address_mismatch")
    dns = str(p.get("DNSName", "")).rstrip(".")
    check(dns == name + "." + suffix, "failed", "node_name_mismatch")
    resolved = net.resolve(dns, 443)
    check(address in resolved and resolved <= set(p["TailscaleIPs"]), "failed", "node_dns_mismatch")
    check((net.whois(address).get("Node") or {}).get("StableID") == p.get("ID"), "failed", "node_whois_mismatch")
    control = tailnet.nodes(name)
    check(len(control) == 1 and control[0]["id"] == p.get("ID") and control[0]["nodeKey"] == node_key
          and control[0]["tags"] == [tag] and control[0]["ephemeral"] is True, "failed", "node_control_mismatch")
    return {"ip": address, "dns": dns, "id": p["ID"], "key": node_key}


class Peer:
    """Calls to the channel receiver and then to the verifier peer, both behind the bearer token."""

    def __init__(self, net, ip, port, token):
        self.net, self.ip, self.port, self.token = net, ip, port, token

    def conn(self, timeout=12):
        return contextlib.closing(http.client.HTTPConnection(self.net.host(self.ip), self.port, timeout=timeout))

    def put(self, data, before):
        """One upload. `before` records the attempt once connected; a lost reply is never replayed."""
        with self.conn() as c:
            c.connect()
            before()
            c.request("PUT", "/package", data, {"Authorization": "Bearer " + self.token})
            with c.getresponse() as r:
                return r.status

    def abort(self):
        """Ask a receiver still waiting for its package to close. None if nobody answers."""
        try:
            with self.conn(timeout=6) as c:
                c.request("DELETE", "/package", headers={"Authorization": "Bearer " + self.token})
                with c.getresponse() as r:
                    return r.status
        except OSError:
            return None

    def call(self, path, data=None, timeout=12):
        with self.conn(timeout) as c:
            c.request("POST", "/" + path, json.dumps(data or {}), {"Authorization": "Bearer " + self.token})
            with c.getresponse() as r:
                check(r.status == 200, "failed", "peer_refused")
                return r.read(65536)

    def status(self, eid, boot):
        d = json.loads(self.call("status"))
        check(d.pop("environment") == eid and d.pop("boot") == boot, "failed", "peer_identity_mismatch")
        return d

    def wait(self, eid, boot, seconds=120, sleep=time.sleep):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                return self.status(eid, boot)
            except (OSError, ValueError, http.client.HTTPException):
                sleep(1)
        raise Halt("uncertain", "peer_unreachable")


class Relay:
    """Answers the VM's catalog reads through the pinned CPA hook, by grant fingerprint only.

    `infer_once` also lets the VM prove one real inference with the grant installed there. Until the
    controller calls it, an inference asked by the VM is refused without reaching the hook."""

    def __init__(self, peer, pool):
        self.peer, self.pool = peer, pool
        self.lock = threading.Lock()
        self.proof = "idle"  # idle, armed by infer_once, taken by the relay thread, or spent
        self.proved = threading.Event()
        self.outcome = None
        self.stop = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self.loop, daemon=True)

    def loop(self):
        while not self.stop.is_set():
            try:
                raw = self.peer.call("poll")
                if not raw:
                    continue
                ask = json.loads(raw)
                status, body = (self.infer(ask) if "challenge" in ask else self.pool.catalog(ask["grant"]))
                self.peer.call("answer", {"nonce": ask["nonce"], "http": status, "body": body})
            except Exception as exc:  # noqa: BLE001 - reported as a reason, never as text
                self.error = exc.reason if isinstance(exc, Halt) else "relay_failed"
                self.stop.wait(1)

    def infer(self, ask):
        """Relay thread. The VM gets a refusal for any outcome other than the exact answer."""
        with self.lock:
            if self.proof != "armed":
                return 403, {}
            self.proof = "taken"
        try:
            answer = self.pool.infer(ask["grant"], ask["challenge"])
            self.outcome = {"challenge": ask["challenge"], "answer": answer}
            return 200, {"answer": answer}
        except Halt as h:
            self.outcome = h
        except Exception:  # noqa: BLE001 - the hook may have run: never a definite failure
            self.outcome = Halt("uncertain", "inference_unconfirmed")
        finally:
            self.proved.set()
        return 403, {}

    def infer_once(self):
        """One proof, started by the VM through its installed grant. True only if the hook and the VM both
        confirm the exact answer; otherwise Halt. `uncertain` means the request may have been made."""
        with self.lock:
            check(self.thread.is_alive() and not self.stop.is_set(), "failed", "relay_closed")
            check(self.proof == "idle", "blocked", "inference_repeated")
            self.proof = "armed"
        try:
            reply = json.loads(self.peer.call("infer", timeout=65))
        except (OSError, ValueError, http.client.HTTPException, Halt):
            reply = None  # the relay side below knows whether anything was sent
        with self.lock:
            unused, self.proof = self.proof == "armed", "spent"
        check(not unused, "failed", "inference_not_requested")
        check(self.proved.wait(50), "uncertain", "inference_unconfirmed")
        if isinstance(self.outcome, Halt):
            raise self.outcome
        check(reply == self.outcome, "uncertain", "inference_unconfirmed")
        return True

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join(20)


class LabDesktop:
    """An isolated T3 on the Mac that takes the read-only link, as in RC31. Never the personal T3."""

    def __init__(self, folder, runtime):
        from rc21_mesh import Box

        self.box = Box(folder, str(runtime), "rc32")
        self.eid = self.url = self.token = None

    def __enter__(self):
        box = self.box
        box.env["PATH"] += ":/usr/local/bin"
        try:
            # Box logs its progress to stdout, which here belongs to the controller's one JSON line.
            with contextlib.redirect_stdout(sys.stderr):
                box.start()
            listeners = box.listeners()
            check(listeners and all(x.startswith("127.0.0.1:") for x in listeners), "failed",
                  "desktop_not_loopback")
            box.sign_in()
            check(not box.links() and box.call("t3_environment_read")["environmentId"] == box.eid, "failed",
                  "desktop_unexpected")
        except BaseException:
            try:
                if box.token:
                    box.oauth("revoke", {"token": box.token})
            finally:
                with contextlib.redirect_stdout(sys.stderr):
                    box.stop()
            raise
        self.eid, self.url, self.token = box.eid, box.url + "/mcp", box.token
        return self

    def link(self, url, code, remote):
        check(self.eid != remote, "failed", "desktop_is_target")
        self.box.cli("environment", "link", "--from", "-", "--access", "read-only", data=f"{url} {code}\n")
        (row,) = self.box.links()
        check(row["environmentId"] == remote and row["access"] == "read-only" and row["status"] == "reachable",
              "failed", "desktop_link_unconfirmed")
        return row

    def __exit__(self, *_):
        box = self.box
        try:
            if box.proc and box.proc.poll() is None:
                try:
                    for row in box.links():
                        box.cli("environment", "unlink", row["environmentId"])
                    check(not box.links(), "failed", "desktop_unlink_failed")
                finally:
                    if box.token:
                        box.oauth("revoke", {"token": box.token})
                        check(not box.sessions(), "failed", "desktop_revoke_failed")
        finally:
            with contextlib.redirect_stdout(sys.stderr):
                box.stop()

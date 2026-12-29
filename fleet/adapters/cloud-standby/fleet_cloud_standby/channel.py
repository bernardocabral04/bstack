"""Mutual TLS over the tailnet. Both ends pin the other's certificate by SHA-256 of its DER form.

TLS 1.2 is the floor because macOS /usr/bin/python3 links LibreSSL 2.8.3, which has no TLS 1.3
and, as a server, finds no shared cipher with ECDSA keys. Use RSA-3072 identities on both ends.
The handshake proves possession of the pinned key. The pin, not a CA, decides who the peer is.
"""

import base64
import hmac
import json
import socket
import ssl
import struct

from .common import Stop, require, sha256_bytes, strict_json

MAX_FRAME = 24 << 20
CIPHERS = "ECDHE+AESGCM:ECDHE+CHACHA20"


def dial(ip, port):
    """Address actually dialled. Tests replace it to reach a loopback guest."""
    return ip, port


def client_context(cfg):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers(CIPHERS)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # replaced by the exact pin below
    try:
        ctx.load_cert_chain(str(cfg.certificate), str(cfg.key))
    except (OSError, ssl.SSLError):
        raise Stop("blocked", "identity_invalid")
    return ctx


def server_context(certificate, key, peer_certificate):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers(CIPHERS)
    ctx.verify_mode = ssl.CERT_REQUIRED
    try:
        ctx.load_cert_chain(str(certificate), str(key))
        ctx.load_verify_locations(cafile=str(peer_certificate))
    except (OSError, ssl.SSLError):
        raise Stop("blocked", "identity_invalid")
    return ctx


def pem_pin(path):
    with open(path, "rb") as f:
        pem = f.read().decode("ascii", "strict")
    return sha256_bytes(ssl.PEM_cert_to_DER_cert(pem))


def peer_pin(sock):
    der = sock.getpeercert(binary_form=True)
    require(der, "failed", "peer_certificate_missing")
    return sha256_bytes(der)


def send(sock, obj):
    data = json.dumps(obj, separators=(",", ":")).encode()
    require(len(data) <= MAX_FRAME, "failed", "frame_too_large")
    sock.sendall(struct.pack(">I", len(data)) + data)


def _exact(sock, n):
    chunks = []
    while n:
        b = sock.recv(min(n, 1 << 20))
        if not b:
            raise Stop("uncertain", "channel_closed")
        chunks.append(b)
        n -= len(b)
    return b"".join(chunks)


def receive(sock):
    (n,) = struct.unpack(">I", _exact(sock, 4))
    require(n <= MAX_FRAME, "failed", "frame_too_large")
    try:
        obj = strict_json(_exact(sock, n))
    except ValueError:
        raise Stop("uncertain", "channel_garbled")
    require(isinstance(obj, dict), "uncertain", "channel_garbled")
    return obj


def exchange(cfg, ip, port, pin, message, timeout):
    """One request per connection. Returns (observed pin, reply). Compares the pin if one is known."""
    addr = dial(ip, port)
    try:
        raw = socket.create_connection(addr, timeout=timeout)
    except OSError:
        raise Stop("uncertain", "guest_unreachable")
    try:
        with client_context(cfg).wrap_socket(raw) as s:
            seen = peer_pin(s)
            if pin is not None and not hmac.compare_digest(seen, pin):
                raise Stop("failed", "guest_certificate_changed")
            send(s, message)
            return seen, receive(s)
    except (OSError, ssl.SSLError):
        raise Stop("uncertain", "guest_channel_failed")
    finally:
        raw.close()


def b64(data):
    return base64.b64encode(data).decode("ascii")


def unb64(text):
    try:
        return base64.b64decode(text.encode("ascii"), validate=True)
    except (ValueError, AttributeError, UnicodeEncodeError):
        raise Stop("uncertain", "channel_garbled")

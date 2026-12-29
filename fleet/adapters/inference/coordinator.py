"""Trusted half of the remote bridge. Transport never supplies a CLI or a model."""

import base64
import hashlib
import json


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def require(ok):
    if not ok:
        raise ValueError("unverified remote turn")


class RemoteTurn:
    """Bind the remote receipt to an independently approved original history."""

    def __init__(self, fleet, name, generation, request, ticket):
        require(set(request) == {"environmentId", "threadId", "runId", "messages"})
        self.original = json.dumps(request, sort_keys=True, separators=(",", ":"))
        require(ticket == digest(self.original))
        self.ticket = ticket
        self.fleet = fleet
        self.name = name
        self.generation = str(generation)

    def call(self, action, persisted=None):
        body = json.loads(self.original)
        if persisted is not None:
            body["persisted"] = persisted
        result = self.fleet(
            "inference", action, self.name, "--generation", self.generation, body=body
        )

        return {**result, "ticket": self.ticket}

    def reconcile(self):
        # The guest cannot select this operation. The trusted caller may
        # explicitly resolve a lost effect receipt against the original grant.
        return self.call("reconcile")

    def start(self):
        proof = self.call("start")
        require(proof["status"] == "saved")
        return proof

    def handoff(self, persisted, proof):
        require(proof["ticket"] == self.ticket and proof["status"] == "saved")
        result = self.call("resume", persisted)
        require(result["status"] in ("issued", "complete"))
        for key in ("answerSha256", "contextSha256", "responseSha256", "model"):
            require(proof[key] == result[key])
        require(proof.get("effects") == result.get("effects"))
        suffix = result.get("suffix", "")
        require(digest(persisted + suffix) == proof["answerSha256"])
        return {
            "ticket": self.ticket,
            "digest": proof["answerSha256"],
            "payload": base64.b64encode(suffix.encode()).decode(),
        }

    def validate(self, persisted, packet, proof):
        require(packet["ticket"] == proof["ticket"] == self.ticket)
        suffix = base64.b64decode(packet["payload"], validate=True).decode()
        answer = persisted + suffix
        require(digest(answer) == packet["digest"] == proof["answerSha256"])
        return answer

    def confirm(self, persisted, packet, proof, receipt):
        answer = self.validate(persisted, packet, proof)
        ticket, checksum, size = receipt
        require(
            ticket == self.ticket
            and checksum == digest(answer)
            and size == len(answer.encode())
        )
        result = self.call("confirm", answer)
        require(result["status"] == "confirmed" and result["answerSha256"] == checksum)
        return result

"""Direct local owner. Fixed operations are selected by Fleet, never by the page."""
from decimal import Decimal
import hashlib
import re
import time

from . import ardia_guest, ardia_scripts as js, ardia_ui as ui, cloudcli, codex, eligibility_prices, profile
from .ardia import canonical, validate_reset
from .ardia_access import MODEL, TARGET, require, sha
from .ardia_browser import Browser
from .protocol import Outcome, blocked, failed, uncertain

CATALOGUE = eligibility_prices.NAMES
# Browser calls share 325 seconds. One attach can take 209 of them: three checks, the program and a pause.
# A turn may only use what is left, because an attach cut short can never be repeated.
ATTACH_SECONDS = 213
LOST_READS = 3


def rate_card(table):
    """Compare every eligible amount, allowing only equivalent decimal spellings."""
    if MODEL != "GPT-6 Luna Light" or not eligibility_prices.cheapest(table, "gpt-6-luna"):
        raise ValueError()
    return {name: tuple(map(Decimal, row)) for name, row in table.items()}


def prices(rows):
    try:
        return rate_card(eligibility_prices.catalogue(rows))
    except ValueError:
        raise blocked("price_unconfirmed") from None


def confirm_prices(visible):
    # A displayed page may have come from a stale browser cache. Fetch only
    # the public price page, with no account, browser or task data.
    try:
        current = rate_card(eligibility_prices.read_table())
    except eligibility_prices.OldQuote:
        raise blocked("price_stale") from None
    except Exception:
        raise blocked("price_unconfirmed") from None
    require(visible == current, "price_unconfirmed")


def tariff(table):
    """The public rate that was compared, never the cost of a turn. Equivalent spellings share one digest."""
    rows = {name: [format(value.normalize(), "f") for value in row] for name, row in table.items()}
    fresh, cached, output = rows["gpt-6-luna"]
    return dict(model="gpt-6-luna", unit="credits_per_million", input=fresh, cachedInput=cached, output=output,
                tableSha256=sha(canonical(rows)))


def decision_proof(rec, receipt):
    """Bind the receipt to one request. It detects divergence and is not a provider attestation."""
    request = {k: rec[k] for k in ("requestId", "nonce", "name", "generation", "messageSha256", "ardiaConfigSha256",
                                   "accountRef", "projectRef")}
    body = {k: v for k, v in receipt.items() if k != "proof"}
    return sha(canonical(["ardia-decision-v1", request, body]))


def identity(settings, view):
    reason = "identity_unconfirmed"
    require(isinstance(view, dict) and set(view) == {"profile", "accountId", "projectId"}
            and all(isinstance(v, str) for v in view.values())
            and re.fullmatch(r"[A-Za-z ]{3,64}\nPro", view["profile"])
            and re.fullmatch(r"[A-Za-z0-9_-]{8,128}", view["accountId"])
            and re.fullmatch(r"asenvcfg_[A-Za-z0-9_-]{8,119}", view["projectId"])
            and cloudcli.reference("acct", view["accountId"]) == settings["accountRef"]
            and cloudcli.reference("proj", view["projectId"]) == settings["projectRef"], reason)
    return view["profile"].split("\n")[0]


def body(rec, check=None):
    return profile.script(nonce=rec["nonce"], name=rec["name"], generation=rec["generation"],
                          port=rec["args"]["port"], t3_path=TARGET["t3Path"], t3_version=TARGET["t3Version"],
                          profile=rec["profile"], sample=True, first_task=rec["firstTask"], revision=check).encode()


def message(rec):
    return ("Fleet lab " + rec["nonce"] + ". The operator will run one local T3 and Git check via Desktop. "
            "Do not run commands, tools or desktop actions. No changes, retries, permissions or network. "
            "Reply only Ready. Script SHA256 " + (rec.get("scriptSha256") or sha(body(rec))))


def bound(rec, operator):
    binding = dict(profile=operator + "\nPro", nonce=rec["nonce"], message=message(rec),
                   environment=TARGET["environment"], model=MODEL, maxTurns=1, maxExtraCents=0)
    if rec.get("externalId"):
        binding["task"] = codex.task_url(rec["externalId"])
    return binding


def observation(binding, result, *, ready):
    if not isinstance(result, dict):
        raise failed("identity_mismatch")
    task = result.get("task")
    match = isinstance(task, str) and codex.TASK.fullmatch(task)
    if (not match or ("task" in binding and task != binding["task"])
            or any(binding[k] != result.get(k) for k in ("nonce", "model", "environment"))
            or result.get("control") is not False or type(result.get("videos")) is not int or result["videos"]
            or ready and not all(result.get(k) is True for k in ("finished", "desktop", "ready"))):
        raise failed("identity_mismatch")
    return match[1]


def label(rec):
    return "fleet-oai-" + sha(canonical([rec["requestId"], rec["nonce"]]))[:24]


class LocalOwner:
    def __init__(self, approval, journal):
        self.approval = approval
        self.browser = Browser(approval)
        self.journal = journal

    def save(self, row):
        copy = dict(row)
        copy["proof"] = sha(canonical(row))
        self.journal.put(copy)

    def bind(self, rec, *, new=False):
        self.rec = rec
        self.decision = None
        self.settled = None
        common = dict(requestId=rec["requestId"], nonce=rec["nonce"], label=label(rec),
                      config=self.approval.pin, policy=self.approval.policy)
        row = self.journal.get(rec["requestId"])
        if new:
            require(row is None, "request_conflict")
            row = dict(common, stage="opening")
        elif (not row or row.pop("proof", "") != sha(canonical(row))
              or not all(row.get(k) == v for k, v in common.items())):
            raise failed("record_changed")
        self.state = row

    def stage(self, stage, **fields):
        self.state.update(stage=stage, **fields)
        self.save(self.state)

    def program(self, script, *, data=None, limit=45):
        params = bound(self.rec, self.state["operator"]) if self.state.get("operator") else {}
        source = "const bound=" + canonical(params).decode() + ";\n"
        if data is not None:
            source += "const data=" + canonical(data).decode() + ";\n"
        return self.browser.evaluate(self.state, source + script, limit)

    def prepare(self):
        self.browser.open(self.state, self.save)
        operator = identity(self.approval.settings, self.program(ui.REVIEW))
        visible = prices(self.program(ui.PRICES))
        self.stage("selecting", operator=operator)
        started = time.time_ns() // 1_000_000
        quota = self.program(ui.PREPARE, limit=80)
        self.stage("selected")
        left = [quota, self.program(ui.ALLOWANCE)]
        for value in left:
            require(type(value) is int and 0 < value <= 100, "quota_unconfirmed")
        self.approval.check()
        confirm_prices(visible)
        observed, wall = time.monotonic(), time.time_ns() // 1_000_000
        self.approval.check()
        require(started <= wall, "price_stale")
        # PREPARE read credits, auto-reload and Fast after startedMs. The policy pins that program by digest.
        receipt = dict(version=1, startedMs=started, observedMs=wall, validMs=ui.DECISION_SECONDS * 1000,
                       quotaPercent=left, tariff=tariff(visible), policySha256=self.approval.policy,
                       turnCost="unknown")
        receipt["proof"] = decision_proof(self.rec, receipt)
        # A decision is usable only for this process and this draft. Recovery
        # can inspect a previous send but cannot reconstruct this permission.
        self.decision = dict(requestId=self.rec["requestId"], nonce=self.rec["nonce"], observed=observed,
                             observedMs=wall, phase="drafting", receipt=receipt)

    def confirm(self, saved):
        """Before "sending", compare the durable receipt with this process's decision. Never grant one from it."""
        decision = self.decision
        require(decision and decision["phase"] == "sending" and self.rec["phase"] == "drafting"
                and canonical(saved) == canonical(self.rec)
                and canonical(saved.get("decision")) == canonical(decision["receipt"])
                and decision["receipt"]["proof"] == decision_proof(saved, decision["receipt"]), "price_unconfirmed")
        wall = time.time_ns() // 1_000_000 - decision["observedMs"]
        require(0 <= time.monotonic() - decision["observed"] < ui.DECISION_SECONDS
                and 0 <= wall < ui.DECISION_SECONDS * 1000, "price_stale")

    def consume(self, phase):
        decision, self.decision = self.decision, None
        require(decision and decision["requestId"] == self.rec["requestId"]
                and decision["nonce"] == self.rec["nonce"] and decision["phase"] == phase == self.rec["phase"],
                "price_unconfirmed")
        require(0 <= time.monotonic() - decision["observed"] < ui.DECISION_SECONDS, "price_stale")
        return decision

    def draft(self):
        decision = self.consume("drafting")
        require(self.program(ui.DRAFT, data=dict(observedMs=decision["observedMs"])) is True, "draft_unconfirmed")
        self.decision = dict(decision, phase="sending")

    def refuse(self):
        stage = self.state["stage"]
        if stage == "opening":
            # Only the process that failed while reading may say so. A missing record proves nothing.
            require(self.browser.unopened is self.state and "window" not in self.state
                    and self.journal.get(self.state["requestId"]) is None, "tab_unconfirmed")
            self.approval.check()
            self.stage("closed")
            return
        if stage in ("selected", "selecting"):
            self.stage("restoring")
            report = self.program(ui.RESET_UNUSED, limit=70)
            validate_reset(report)
            self.stage("restored", reset=report)
        require(self.state["stage"] in ("joined", "restored", "closing", "closed"), "tab_unconfirmed")
        if self.state["stage"] != "closed":
            self.browser.close(self.state, self.save)

    def identify(self, *, send=False):
        if send:
            decision = self.consume("sending")
            seen = self.program(ui.SEND, data=dict(observedMs=decision["observedMs"]))
        else:
            seen = self.program(ui.IDENTIFY)
        return observation(bound(self.rec, self.state["operator"]), seen, ready=False)

    def settle(self, task):
        """Read the turn to its end. No click and no record, so an interrupted reading can be repeated."""
        binding = bound(self.rec, self.state["operator"])
        require(binding["task"] == task, "identity_mismatch")
        require(self.state["stage"] in ("selected", "waiting"), "terminal_unconfirmed")
        self.settled, lost = None, 0
        while lost < LOST_READS and self.browser.end - time.monotonic() > ATTACH_SECONDS:
            try:
                seen = self.program(ui.WAIT, limit=55)
            except Outcome as error:
                if error.reason != "browser_unavailable":
                    raise
                lost += 1
            else:
                lost = 0
                observation(binding, seen, ready=False)
                if seen.get("finished") is True and seen.get("desktop") is True:
                    observation(binding, seen, ready=True)
                    if self.browser.end - time.monotonic() < ATTACH_SECONDS:
                        break
                    self.settled = seen
                    return
            time.sleep(1)
        raise uncertain("turn_unfinished")

    def call(self, operation, *, task):
        binding = bound(self.rec, self.state["operator"])
        require(binding["task"] == task, "identity_mismatch")
        if operation == "attach":
            seen, self.settled = self.settled, None
            require(seen is not None and self.state["stage"] in ("selected", "waiting"), "terminal_unconfirmed")
            observation(binding, seen, ready=True)
            self.state.pop("waitFor", None)
            self.stage("attaching", observed=seen)
            require(self.program(ui.ATTACH, limit=150) is True, "terminal_unconfirmed")
            time.sleep(2)
            self.stage("attached")
        elif operation != "attached" or self.state["stage"] != "attached":
            raise uncertain("terminal_unconfirmed")
        observation(binding, self.state["observed"], ready=True)
        return dict(unused=True, binding=binding, observed=self.state["observed"])

    def evaluate(self, binding, script):
        require(binding == bound(self.rec, self.state["operator"]), "identity_mismatch")
        if script in (js.LIVE + js.EMPTY, js.LIVE + js.VIDEO):
            return self.program(script)
        require(script == js.RESTORE, "terminal_action_unsupported")
        return self.program(js.RESTORE, limit=70)

    def submit(self, binding, program, seed):
        check = self.approval.revision if "task" in self.rec else None
        if (binding != bound(self.rec, self.state["operator"]) or program != body(self.rec, check)
                or seed != hashlib.sha256(canonical(binding) + program).digest()
                or self.state["stage"] != "attached"):
            raise failed("identity_mismatch")
        data = ardia_guest.payload(program, seed)
        self.stage("submitting")
        require(self.program(ui.LOADER, data={"command": data["command"]}) is True, "terminal_unconfirmed")
        time.sleep(1)
        require(self.program(ui.SUBMIT, data={"lines": data["lines"]}, limit=90) is True, "terminal_unconfirmed")

    def close(self, binding, *, proof=None):
        require((proof is None and "task" not in self.rec)
                or ("task" in self.rec and isinstance(proof, str) and re.fullmatch(r"[a-f0-9]{64}", proof)),
                "terminal_unconfirmed")
        require(binding == bound(self.rec, self.state["operator"]) and self.state["stage"] == "submitting",
                "terminal_unconfirmed")
        require(self.program(ui.EXIT) is True, "terminal_unconfirmed")
        time.sleep(2)
        require(self.program(ui.CLOSE) == self.state["observed"], "terminal_unconfirmed")
        self.stage("returned", **({"terminalProof": proof} if proof is not None else {}))

    def archive(self):
        require(self.state["stage"] == "returned", "terminal_unconfirmed")
        require(self.program(ui.ARCHIVE) is True, "archive_unconfirmed")

    def history(self):
        for _ in range(2):
            require(self.program(ui.HISTORY) is True, "archive_unconfirmed")

    def finish(self, archive_proof):
        if self.state["stage"] == "returned":
            self.stage("restored", archiveProof=archive_proof)
        require(self.state["stage"] in ("restored", "closing", "closed")
                and self.state.get("archiveProof") == archive_proof, "tab_unconfirmed")
        if self.state["stage"] != "closed":
            self.browser.close(self.state, self.save)

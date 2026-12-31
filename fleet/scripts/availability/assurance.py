"""Verify collected Git availability against private records. Offline, read only.

Run before deleting the operator folders. Status 0 covers the recorded Git
measurement only. It never authorizes provisioning, work or production.
"""
import argparse
from collections import defaultdict
import hmac
import json
import os
from pathlib import Path
import re
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True

import guest  # noqa: E402
import observer  # noqa: E402
import relay_operator  # noqa: E402
import report  # noqa: E402
from assurance_records import (  # noqa: E402
    HEX, PROVIDERS, Invalid, bill, decode, digest, directory, manager, need, number,
    original_openai, read, resource,
)


def pair(doc):
    name, gen = doc["name"], doc["generation"]
    need(type(name) is str and relay_operator.NAME.fullmatch(name)
         and type(gen) is int and 0 < gen <= 999999, "generation_invalid")
    return name, gen


def match(a, b):
    return pair(a) == pair(b) and all(a[k] == b[k] for k in guest.IDENTITY)


def pin_collection(folder, state, missing):
    """Use the observer's terminal digest, not a hash supplied in the conclusion."""
    manifest = decode(read(folder / "manifest.json"))
    trial = manifest["trial"]
    need(type(manifest["requestId"]) is str and relay_operator.NAME.fullmatch(manifest["requestId"])
         and trial == digest(b"fleet availability " + manifest["requestId"].encode())[:16], "trial_mismatch")
    need(type(manifest["version"]) is int and manifest["version"] == 1
         and HEX.fullmatch(manifest["digest"]), "manifest_invalid")
    root, finished = state / trial, state / "finished" / (trial + ".json")
    raw = read(folder / "journal.jsonl", 128 << 20)
    need(raw.endswith(b"\n"), "journal_partial")
    if os.path.lexists(root):
        directory(root)
        need(guest.canonical(decode(read(root / "manifest.json"))) == guest.canonical(manifest), "manifest_changed")
        end = decode(read(root / "done.json"))
        need(read(root / "journal.jsonl", 128 << 20) == raw, "journal_changed")
    elif os.path.lexists(finished):
        end = decode(read(finished))
        need(end["requestId"] == manifest["requestId"], "trial_mismatch")
        if "manifestSha256" not in end:
            missing.add("manifest_unbound")
        else:
            need(end["manifestSha256"] == digest(guest.canonical(manifest)), "manifest_changed")
    else:
        missing.add("observer_final_missing")
        end = None
    if end is not None:
        need(end["journal"] == digest(raw), "journal_changed")
    rows = [decode(line) for line in raw.splitlines()]
    need(len(rows) >= 2 and rows[0]["event"] == "start" and rows[-1]["event"] == "end"
         and sum(e["event"] == "end" for e in rows) == 1, "journal_order")
    if end is not None:
        need(end["status"] == rows[-1]["status"], "end_mismatch")
    need(type(manifest["slots"]) is int and 1 <= manifest["slots"] <= 1440
         and number(manifest["period"]) and 0 < manifest["period"] <= 60, "schedule_invalid")
    names = set(manifest["providers"])
    common = {"start", "end", "observer_restarted", "journal_tail_discarded", "clock_step", "observer_suspended"}
    scoped = {"identity", "probe", "receipt", "usage", "outcome", "lifecycle", "expired", "conflict",
              "work_after_expiry", "superseded_worker_active", "worker_restarted", "boot_changed",
              "suspension_inferred", "budget_exceeded"}
    need(names and names <= set(PROVIDERS) and all(
        (r["event"] in common and "provider" not in r) or (r["event"] in scoped and r.get("provider") in names)
        for r in rows), "provider_unexpected")
    if names != set(PROVIDERS):
        missing.add("provider_missing")
    o = manifest["objective"]
    need(number(o["availability"]) and 0.01 <= o["availability"] <= 1
         and number(o["maxRecoverySeconds"]) and 1 <= o["maxRecoverySeconds"] <= 86400
         and type(o["maxUnobservedSlots"]) is int and 0 <= o["maxUnobservedSlots"] <= manifest["slots"],
         "objective_invalid")
    for spec in manifest["providers"].values():
        need(type(spec["workers"]) is int and 1 <= spec["workers"] <= 100
             and number(spec["timeout"]) and 0 < spec["timeout"] <= manifest["period"] * .75
             and all(type(spec["budget"][k]) is int and 0 <= spec["budget"][k] <= 1e9
                     for k in ("maxTurns", "maxCostCents")), "provider_invalid")
        if spec.get("laboratory") is not False:
            missing.add("laboratory_or_unknown")
        if spec["probe"]["sha256"] != observer.sha(HERE / "relay_probe.py"):
            missing.add("probe_unrecognized")
    if manifest.get("code") != {n: observer.sha(HERE / n) for n in ("observer.py", "guest.py", "report.py")}:
        missing.add("observer_unrecognized")
    result = report.build(manifest, raw)
    need(result["journalSha256"] == digest(raw), "journal_changed")
    if guest.canonical(result) != guest.canonical(decode(read(folder / "report.json", 32 << 20))):
        raise Invalid("report_changed")
    start, stop = rows[0], rows[-1]
    need(all(number(r[k]) for r in (start, stop) for k in ("at", "steady", "real"))
         and number(stop["elapsed"]), "clock_invalid")
    # report.build rounds durations. Check both raw clocks independently.
    if (not result["duration"]["countsAs24h"] or start["virtual"] is not False
            or min(stop[k] - start[k] for k in ("steady", "real")) < 86400 or stop["elapsed"] < 86400):
        missing.add("not_a_real_day")
    if any(r["event"] == "clock_step" or r["event"] == "observer_restarted" and r["host"] for r in rows):
        missing.add("clock_unconfirmed")
    return manifest, rows, result


def conclusion(folder, manifest, result, missing):
    files = sorted(folder.glob("conclusion-*.json"))
    if not files:
        missing.add("closing_missing")
        return {}
    need([p.name for p in files] == [f"conclusion-{i:04d}.json" for i in range(1, len(files) + 1)],
         "closing_sequence")
    doc = decode(read(files[-1], 16 << 20))
    need(type(doc["version"]) is int and doc["version"] == 1 and doc["trial"] == result["trial"]
         and doc["duration"] == result["duration"] and doc["observer"] == result["observer"]
         and type(doc["complete"]) is bool and type(doc["missing"]) is list
         and doc["journalSha256"] == result["journalSha256"]
         and set(doc["providers"]) <= set(manifest["providers"]), "closing_mismatch")
    if doc["complete"] is not True or doc["missing"]:
        missing.add("closing_incomplete")
    return doc["providers"]


def verify_work(name, spec, rows, manifest, identities):
    """Verify all authenticated receipts and count distinct, timely workers of each minute."""
    announced, probes, outcomes, seen = set(), {}, {}, set()
    workers, last = defaultdict(set), {}
    sequences, newest, challenges = set(), {}, set()
    start, period = rows[0]["steady"], manifest["period"]
    receipts = 0
    for row in rows:
        event = row["event"]
        if row.get("provider") != name:
            continue
        if event == "identity":
            key = pair(row)
            need(key not in announced and key in identities and match(row, identities[key]), "identity_mismatch")
            announced.add(key)
            newest[key[0]] = max(newest.get(key[0], 0), key[1])
            continue
        if event in ("probe", "outcome"):
            index = row["index"]
            need(type(index) is int and 0 <= index < manifest["slots"], "slot_invalid")
            if event == "probe":
                need(index == len(outcomes) and index not in probes and row["challenge"] not in challenges
                     and re.fullmatch("[a-f0-9]{32}", row["challenge"]),
                     "probe_repeated")
                probes[index] = row
                challenges.add(row["challenge"])
            else:
                need(index == len(outcomes) and row["class"] in ("worked", "unobserved", "unavailable"),
                     "outcome_invalid")
                outcomes[index] = row
            continue
        if event != "receipt":
            continue
        rec = row["receipt"]
        key, index = pair(rec), rec["index"]
        need(key in announced and match(rec, identities[key]) and set(rec) == observer.RECEIPT
             and type(rec["version"]) is int and rec["version"] == 1, "receipt_identity")
        me = identities[key]
        need(type(index) is int and index in probes and rec["trial"] == manifest["trial"]
             and rec["challenge"] == probes[index]["challenge"] and (key, index) not in seen, "challenge_mismatch")
        raw = guest.content(rec["trial"], index, rec["challenge"], *key)
        need(rec["result"] == guest.blob(raw) and hmac.compare_digest(guest.sign(me["key"], rec), rec["mac"]),
             "receipt_invalid")
        # A guest claims at most one Git job per slot of this trial. A lost
        # answer can leave gaps, and a later lookup may arrive out of order.
        seq = rec["seq"]
        need(type(seq) is int and 1 <= seq <= index + 1 and (key, seq) not in sequences, "sequence_invalid")
        sequences.add((key, seq))
        need(all(number(rec[k]) and rec[k] >= 0 for k in ("startedAt", "durationMs", "uptime"))
             and rec["startedAt"] <= me["expiresAt"], "receipt_expired")
        need(type(row["late"]) is bool and all(number(row[k]) for k in ("sent", "received", "at", "steady"))
             and probes[index]["steady"] <= row["sent"] <= row["received"] <= row["steady"], "receipt_timing")
        if not row["late"]:
            need(key[1] == newest[key[0]], "superseded_generation")
            need(index not in outcomes and start + index * period <= probes[index]["steady"]
                 and row["received"] < start + (index + 1) * period
                 and row["received"] - row["sent"] <= spec["timeout"], "receipt_late")
            workers[index].add(key[0])
        else:
            need(index in outcomes, "late_before_outcome")
        last[key] = max(last.get(key, 0), row["at"])
        seen.add((key, index))
        receipts += 1
    for index, row in outcomes.items():
        if row["class"] == "worked":
            need(len(workers[index]) >= spec["workers"] and type(row["proven"]) is int
                 and row["proven"] == len(workers[index]), "workers_missing")
    return announced, last, receipts


def channels(folders, manifest):
    found = {}
    for folder in folders:
        path = directory(folder)
        raw = read(path / "channel.json")
        c = decode(raw)
        # channel() validates the schema. Do not construct an Operator or
        # call a relay, execute a probe, or run any of the argv in this file.
        need(type(c["version"]) is int and c == relay_operator.channel(path), "channel_changed")
        name = c["provider"]
        need(name not in found and name in manifest["providers"], "channel_unexpected")
        need(manifest["providers"][name]["probe"]["args"] == [str(path), digest(raw)], "channel_mismatch")
        found[name] = (path, c)
    return found


def inventories(folder, name, used, missing):
    launches, identities = {}, {}
    for path in sorted(directory(folder / "launches").iterdir()):
        directory(path)
        doc = decode(read(path / "launch.json"))
        key = pair(doc)
        need(key not in launches and path.name == f"{key[0]}-g{key[1]}" and number(doc["at"])
             and number(doc["hours"]) and 0 < doc["hours"] <= relay_operator.LIFE / 3600
             and HEX.fullmatch(doc["proof"]), "launch_invalid")
        launches[key] = (path, doc)
        if not os.path.lexists(path / "identity.json"):
            missing.add("launch_without_identity")
            continue
        me = decode(read(path / "identity.json"))
        need(pair(me) == key and set(me) == {*guest.IDENTITY, "key", "expiresAt"} and HEX.fullmatch(me["key"])
             and number(me["expiresAt"])
             and doc["at"] < me["expiresAt"] <= doc["at"] + relay_operator.ENROLL + doc["hours"] * 3600
             and re.fullmatch("direct-[a-f0-9]{32}", me["environmentId"])
             and re.fullmatch(("ant-" if name == "anthropic" else "launch-") + "[a-f0-9]{32}", me["externalId"]),
             "identity_invalid")
        for field in ("externalId", "environmentId", "key"):
            need(me[field] not in used, "identity_reused")
            used.add(me[field])
        identities[key] = me
    if not launches:
        missing.add("no_launches")
    return launches, identities


def check_closing(path, row, latest, turns, missing):
    need(row["turns"] == turns and type(row["turns"]) is int, "turns_mismatch")
    need(type(row["missing"]) is list and row["release"] in ("unproven", "confirmed")
         and row["executor"] in ("unproven", "stopping", "stopped", "limit_passed", "never_enrolled"),
         "closing_invalid")
    if row["executor"] != "stopped":
        if row["executor"] == "never_enrolled":
            raise Invalid("registration_mismatch")
        missing.add("stop_unconfirmed")
    history = sorted(path.glob("settled-*.json"))
    if not history:
        missing.add("settlement_missing")
        return
    need([p.name for p in history] == [f"settled-{i:04d}.json" for i in range(1, len(history) + 1)],
         "settlement_sequence")
    previous = None
    for file in history:
        entry = decode(read(file))
        need(set(entry) == {"archived", "released", "tokens", "costCents", "evidence", "at"}
             and type(entry["archived"]) is bool and type(entry["released"]) is bool
             and all(entry[k] is None or number(entry[k]) and 0 <= entry[k] < 1e12 for k in ("costCents", "tokens"))
             and (HEX.fullmatch(entry["evidence"]) if entry["evidence"] is not None
                  else not entry["released"] and entry["costCents"] is None), "settlement_invalid")
        need(number(entry["at"]) and (previous is None or previous <= entry["at"]), "settlement_chronology")
        previous = entry["at"]
    need(type(entry["archived"]) is bool and type(entry["released"]) is bool
         and row["archived"] is entry["archived"] and (row["release"] == "confirmed") is entry["released"]
         and all(row[k] == entry[k] for k in ("costCents", "tokens", "evidence")), "settlement_changed")
    if not entry["archived"] or not entry["released"] or entry["costCents"] is None or row["missing"]:
        missing.add("settlement_incomplete")
    need(number(entry["at"]) and entry["at"] >= latest, "settlement_chronology")


def verify_usage(name, rows, config, launches, limit, missing):
    """Tie each historical reservation to a launch. A later update cannot hide an overrun."""
    expected = {f"launch-{key}-g{gen}" for key, gen in launches}
    seen = {}
    exceeded = False
    for row in rows:
        if row.get("provider") != name or row["event"] != "usage":
            continue
        entry = row["entry"]
        need(entry["id"] in expected and type(entry["turns"]) is int
             and entry["turns"] == config["turnsPerLaunch"]
             and all(entry[k] is None or number(entry[k]) and entry[k] >= 0 for k in ("tokens", "costCents")),
             "usage_invalid")
        seen[entry["id"]] = entry["costCents"] or 0
        exceeded |= sum(seen.values()) > limit["maxCostCents"]
    if set(seen) != expected:
        missing.add("usage_unconfirmed")
    return exceeded


def evaluate(verdict, valid):
    if "missed" in verdict:
        return "missed"
    return "met" if valid and verdict and set(verdict) == {"met"} else "unknown"


def budget(spec, costs, turns, ceiling, missing):
    limit = spec["budget"]
    cents = sum(amount for amount, _ in costs)
    currencies = {unit for _, unit in costs}
    if len(currencies) > 1:
        missing.add("currency_mixed")
    if limit["maxCostCents"] != 0:
        missing.add("budget_currency_unknown")
    if turns > min(limit["maxTurns"], ceiling) or cents > 0 and limit["maxCostCents"] == 0:
        return "missed"
    return "met" if not missing else "unknown"


def provider(name, channel, closing, manifest, rows, result, audit, docs, client, used):
    folder, config = channel
    spec, measurements = manifest["providers"][name], result["providers"][name]
    missing = set()
    if config["laboratory"] is not False:
        missing.add("laboratory_channel")
    launches, identities = inventories(folder, name, used, missing)
    announced, last, receipts = verify_work(name, spec, rows, manifest, identities)
    exceeded = verify_usage(name, rows, config, launches, spec["budget"], missing)
    if measurements["work"]["unseenExecutions"]:
        missing.add("receipt_missing")
    if announced != set(launches):
        missing.add("unobserved_launch")
    closed = {}
    if closing is None or closing["closed"] is not True:
        missing.add("closing_incomplete")
    if closing:
        need(closing["slots"] == measurements["slots"], "closing_slots")
        for row in closing["closing"]:
            key = pair(row)
            need(key not in closed and key in launches, "closing_launch_mismatch")
            closed[key] = row
    if set(closed) != set(launches):
        missing.add("closing_missing_launch")
    costs = []
    for key, (path, launch) in launches.items():
        if key not in identities or key not in closed:
            continue
        me, row = identities[key], closed[key]
        latest = last.get(key, launch["at"])
        need(launch["at"] <= latest, "launch_chronology")
        check_closing(path, row, latest, config["turnsPerLaunch"], missing)
        ref = resource(name, me["externalId"]) if name == "anthropic" else original_openai(path, launch, me, client)
        if ref:
            need(ref not in used, "resource_repeated")
            used.add(ref)
        amount = bill(audit, name, ref, row, latest, docs, used, missing)
        if amount is not None:
            costs.append(amount)
    if len(costs) != len(launches):
        missing.add("cost_unconfirmed")
    turns = len(launches) * config["turnsPerLaunch"]
    if closing and set(closed) == set(launches):
        need(closing["cost"]["turns"] == turns, "turns_mismatch")
        if len(costs) == len(launches):
            need(closing["cost"]["costCents"] == sum(c for c, _ in costs), "cost_mismatch")
    goals = {k: v for k, v in measurements["objective"].items() if k not in ("budget", "overall")}
    goals["budget"] = budget(spec, costs, turns, config["maxTurns"], missing)
    if exceeded or measurements["violations"].get("budget_exceeded"):
        goals["budget"] = "missed"
    return dict(launches=len(launches), receipts=receipts, confirmedBills=len(costs), turnsReserved=turns,
                slots=measurements["slots"], goals=goals, missing=sorted(missing))


def verdict(missing, providers):
    reasons = sorted(set(missing) | {name + ":" + k for name, row in providers.items() for k in row["missing"]})
    objective = evaluate([v for p in providers.values() for v in p["goals"].values()], not reasons)
    return dict(evidence="incomplete" if reasons else "proven", objective=objective, reasons=reasons,
                providers=providers)


def assess(folder, state, channel_dirs, audit_file=None, docs=None, client=None):
    missing, providers, used = set(), {}, set()
    folder = directory(folder)
    manifest, rows, result = pin_collection(folder, directory(state), missing)
    closes = conclusion(folder, manifest, result, missing)
    audit = manager(audit_file, time.time()) if audit_file else None
    if audit is None:
        missing.add("manager_unconfirmed")
    sources = channels(channel_dirs, manifest)
    for name in PROVIDERS:
        if name not in sources:
            missing.add(name + ":channel_missing")
            continue
        providers[name] = provider(name, sources[name], closes.get(name), manifest, rows, result, audit,
                                   docs, client, used)
    return verdict(missing, providers)


def exit_code(doc):
    if doc["evidence"] == "contradictory":
        return 3
    if doc["evidence"] != "proven" or doc["objective"] == "unknown":
        return 5
    return 0 if doc["objective"] == "met" else 4


def run(*args, **kwargs):
    try:
        doc = assess(*args, **kwargs)
    except FileNotFoundError:
        doc = verdict({"file_missing"}, {})
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, RuntimeError, OverflowError,
            relay_operator.Refused) as exc:
        reason = str(exc) if isinstance(exc, Invalid) else "input_invalid"
        doc = dict(evidence="contradictory", objective="unknown", reasons=[reason], providers={})
    return dict(version=1, scope="git-roundtrip-v1", basis="recorded_evidence", canSend=False,
                productionAuthorized=False, **doc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("collection", type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--channel", action="append", type=Path, default=[])
    parser.add_argument("--manager", type=Path)
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--openai-run", type=Path)
    opt = parser.parse_args()
    doc = run(opt.collection, opt.state, opt.channel, opt.manager, opt.evidence, opt.openai_run)
    print(json.dumps(doc, sort_keys=True))
    return exit_code(doc)


if __name__ == "__main__":
    sys.exit(main())

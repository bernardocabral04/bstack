"""Pure reading of a journal. No clock, no network and nothing filled in by assumption."""

import hashlib
import json
from collections import Counter

DAY = {"slots": 1440, "period": 60}


class JournalError(ValueError):
    pass


def parse(raw):
    """Complete lines only. A line still being written is not evidence."""
    return [json.loads(x) for x in raw[: raw.rfind(b"\n") + 1].splitlines()]


def spread(values):
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    return {"min": v[0], "median": v[len(v) // 2], "p95": v[min(len(v) - 1, int(len(v) * 0.95))],
            "max": v[-1]}  # fmt: skip


def ratio(a, b):
    # Truncated, so 1439 of 1440 can never read as 100 %.
    return int(a / b * 1e6) / 1e6 if b else None


def outages(by_index, receipts, planned):
    """Runs of slots without proven work. The cadence only bounds their duration."""
    runs, run = [], []
    for i in [*range(planned), None]:
        row = by_index.get(i)
        if i is not None and row is not None and row["class"] != "worked":
            run.append(row)
        elif run:
            runs.append(run)
            run = []
    result = []
    for run in runs:
        first, last = run[0]["index"], run[-1]["index"]
        before = receipts.get(first - 1)
        after = receipts.get(last + 1)
        bad = [r["steady"] for r in run if r["class"] == "unavailable"]
        same_host = before and after and after["received"] > before["received"]
        how = None
        if before and after:
            a, b = before["receipt"], after["receipt"]
            how = (
                "other_worker" if (a["name"], a["generation"]) != (b["name"], b["generation"])
                else "same_boot" if a["boot"] == b["boot"] else "new_boot"
            )  # fmt: skip
        result.append({
            "first": first, "last": last, "slots": len(run),
            "startup": before is None and first == 0,
            "causes": dict(Counter(r["cause"] for r in run)),
            "unobservedSlots": sum(r["class"] == "unobserved" for r in run),
            "recovered": after is not None,
            "recoveredAs": how,
            "atLeastSeconds": round(bad[-1] - bad[0], 3) if len(bad) > 1 and bad[-1] > bad[0] else 0,
            "atMostSeconds": round(after["received"] - before["sent"], 3) if same_host else None,
        })  # fmt: skip
    return result


def coverage(by_index, timely):
    """How long work was really seen, by generation and without interruption."""
    generations = {}
    for i in sorted(timely):
        r = timely[i]
        key = (r["receipt"]["name"], r["receipt"]["generation"])
        g = generations.setdefault(key, {"name": key[0], "generation": key[1], "first": i, "worked": 0,
                                         "from": r["at"], "boots": set()})  # fmt: skip
        g.update(last=i, worked=g["worked"] + 1, to=r["at"])
        g["boots"].add(r["receipt"]["boot"])
    longest, start = None, None
    for i in sorted(timely):
        if by_index.get(i, {}).get("class") != "worked":
            continue
        if start is None or by_index.get(i - 1, {}).get("class") != "worked":
            start = i
        run = {"first": start, "last": i, "slots": i - start + 1,
               "seconds": round(timely[i]["at"] - timely[start]["at"], 3)}  # fmt: skip
        if longest is None or run["slots"] > longest["slots"]:
            longest = run
    return {
        "longestRun": longest,
        "generations": [
            {**{k: g[k] for k in ("name", "generation", "first", "last", "worked")},
             "boots": len(g["boots"]), "seconds": round(g["to"] - g["from"], 3)}
            for g in generations.values()
        ],
    }  # fmt: skip


def provider(name, spec, rows, planned, objective):
    mine = [r for r in rows if r.get("provider") == name]
    done = [r for r in mine if r["event"] == "outcome"]
    by_index = {r["index"]: r for r in done}
    if len(by_index) != len(done) or any(not 0 <= i < planned for i in by_index):
        raise JournalError(f"{name}: duplicated or unknown slot")
    seen = [r for r in mine if r["event"] == "receipt"]
    keys = {(r["receipt"]["name"], r["receipt"]["generation"], r["receipt"]["index"]) for r in seen}
    if len(keys) != len(seen):
        raise JournalError(f"{name}: duplicated receipt")
    timely = {}
    for r in seen:
        if not r["late"]:
            timely.setdefault(r["receipt"]["index"], r)
    kinds = Counter(r["class"] for r in done)
    if any(r["class"] == "worked" and r["index"] not in timely for r in done):
        raise JournalError(f"{name}: worked slot without a receipt")
    worked, away = kinds["worked"], kinds["unavailable"]
    unknown, pending = kinds["unobserved"], planned - len(done)
    http = [r for r in done if r.get("http") and 200 <= r["http"] < 300]
    down = outages(by_index, timely, planned)
    events = Counter(r["event"] for r in mine)
    usage = {r["entry"]["id"]: r["entry"] for r in mine if r["event"] == "usage"}
    reported = any(r.get("usage") for r in done)

    def total(key):
        if not reported or any(e[key] is None for e in usage.values()):
            return None  # unknown is not zero
        return sum(e[key] for e in usage.values())

    cost = {
        "reported": reported,
        "entries": len(usage),
        **{k: total(k) for k in ("turns", "tokens", "costCents")},
        "knownCostCents": sum(e["costCents"] or 0 for e in usage.values()),
        "entriesWithoutCost": sum(e["costCents"] is None for e in usage.values()),
    }
    seq = {}
    for r in seen:
        key = (r["receipt"]["name"], r["receipt"]["generation"])
        seq[key] = max(seq.get(key, 0), r["receipt"]["seq"])
    low, high = worked, worked + unknown + pending
    goal = objective["availability"] * planned
    real_down = [o for o in down if not o["startup"]]
    longest = [o["atMostSeconds"] for o in real_down]
    limit = objective["maxRecoverySeconds"]
    # A lower bound above the limit is a miss. An unknown upper bound proves nothing.
    if any(o["atLeastSeconds"] > limit for o in real_down):
        recovery = "missed"
    elif pending or any(x is None or x > limit for x in longest):
        recovery = "unknown"
    else:
        recovery = "met"
    violations = {
        k: events[k]
        for k in ("conflict", "work_after_expiry", "superseded_worker_active", "budget_exceeded")
        if events[k]
    }
    spent = [cost["turns"], cost["costCents"]]
    limits = [spec["budget"]["maxTurns"], spec["budget"]["maxCostCents"]]
    verdict = {
        "availability": "met" if low >= goal else "missed" if high < goal else "unknown",
        "recovery": recovery,
        "observation": "met" if unknown + pending <= objective["maxUnobservedSlots"]
        else "unknown" if unknown <= objective["maxUnobservedSlots"] else "missed",
        "integrity": "missed" if violations else "met",
        "budget": "missed" if events["budget_exceeded"]
        else "unknown" if None in spent
        else "met" if all(a <= b for a, b in zip(spent, limits)) else "missed",
    }  # fmt: skip
    return {
        "slots": {"planned": planned, "worked": worked, "unavailable": away,
                  "unobserved": unknown, "pending": pending},
        "causes": dict(Counter(r["cause"] for r in done if r["cause"])),
        "availability": {
            "proven": ratio(low, planned),
            "atMost": ratio(high, planned),
            "whileObserved": ratio(worked, worked + away),
        },
        "coverage": coverage(by_index, timely),
        "http": {"responses2xx": len(http),
                 "withoutWork": sum(r["class"] != "worked" for r in http)},
        "capacity": {
            "required": spec["workers"],
            "provenWorkers": spread(r["proven"] for r in done if "proven" in r),
            **{k: spread(r["receipt"]["capacity"].get(k) for r in seen)
               for k in ("cpus", "memAvailableMiB", "diskFreeMiB", "load1")},
            "jobMs": spread(r["receipt"]["durationMs"] for r in seen),
            "answerSeconds": spread(r["seconds"] for r in done if r["class"] == "worked"),
        },
        "work": {
            "receipts": len(seen),
            "late": sum(r["late"] for r in seen),
            "challenges": events["probe"],
            # The VM ran jobs whose receipt never arrived here.
            "unseenExecutions": sum(seq.values()) - len(seen),
        },
        "lifecycle": {
            **{k: events[k] for k in ("identity", "boot_changed", "worker_restarted",
                                      "suspension_inferred", "expired")},
            "suspendedSecondsAtLeast": round(
                sum(r["seconds"] for r in mine if r["event"] == "suspension_inferred"), 3),
            "declared": [{k: r[k] for k in ("at", "name", "generation", "state", "expiresAt")}
                         for r in mine if r["event"] == "lifecycle"],
        },
        "outages": down,
        "violations": violations,
        "cost": cost,
        "objective": {**verdict, "overall": "missed" if "missed" in verdict.values()
                      else "unknown" if "unknown" in verdict.values() else "met"},
    }  # fmt: skip


def build(manifest, raw):
    rows = parse(raw)
    planned, period = manifest["slots"], manifest["period"]
    starts = [r for r in rows if r["event"] == "start"]
    if len(starts) > 1:
        raise JournalError("more than one start")
    ends = [r for r in rows if r["event"] == "end"]
    names = list(manifest["providers"])
    result = {
        n: provider(n, manifest["providers"][n], rows, planned, manifest["objective"])
        for n in names
    }
    real = round(ends[-1]["real"] - starts[0]["real"], 3) if ends else None
    whole = bool(ends) and ends[-1]["status"] == "completed"
    labs = [p.get("laboratory") for p in manifest["providers"].values()]
    day = (
        manifest["mode"] == "day"
        and True not in labs
        and {k: manifest[k] for k in DAY} == DAY
        and whole
        and not starts[0]["virtual"]
        and real >= 86400
        and all(p["slots"]["pending"] == 0 for p in result.values())
    )
    down = {}
    for r in rows:
        if r["event"] == "outcome" and r["cause"] in ("network_unreachable", "probe_timeout"):
            down.setdefault(r["index"], set()).add(r["provider"])
    events = Counter(r["event"] for r in rows)
    return {
        "version": 1,
        "trial": manifest["trial"],
        "mode": manifest["mode"],
        "status": ends[-1]["status"] if ends else "running" if starts else "not_started",
        "duration": {
            "simulated": manifest["mode"] == "rehearsal" or bool(starts and starts[0]["virtual"]),
            # Declared by the channel. None when a probe does not say.
            "laboratory": True if True in labs else None if None in labs else False,
            "representedSeconds": planned * period,
            "realSeconds": real,
            "countsAs24h": day,
        },
        "observer": {
            "restarts": events["observer_restarted"],
            "suspendedSeconds": round(
                sum(r["seconds"] for r in rows if r["event"] == "observer_suspended"), 3),
            "clockSteps": events["clock_step"],
            # Losses seen by every provider at once may be on this side.
            "commonNetworkLossSlots": sum(len(x) == len(names) for x in down.values())
            if len(names) > 1 else None,
        },
        "objective": manifest["objective"],
        "providers": result,
        "journalSha256": hashlib.sha256(raw[: raw.rfind(b"\n") + 1]).hexdigest(),
    }  # fmt: skip


def conclusion(result, manifest, closings):
    """Three separate questions: a real day, a known cost and a proven end. None stands for another."""
    d, providers, missing = result["duration"], {}, []
    if not d["countsAs24h"]:
        missing.append("not_a_real_day")
    for name in ("anthropic", "openai"):
        p, c = result["providers"].get(name), closings.get(name)
        if p is None or c is None:
            missing.append(f"{name}:" + ("not_measured" if p is None else "closing_missing"))
            continue
        total, limit = c["total"], manifest["providers"][name]["budget"]
        cents = total["costCents"]
        over = total["turns"] > limit["maxTurns"] or total["knownCostCents"] > limit["maxCostCents"]
        worked = p["slots"]["worked"]
        providers[name] = {
            "slots": p["slots"],
            "availability": p["availability"],
            "longestRun": p["coverage"]["longestRun"],
            "objective": {k: v for k, v in p["objective"].items() if k not in ("budget", "overall")},
            "cost": {**total, "budget": "missed" if over else "unknown" if cents is None else "met",
                     "centsPerWorkedHour": None if cents is None or not worked
                     else round(cents * 3600 / (worked * manifest["period"]), 3)},
            "closing": c["launches"],
            "closed": c["closed"],
        }  # fmt: skip
        if c["laboratory"] and d["countsAs24h"]:
            missing.append(f"{name}:laboratory")
        missing += [f"{name}:{r['name']}-g{r['generation']}:{m}" for r in c["launches"] for m in r["missing"]]
        if not c["launches"]:
            missing.append(f"{name}:no_launches")
    return {
        "version": 1,
        "trial": result["trial"],
        "complete": not missing,  # the evidence is whole. Whether the objective was met is in each provider.
        "missing": missing,
        "duration": d,
        "observer": result["observer"],
        "providers": providers,
        "journalSha256": result["journalSha256"],
    }


def baseline(raw):
    """RC30 measured a pair of managers on one Linux Box. It says nothing about a provider."""
    doc = json.loads(raw)
    samples = [r for r in doc["records"] if r["event"] in ("sample", "missed")]
    if [r["index"] for r in samples] != list(range(len(samples))):
        raise JournalError("baseline indexes")
    good = sum(r.get("available") is True for r in samples)
    lost = sum(r["event"] == "missed" for r in samples)
    return {
        "scope": "manager_process_on_one_host",
        "comparableWithProviders": False,
        "slots": {"planned": len(samples), "available": good,
                  "unavailable": len(samples) - good - lost, "unobserved": lost},
        "proven": ratio(good, len(samples)),
        "realSeconds": round(doc["done"]["time"] - doc["started"]["time"], 3),
        "cuts": sum(r["event"] == "cut" for r in doc["records"]),
        "recoverySeconds": [r["seconds"] for r in doc["records"] if r["event"] == "recovered"],
        "sha256": hashlib.sha256(raw).hexdigest(),
    }  # fmt: skip

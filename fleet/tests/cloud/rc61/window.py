"""Plan the RC61 one-hour observation. No provider, network or scheduler calls."""
import argparse
import json
import os
import re
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts/availability"))
import availability as av  # noqa: E402
import guest  # noqa: E402


def request_id(provider):
    return "rc61-window-" + provider


def plan(folder, provider, write=False):
    folder = Path(folder).absolute()
    av.need(folder.resolve() == folder and not any((p / ".git").exists() for p in (folder, *folder.parents)),
            "unsafe_folder")
    op = av.relay_operator.Operator(folder)
    c = op.c
    av.need(c["provider"] == provider and not c["laboratory"], "wrong_channel")
    av.need(c["turnsPerLaunch"] == c["maxTurns"] == 1, "single_turn_required")
    av.need(len(c["relays"]) == 2, "two_relays_required")
    if any(origin.endswith(".ts.net") for origin in c["relays"]):
        av.need("resolver" in c, "public_resolver_required")
    result = {"provider": provider, "mode": "window", "slots": 60, "maxTurns": 1, "maxCostCents": 0,
              "canSend": False, "started": False}
    if not os.path.lexists(op.launches):
        av.need(not write, "no_launch")
        return dict(result, state="no_launch")
    av.need(op.launches.is_dir() and not op.launches.is_symlink(), "invalid_launches")
    paths = list(op.launches.iterdir())
    if not paths:
        av.need(not write, "no_launch")
        return dict(result, state="no_launch")
    av.need(len(paths) == 1 and paths[0].is_dir() and not paths[0].is_symlink(), "inspect_launches")
    launch = av.private(paths[0])
    identity = launch / "identity.json"
    if not identity.exists():
        av.need(not write, "reconcile_only")
        return dict(result, state="reconcile_only")
    item = av.identity(identity)
    expected, _ = op.launch(item["name"], str(item["generation"]))
    av.need(expected == launch, "identity_mismatch")
    _, record = av.private_json(launch / "launch.json", "launch_missing")
    av.need(isinstance(record, dict) and all(record.get(k) == item[k] for k in ("name", "generation")),
            "identity_mismatch")
    av.need(isinstance(record.get("proof"), str) and av.relay_operator.HEX.fullmatch(record["proof"]),
            "invalid_launch")
    if provider == "openai":
        expected_id = guest.external(provider, guest.derive(record["proof"], "ticket"))
        av.need(item["externalId"] == expected_id, "identity_mismatch")
    else:
        av.need(re.fullmatch("ant-[a-f0-9]{32}", item["externalId"]), "identity_mismatch")
    # Local enrolment may happen long after the guest's own clock started.
    now = time.time()
    av.need(av.number(record.get("at"), 1, now) and av.number(record.get("hours"), 0, av.relay_operator.LIFE / 3600), "invalid_launch")
    av.need(item["expiresAt"] is not None
            and min(item["expiresAt"], record["at"] + 3600 * record["hours"]) > now + 3600, "window_too_short")
    # An identity only shows that one side registered. The start is proven by the last `startup` reading.
    age = av.startup_age(launch, item)
    if age is None:
        av.need(not write, "startup_unproven")
        return dict(result, state="startup_unproven")
    if not write:
        return dict(result, state="enrolled")
    probe = av.HERE / "relay_probe.py"
    spec = {"account": "lab-" + provider, "workers": 1, "timeout": 30, "identities": [str(identity)],
            "probe": {"path": str(probe), "sha256": av.observer.sha(probe),
                      "args": [str(folder), av.observer.sha(folder / "channel.json")]},
            "budget": {"maxTurns": 1, "maxCostCents": 0}}
    config = {"version": 1, "mode": "window", "slots": 60, "requestId": request_id(provider),
              "objective": {"availability": 1, "maxRecoverySeconds": 600, "maxUnobservedSlots": 0},
              "providers": {provider: spec}}
    out = folder / "window.json"
    # The VM may be gone by now. A window that already exists only has to be the same one.
    av.need(age <= av.FRESH or os.path.lexists(out), "startup_stale")
    try:
        av.write_new(out, config)
    except FileExistsError:
        _, existing = av.private_json(out, "config_not_private")
        av.need(existing == config, "existing_window_differs")
    loaded, _, _ = av.load(out)
    return dict(result, state="preflight_required", trial=av.trial_of(loaded))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", choices=("anthropic", "openai"))
    parser.add_argument("folder")
    parser.add_argument("--write", action="store_true", help="create window.json after enrolment")
    args = parser.parse_args()
    try:
        print(json.dumps(plan(args.folder, args.provider, args.write)))
    except (av.Refused, av.relay_operator.Refused) as exc:
        print(json.dumps({"blocked": str(exc), "canSend": False}))
        sys.exit(3)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"blocked": "invalid_local_state", "canSend": False}))
        sys.exit(3)

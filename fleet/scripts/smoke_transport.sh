#!/bin/sh
# Offline smoke test for `fleet transport`: real processes, local spool queues,
# a test-only fault wrapper. No network, secrets or existing state.
#   scripts/smoke_transport.sh            builds cmd/fleet into a temp folder
#   FLEET_BIN=/abs/fleet scripts/smoke_transport.sh
set -eu
umask 077
unset CPA_POOL_KEY || true
repo=$(cd "$(dirname "$0")/.." && pwd -P)
tmp=$(mktemp -d)
tmp=$(cd "$tmp" && pwd -P)
trap 'rm -rf "$tmp"' EXIT
fleet=${FLEET_BIN:-}
if [ -z "$fleet" ]; then
	(cd "$repo" && go build -o "$tmp/fleet" ./cmd/fleet)
	fleet=$tmp/fleet
fi
home=$tmp/home ctl=$tmp/ctl primary=$tmp/primary reserve=$tmp/reserve effects=$tmp/effects
mkdir -m 700 "$home" "$ctl" "$primary" "$reserve" "$effects"
export FLEET_TRANSPORT_HOME="$home"

# Test-only wrapper: makes a queue unreachable or drops its reply. It is never
# part of the operational path and Fleet cannot ask for it.
cat >"$tmp/wrap.sh" <<'EOF'
#!/bin/sh
ctl=$1 role=$2
shift 2
in=$(cat)
mode=$(cat "$ctl/$role.fault" 2>/dev/null || true)
case "$mode:$in" in
down:*) exit 1 ;;
lose-after:*'"action":"submit"'*) printf '%s\n' "$in" | "$@" >/dev/null; exit 1 ;;
esac
printf '%s\n' "$in" | "$@"
EOF
chmod 700 "$tmp/wrap.sh"

python3 -I - "$home" "$tmp" "$fleet" <<'EOF'
import json, sys, datetime as d
home, tmp, fleet = sys.argv[1:]
now = d.datetime.now(d.timezone.utc).replace(microsecond=0)
iso = lambda t: t.isoformat().replace("+00:00", "Z")
def grant(i, req, start=-60, end=1800):
    return {"id": i, "requestId": req, "destination": {"name": "ryzen", "generation": 2},
            "issuedAt": iso(now + d.timedelta(seconds=start)), "expiresAt": iso(now + d.timedelta(seconds=end))}
ident = ["--name", "ryzen", "--generation", "2"]
spool = lambda role, *extra: {"argv": [f"{tmp}/wrap.sh", f"{tmp}/ctl", role, fleet, "transport", "spool",
    "--queue", f"{tmp}/{role}", *extra, "--role", role, *ident], "timeoutSeconds": 10}
for name, doc in {
    "policy.json": {"version": 1, "grants": [grant("g-1", "req-1"), grant("g-2", "req-2"),
                                             grant("g-old", "req-old", -7200, -5400)]},
    "endpoints.json": {"version": 1, "destinations": [{"name": "ryzen", "generation": 2,
        "primary": spool("primary", "--mirror", f"{tmp}/reserve"), "reserve": spool("reserve")}]},
}.items():
    with open(f"{home}/{name}", "x") as f:
        json.dump(doc, f)
EOF

step() { printf '\n== %s\n' "$*"; }
expect() { # expect CODE REASON -- fleet args
	want=$1 reason=$2
	shift 3
	set +e
	out=$("$fleet" transport "$@" --json </dev/stdin)
	code=$?
	set -e
	printf '%s\n' "$out" | head -c 400
	echo
	[ "$code" = "$want" ] || { echo "FAIL: exit $code, wanted $want" >&2; exit 1; }
	printf '%s' "$out" | grep -q "\"code\":\"$reason\"" || { echo "FAIL: wanted reason $reason" >&2; exit 1; }
}
worker() { # worker ROLE: take, write one effect per operation, finish
	role=$1
	set -- --queue "$tmp/$role" --role "$role" --name ryzen --generation 2
	[ "$role" = primary ] && set -- "$@" --mirror "$reserve"
	req='{"version":1,"action":"%s","role":"'$role'","destination":{"name":"ryzen","generation":2}%s}'
	took=$(printf "$req" take '' | "$fleet" transport spool "$@")
	op=$(printf '%s' "$took" | sed -n 's/.*"operation":"\([a-f0-9]\{32\}\)".*/\1/p')
	[ -n "$op" ] || { echo "FAIL: no work on $role" >&2; exit 1; }
	(set -C; : >"$effects/$op") || { echo "FAIL: second effect for $op" >&2; exit 1; }
	printf "$req" finish ',"operation":"'$op'","result":"done"' | "$fleet" transport spool "$@" >/dev/null
	echo "worker on $role: one effect for $op"
}
payload='{"task":"write-marker"}'

step "refusal: expired grant, no claim, no queue call"
printf '%s' "$payload" | expect 3 grant_expired -- send --to ryzen --generation 2 --grant g-old --request-id req-old
[ ! -e "$primary/.lock" ] && [ -z "$(ls "$home/ops" 2>/dev/null)" ]

step "send once, repeat is refused, destination performs one effect"
printf '%s' "$payload" | expect 0 submitted -- send --to ryzen --generation 2 --grant g-1 --request-id req-1
printf '%s' "$payload" | expect 0 already_claimed -- send --to ryzen --generation 2 --grant g-1 --request-id req-1
worker primary
expect 0 done -- status --request-id req-1 --refresh </dev/null

step "reply lost after the queue accepted; primary then lost"
echo lose-after >"$ctl/primary.fault"
printf '%s' "$payload" | expect 5 submit_unconfirmed -- send --to ryzen --generation 2 --grant g-2 --request-id req-2
printf '%s' "$payload" | expect 5 already_claimed -- send --to ryzen --generation 2 --grant g-2 --request-id req-2
echo down >"$ctl/primary.fault"
expect 0 recovered -- recover --request-id req-2 </dev/null
worker reserve
expect 0 done -- status --request-id req-2 --refresh </dev/null

step "revocation after completion is recorded, not replayed"
expect 0 finished_before_revoke -- revoke --request-id req-2 </dev/null

n=$(ls "$effects" | wc -l | tr -d ' ')
[ "$n" = 2 ] || { echo "FAIL: $n effects" >&2; exit 1; }
echo
echo "PASS: two requests, two effects, no resend, recovery through the reserve"

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"fleet/executor"
	"fleet/internal/fleet"
)

func waitHome(t *testing.T, mode string) string {
	t.Helper()
	h := poolHome(t, `{"pools":{"boxes":{"strategy":"round-robin","members":["other"]},"cloud":{"strategy":"capacity","members":[]}},"runFrom":{"other":["station"]}}`)
	script := `#!/bin/sh
set -eu
while [ "$1" != "--" ]; do shift; done
[ "$2" = other.invalid ] && [ "$#" = 3 ] || exit 2
read -r request || :
case "$3" in
'"$HOME/.local/bin/fleet" pool-exec')
    printf '%s\n' "$request" >>"$HOME/calls"
    exit 255 ;;
'"$HOME/.local/bin/fleet" worker')
    blockers='[]'
    host=other.invalid
    case "$MODE" in
    timeout) printf 'p' >>"$HOME/probes"; exec /bin/sleep 20 ;;
    stale) printf '{}' >"$POOL_PATH" ;;
    inventory) printf '{}' >"$INVENTORY_PATH" ;;
    mismatch) host=wrong ;;
    missing) printf 'p' >>"$HOME/probes"; exit 255 ;;
    retry) if [ ! -s "$HOME/probes" ]; then blockers='["slots"]'; fi ;;
    reconnect) if [ ! -s "$HOME/probes" ]; then printf 'p' >>"$HOME/probes"; exit 255; fi ;;
    denied) blockers='["heavy_missing"]' ;;
    esac
    printf 'p' >>"$HOME/probes"
    printf '{"machine":"other","host":"%s","environment":"test-other","environment_matches":true,"cores":4,"load":0,"ram_gib":8,"available_gib":6,"disk_free_gib":10,"heavy_jobs":0,"blockers":%s}\n' "$host" "$blockers" ;;
*) exit 2 ;;
esac`
	if err := os.WriteFile(filepath.Join(h, "ssh"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", h)
	t.Setenv("MODE", mode)
	t.Setenv("POOL_PATH", filepath.Join(filepath.Dir(fleet.NativePath(h)), "machine-pools.json"))
	t.Setenv("INVENTORY_PATH", fleet.NativePath(h))
	return h
}

func TestWaitReadyNoRedispatch(t *testing.T) {
	for _, tc := range []struct{ selector, name, mode string }{
		{"--pool", "boxes", "retry"}, {"--machine", "other", "retry"}, {"--machine", "other", "reconnect"},
	} {
		t.Run(tc.name+"-"+tc.mode, func(t *testing.T) {
			h := waitHome(t, tc.mode)
			var out, stderr bytes.Buffer
			code := run([]string{"run", tc.selector, tc.name, "--home", "--wait-ready", "8", "--", "/bin/echo", "--wait-ready", "two words"}, &out, &stderr)
			probes, err := os.ReadFile(filepath.Join(h, "probes"))
			if code != 255 || err != nil || string(probes) != "pp" || out.Len() != 0 ||
				strings.Count(stderr.String(), "à espera") != 1 || !strings.Contains(stderr.String(), "incerto") {
				t.Fatal(code, err, string(probes), out.String(), stderr.String())
			}
			b, err := os.ReadFile(filepath.Join(h, "calls"))
			var req executor.PoolRequest
			if err != nil || bytes.Count(b, []byte("\n")) != 1 || json.Unmarshal(b, &req) != nil ||
				req.Target != "other" || req.Pool != "boxes" || strings.Join(req.Args, "/") != "/bin/echo/--wait-ready/two words" {
				t.Fatal(err, string(b))
			}
		})
	}
}

func TestWaitReadyClosedBeforeDispatch(t *testing.T) {
	for _, tc := range []struct{ mode, reason, probes string }{
		{"stale", "Configuração", "p"}, {"inventory", "Inventário", "p"}, {"mismatch", "identity_mismatch", "p"},
		{"denied", "heavy_missing", "p"}, {"missing", "unconfirmed", "pp"}, {"timeout", "Terminou", "p"},
	} {
		t.Run(tc.mode, func(t *testing.T) {
			h := waitHome(t, tc.mode)
			var out, stderr bytes.Buffer
			wait := "20"
			if tc.mode == "timeout" {
				wait = "1"
			}
			before := time.Now()
			code := run([]string{"run", "--machine", "other", "--wait-ready", wait, "--home", "--", "/bin/true"}, &out, &stderr)
			probes, err := os.ReadFile(filepath.Join(h, "probes"))
			if code != 3 || out.Len() != 0 || !strings.Contains(stderr.String(), tc.reason) ||
				err != nil || string(probes) != tc.probes || time.Since(before) > 8*time.Second {
				t.Fatal(code, err, string(probes), stderr.String())
			}
			if _, err := os.Stat(filepath.Join(h, "calls")); !os.IsNotExist(err) {
				t.Fatal("sent despite failure", err)
			}
		})
	}
}

func TestWaitReadyDryAndInvalidOptions(t *testing.T) {
	h := waitHome(t, "retry")
	for _, flags := range [][]string{
		{"--pool", "cloud", "--wait-ready", "1"}, {"--machine", "other", "--wait-ready"},
		{"--machine", "other", "--wait-ready", "1", "--wait-ready", "1"}, {"--on", "other", "--wait-ready", "1"},
		{"--pool", "boxes", "--wait-ready", "0"}, {"--pool", "boxes", "--wait-ready", "86401"},
		{"--machine", "other", "--wait-ready", "-1"}, {"--machine", "other", "--wait-ready", "1.5"},
	} {
		var out, stderr bytes.Buffer
		if code := run(append(append([]string{"run"}, flags...), "--home", "--", "/bin/true"), &out, &stderr); code != 2 {
			t.Fatal(flags, code, out.String(), stderr.String())
		}
	}
	var out, stderr bytes.Buffer
	args := []string{"run", "--pool", "boxes", "--wait-ready", "86400", "--dry-run", "--home", "--", "/bin/true"}
	code := run(args, &out, &stderr)
	probes, err := os.ReadFile(filepath.Join(h, "probes"))
	var plan fleet.PoolReport
	if err != nil || string(probes) != "p" || code != 0 || json.Unmarshal(out.Bytes(), &plan) != nil || plan.Target != "" || len(plan.Members) != 1 || stderr.Len() != 0 {
		t.Fatal(err, string(probes), code, out.String(), stderr.String())
	}
	for _, path := range []string{filepath.Join(h, "calls"), filepath.Join(filepath.Dir(fleet.NativePath(h)), "rotation-boxes")} {
		if _, err := os.Stat(path); !os.IsNotExist(err) {
			t.Fatal(path, err)
		}
	}
}

func TestWaitReadyInterrupted(t *testing.T) {
	h := waitHome(t, "timeout")
	inv, err := fleet.ActiveInventory(h)
	if inv == nil || err != nil {
		t.Fatal(err)
	}
	c, err := fleet.LoadMachinePools(h, *inv)
	if err != nil {
		t.Fatal(err)
	}
	s := fleet.Snapshot{Inventory: *inv, Observations: map[string]fleet.Observation{}}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	var stderr bytes.Buffer
	if _, code := chooseForRun(ctx, h, s, c, "boxes", "", "", runRequirements{}, &stderr); code != 3 || !strings.Contains(stderr.String(), "interrompida") {
		t.Fatal(code, stderr.String())
	}
	if _, err := os.Stat(filepath.Join(h, "probes")); !os.IsNotExist(err) {
		t.Fatal(err)
	}
}

func TestWaitReadyOnlyTransientBlockers(t *testing.T) {
	unconfirmed := map[string]bool{}
	for _, tc := range []struct {
		allowed  bool
		blockers []string
		retry    bool
	}{
		{true, []string{"RAM", "carga", "disco", "slots"}, true}, {false, []string{"slots"}, false},
		{true, []string{"unconfirmed"}, true}, {true, []string{"unconfirmed"}, false},
		{true, []string{"slots", "remote_run_disabled"}, false}, {true, []string{"stale_observation"}, false},
		{true, []string{"other"}, false}, {true, nil, false},
	} {
		if retryCapacity(fleet.PoolMember{CanRun: tc.allowed, Blockers: tc.blockers, Name: "test"}, unconfirmed) != tc.retry {
			t.Fatal(tc)
		}
	}
}

package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"testing"

	"fleet/internal/control"
)

func TestReuseOnlyTurnRefusalCLI(t *testing.T) {
	home := poolHome(t, `{"pools":{"cloud":{"members":[],"strategy":"capacity"}}}`)
	dir := filepath.Join(home, ".config/fleet")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	policy := control.Policy{Version: 1, CloudPool: &control.CloudPool{
		Profile: "pilot", Targets: []string{"existing"}, Commands: [][]string{{"git-roundtrip-v1"}},
	}}
	setDriver := func(path string) {
		t.Helper()
		exe, err := filepath.Abs(filepath.Join("../../adapters", path))
		if err != nil {
			t.Fatal(err)
		}
		digest, err := control.AdapterDigest(exe)
		if err != nil {
			t.Fatal(err)
		}
		policy.Workloads.Compute = control.Driver{Mode: "automatic", Limit: 1, Path: exe, SHA: digest}
		body, err := json.Marshal(policy)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, "policy.json"), body, 0600); err != nil {
			t.Fatal(err)
		}
	}
	check := func(code int, flags ...string) result {
		t.Helper()
		args := []string{"run", "--pool", "cloud", "--request-id", "retry", "--reuse-only", "--json"}
		args = append(append(args, flags...), "--", "git-roundtrip-v1")
		var out, stderr bytes.Buffer
		var r result
		if got := run(args, &out, &stderr); got != code || stderr.Len() != 0 || json.Unmarshal(out.Bytes(), &r) != nil {
			t.Fatal(got, out.String(), stderr.String())
		}
		return r
	}
	setDriver("anthropic/fleet-anthropic-cli")
	preview := check(0, "--dry-run")
	refusal := check(3)
	if preview.Status != "planned" || refusal.Status != "blocked" || !reflect.DeepEqual(preview.Data, refusal.Data) ||
		len(refusal.Reasons) != 1 || refusal.Reasons[0].Code != "provider_turn_unconfirmed" {
		t.Fatal(preview, refusal)
	}
	setDriver("compute/fleet-compute")
	if r := check(3); len(r.Reasons) != 1 || r.Reasons[0].Code != "busy" || r.Data != nil {
		t.Fatal(r)
	}
	if _, err := os.Stat(filepath.Join(home, ".local/state/fleet/live/fleet.sqlite")); !os.IsNotExist(err) {
		t.Fatal("refusal created state", err)
	}
}

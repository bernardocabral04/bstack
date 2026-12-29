package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"fleet/internal/fleet"
)

func standaloneHome(t *testing.T) (string, string) {
	t.Helper()
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	for _, key := range []string{"FLEET_EXECUTOR", "FLEET_REMOTE_WORKER", "FLEET_INVENTORY", "FLEET_EXECUTOR_INVENTORY", "AGENT_HOME_FLEET_BRIDGE"} {
		t.Setenv(key, "")
	}
	host, err := os.Hostname()
	if err != nil {
		t.Fatal(err)
	}
	host = strings.ToLower(strings.Split(host, ".")[0])
	data, err := json.Marshal(map[string]any{
		"machines": map[string]fleet.Machine{
			"station": {Host: host, Environment: "test-local", SSH: "local.invalid", Limits: fleet.Limits{Load: 1000, Jobs: 1}},
			"other":   {Host: "other.invalid", Environment: "test-other", SSH: "other.invalid", Limits: fleet.Limits{Load: 1000, Jobs: 1}},
		}, "roles": map[string]string{"desktop": "station"},
	})
	if err != nil {
		t.Fatal(err)
	}
	if err = os.MkdirAll(filepath.Join(home, ".t3/userdata"), 0700); err != nil {
		t.Fatal(err)
	}
	p := filepath.Join(home, "inventory.json")
	if err = os.WriteFile(p, data, 0600); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(home, ".t3/userdata/environment-id"), []byte("test-local\n"), 0600); err != nil {
		t.Fatal(err)
	}
	return home, p
}

func TestStandaloneLifecycle(t *testing.T) {
	home, path := standaloneHome(t)
	command(t, 0, "inventory", "init", path, "--dry-run")
	if _, err := os.Lstat(filepath.Join(home, ".local")); !os.IsNotExist(err) {
		t.Fatal("dry run wrote state")
	}
	command(t, 0, "inventory", "init", path)
	command(t, 0, "inventory", "verify")
	command(t, 0, "inventory", "activate")
	if err := os.WriteFile(filepath.Join(home, ".agents"), []byte("not an Agent Home"), 0600); err != nil {
		t.Fatal(err)
	}
	if r := command(t, 0, "inventory", "init", path); r.Data.(map[string]any)["action"] != "unchanged" {
		t.Fatal(r)
	}
	if r := command(t, 0, "inventory", "status"); r.Data.(map[string]any)["kind"] != "fleet" {
		t.Fatal(r)
	}
	if r := command(t, 0, "list"); r.Source != fleet.SourceNative || r.Data.(map[string]any)["local"] != "station" {
		t.Fatal(r)
	}
	command(t, 0, "inspect", "station")
	if r := command(t, 0, "route", "desktop"); r.Data.(map[string]any)["target"] != "station" {
		t.Fatal(r)
	}
	if r := command(t, 0, "route", "scheduled"); r.Status != "wait" || r.Reasons[0].Code != "missing_role" {
		t.Fatal(r)
	}
	var out, stderr bytes.Buffer
	if code := run([]string{"run", "--", "/bin/echo", "independent"}, &out, &stderr); code != 0 || out.String() != "independent\n" {
		t.Fatal(code, stderr.String(), out.String())
	}
	if _, err := os.Stat(filepath.Join(home, ".local/state/fleet/executor/slot-0")); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(home, ".local/state/agent-home")); !os.IsNotExist(err) {
		t.Fatal("wrote legacy state")
	}
	if code := run([]string{"gc", "local"}, &out, &stderr); code != 0 {
		t.Fatal(code, stderr.String())
	}
	if err := os.WriteFile(filepath.Join(home, ".t3/userdata/environment-id"), []byte("different"), 0600); err != nil {
		t.Fatal(err)
	}
	command(t, 4, "inspect", "station")
	if code := run([]string{"run", "--", "/usr/bin/true"}, &out, &stderr); code == 0 {
		t.Fatal("accepted a different environment")
	}
}

func TestStandaloneSSHWorker(t *testing.T) {
	home, path := standaloneHome(t)
	command(t, 0, "inventory", "init", path)
	command(t, 0, "inventory", "activate")
	ssh := `#!/bin/sh
set -eu
while [ "$1" != "--" ]; do shift; done
[ "$2" = other.invalid ] && [ "$3" = '"$HOME/.local/bin/fleet" worker' ] || exit 2
read -r request || :
case "$request" in *'"environment":"test-other"'*) ;; *) exit 3;; esac
echo '{"machine":"other","host":"other.invalid","environment":"test-other","environment_matches":true,"cores":4,"load":0,"ram_gib":8,"available_gib":6,"disk_free_gib":10,"heavy_jobs":0,"blockers":[]}'
`
	if err := os.WriteFile(filepath.Join(home, "ssh"), []byte(ssh), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", home)
	command(t, 0, "inspect", "other")
	if err := os.WriteFile(filepath.Join(home, "ssh"), []byte(strings.Replace(ssh, `"environment":"test-other","environment_matches"`, `"environment":"wrong","environment_matches"`, 1)), 0700); err != nil {
		t.Fatal(err)
	}
	if r := command(t, 3, "inspect", "other"); r.Reasons[0].Code != "identity_mismatch" {
		t.Fatal(r)
	}
}

func TestStandaloneRejectsBadDefinition(t *testing.T) {
	home, path := standaloneHome(t)
	data, _ := os.ReadFile(path)
	for _, raw := range []string{
		strings.Replace(string(data), `"reserve_gib":0`, `"reserve_gb":0`, 1),
		strings.Replace(string(data), `"jobs":1`, `"jobs":0`, 1),
		string(data) + "{}", strings.Replace(string(data), `"desktop":"station"`, `"desktop":"unknown"`, 1), strings.Replace(string(data), `"desktop":"station"`, `"desktop":"station","desktop":"other"`, 1)} {
		if err := os.WriteFile(path, []byte(raw), 0600); err != nil {
			t.Fatal(err)
		}
		command(t, 4, "inventory", "init", path)
	}
	if err := os.WriteFile(path, data, 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, 0644); err != nil {
		t.Fatal(err)
	}
	command(t, 4, "inventory", "init", path)
	if err := os.Chmod(path, 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(path, filepath.Join(home, "link")); err != nil {
		t.Fatal(err)
	}
	command(t, 4, "inventory", "init", filepath.Join(home, "link"))
}

func TestStandaloneActivationAndRollback(t *testing.T) {
	home, path := standaloneHome(t)
	command(t, 0, "inventory", "init", path)
	command(t, 0, "inventory", "activate")
	old, err := os.ReadFile(fleet.NativePath(home))
	if err != nil {
		t.Fatal(err)
	}
	var out, stderr bytes.Buffer
	if code := run([]string{"inventory", "export"}, &out, &stderr); code != 0 {
		t.Fatal(code, stderr.String())
	}
	if err = os.WriteFile(path, out.Bytes(), 0600); err != nil {
		t.Fatal(err)
	}
	if got := command(t, 0, "inventory", "init", path); got.Data.(map[string]any)["action"] != "unchanged" {
		t.Fatal(got)
	}
	if err = os.WriteFile(path, bytes.ReplaceAll(out.Bytes(), []byte("test-other"), []byte("another-id")), 0600); err != nil {
		t.Fatal(err)
	}
	command(t, 3, "inventory", "init", path)
	selected, err := fleet.ActiveInventory(home)
	if err != nil || selected == nil {
		t.Fatal("missing active inventory", err)
	}
	current, err := os.ReadFile(fleet.NativePath(home))
	if err != nil || !bytes.Equal(old, current) {
		t.Fatal("overwrote active inventory")
	}
	if err = os.WriteFile(fleet.NativePath(home), bytes.ReplaceAll(old, []byte("test-other"), []byte("mismatch")), 0600); err != nil {
		t.Fatal(err)
	}
	command(t, 4, "list")
	if code := run([]string{"run", "--", "/usr/bin/true"}, &out, &stderr); code == 0 || code == 127 {
		t.Fatal("invalid active copy executed or switched to legacy", code)
	}
	command(t, 0, "inventory", "rollback")
	if after, err := fleet.ActiveInventory(home); err != nil || after != nil {
		t.Fatal("inventory remained active", err)
	}
	if inv, err := selected.ExecutionInventory(); err != nil || !inv.Standalone || inv.Machines["other"].Environment != "test-other" {
		t.Fatal("lost original admission configuration", err)
	}
	command(t, 0, "inventory", "init", path)
	command(t, 0, "inventory", "activate")
	command(t, 0, "list")
}

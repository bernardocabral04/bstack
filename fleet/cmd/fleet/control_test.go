package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestControlCLI(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	if r := command(t, 0, "create", "auto", "--dry-run"); r.Status != "planned" || r.Data.(map[string]any)["provider"] != "auto" {
		t.Fatal(r)
	}
	if _, err := os.Stat(filepath.Join(home, ".local")); !os.IsNotExist(err) {
		t.Fatal("plan wrote state")
	}
	command(t, 2, "create", "anthropic")
	command(t, 2, "create", "anthropic", "--fault", "auth", "--dry-run")
	command(t, 2, "add", "ssh", "-V", "--name", "x", "--simulate")
	command(t, 2, "create", "openai", "--simulate", "--name", "a", "--name", "b")
	command(t, 2, "create", "anthropic", "--simulate", "--dry-run", "--enqueue")
	command(t, 3, "discover", "local", "--name", "trial")
	command(t, 3, "create", "anthropic", "--request-id", "missing-policy")
	cmd := []string{"create", "auto", "--simulate", "--name", "trial", "--request-id", "r", "--fault", "lost-reply"}
	if r := command(t, 5, cmd...); r.Source != "simulation" || r.Status != "uncertain" {
		t.Fatal(r)
	}
	command(t, 0, "operation", "resume", "r", "--simulate")
	command(t, 0, cmd...)
	command(t, 2, "inspect", "trial", "--managed")
	command(t, 0, "inspect", "trial", "--managed", "--simulate")
	command(t, 2, "destroy", "trial", "--simulate")
	command(t, 0, "destroy", "trial", "--generation", "1", "--simulate")
	command(t, 3, "create", "anthropic", "--simulate", "--name", "new", "--enqueue")
	command(t, 0, "daemon", "start", "--once", "--simulate")
	command(t, 0, "inspect", "new", "--simulate")
}

func TestManagerCommands(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	command(t, 3, "daemon", "watch", "--once")
	dir := filepath.Join(home, ".config", "fleet")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	policy := filepath.Join(dir, "policy.json")
	if err := os.WriteFile(policy, []byte(`{"version":1,"manager":{"id":"test","failoverSeconds":3}}`), 0600); err != nil {
		t.Fatal(err)
	}
	if res := command(t, 3, "create", "anthropic", "--name", "test", "--request-id", "trial"); res.Status != "queued" || res.Next != "operation get trial" {
		t.Fatal(res)
	}
	command(t, 0, "daemon", "start", "--once")
	data := command(t, 0, "daemon", "status").Data.(map[string]any)
	if data["epoch"] != float64(1) || data["active"] != false || data["id"] != "test" || data["role"] != "" || data["writer"] != nil {
		t.Fatal(data)
	}
	if res := command(t, 3, "operation", "get", "trial"); res.Status != "blocked" {
		t.Fatal(res)
	}
	if err := os.Remove(policy); err != nil {
		t.Fatal(err)
	}
	command(t, 3, "daemon", "start", "--once")
	command(t, 3, "status")
}

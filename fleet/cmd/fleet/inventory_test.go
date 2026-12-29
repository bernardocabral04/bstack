package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"fleet/internal/fleet"
	"fleet/internal/legacy"
)

func TestInventoryAndNativeExecutor(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	t.Setenv("FLEET_INVENTORY", "")
	t.Setenv(legacy.ModeEnv, "native")
	t.Setenv(legacy.InventoryEnv, "")
	t.Setenv(legacy.BridgeEnv, "")
	t.Setenv("FLEET_REMOTE_WORKER", "native")
	hostname, err := os.Hostname()
	if err != nil {
		t.Fatal(err)
	}
	host := strings.ToLower(strings.Split(hostname, ".")[0])
	machines, err := json.Marshal(map[string]fleet.Machine{"worker": {Host: host, SSH: "worker.invalid", Environment: "test-env", Limits: fleet.Limits{RAM: 4, Disk: 10, Load: 1, Jobs: 1}}})
	if err != nil {
		t.Fatal(err)
	}
	for name, body := range map[string]string{".agents/fleet/machines.json": string(machines), ".agents/fleet/devices.json": `{"test-device":{"model":"test"}}`, ".agents/config.json": "{}", ".t3/userdata/environment-id": "test-env"} {
		path := filepath.Join(home, name)
		if err = os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			t.Fatal(err)
		}
		if err = os.WriteFile(path, []byte(body), 0600); err != nil {
			t.Fatal(err)
		}
	}
	command(t, 0, "inventory", "import")
	command(t, 0, "inventory", "verify")
	command(t, 0, "inventory", "activate")
	if r := command(t, 0, "list"); r.Source != fleet.SourceNative {
		t.Fatal(r.Source)
	}
	var out, stderr bytes.Buffer
	if code := run([]string{"gc", "local"}, &out, &stderr); code != 0 || strings.TrimSpace(out.String()) != "{}" {
		t.Fatal(code, stderr.String(), out.String())
	}
	command(t, 0, "inventory", "rollback")
	if r := command(t, 0, "list"); r.Source != fleet.SourceAgentHome {
		t.Fatal(r.Source)
	}
}

func TestCheckpointCLI(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	command(t, 0, "create", "auto", "--name", "trial", "--simulate", "--request-id", "demo")
	path := filepath.Join(home, "independent.sqlite")
	command(t, 0, "checkpoint", "save", "--file", path, "--simulate")
	command(t, 0, "checkpoint", "verify", "--file", path, "--simulate")
	other, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", other)
	command(t, 0, "checkpoint", "restore", "--file", path, "--simulate")
	command(t, 4, "status", "--simulate")
	command(t, 0, "checkpoint", "release", "--file", path, "--simulate")
	if v := command(t, 0, "inspect", "trial", "--simulate"); v.Data.(map[string]any)["phase"] != "quarantined" {
		t.Fatal(v)
	}
}

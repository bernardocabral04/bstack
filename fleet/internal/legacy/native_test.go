package legacy

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"fleet/executor"
)

// writeInventory writes a synthetic inventory whose local entry is "alfa".
func writeInventory(t *testing.T) string {
	t.Helper()
	inv := executor.Inventory{Local: "alfa", Machines: map[string]executor.Machine{
		"alfa": {Host: "alfa", SSH: "alfa.invalid", Limits: executor.Limits{Jobs: 1, LoadPerCPU: 1}},
		"beta": {Host: "beta", SSH: "beta.invalid", Limits: executor.Limits{Jobs: 1, LoadPerCPU: 1}},
	}}
	raw, err := json.Marshal(inv)
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(t.TempDir(), "inventory.json")
	if err := os.WriteFile(path, raw, 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestNativeModeNeverStartsAgentHome(t *testing.T) {
	install(t, "echo")
	t.Setenv(ModeEnv, "native")
	t.Setenv(InventoryEnv, writeInventory(t))
	code, out, errOut := run([]string{"gc", "local"}, "")
	if code != 0 || strings.TrimSpace(out) != "{}" || errOut != "" {
		t.Fatalf("code %d, out %q, stderr %q", code, out, errOut)
	}
}

func TestNativeModeKeepsArgumentErrors(t *testing.T) {
	install(t, "echo")
	t.Setenv(ModeEnv, "native")
	t.Setenv(InventoryEnv, writeInventory(t))
	code, out, errOut := run([]string{"gc", "gama"}, "")
	if code != 2 || out != "" || !strings.Contains(errOut, "gama") || strings.Contains(errOut, "agent-home") {
		t.Fatalf("code %d, out %q, stderr %q", code, out, errOut)
	}
}

func TestNativeModeWithoutInventoryFailsClosed(t *testing.T) {
	install(t, "echo")
	t.Setenv(ModeEnv, "native")
	for _, value := range []string{"", "relativo.json", "/nao/existe.json"} {
		t.Setenv(InventoryEnv, value)
		code, out, errOut := run([]string{"run", "--", "true"}, "")
		if code != 1 || out != "" || !strings.Contains(errOut, "fleet:") {
			t.Fatalf("%q: code %d, out %q, stderr %q", value, code, out, errOut)
		}
	}
}

func TestNativeModeRejectsSymlinkedInventory(t *testing.T) {
	install(t, "echo")
	t.Setenv(ModeEnv, "native")
	link := filepath.Join(t.TempDir(), "link.json")
	if err := os.Symlink(writeInventory(t), link); err != nil {
		t.Fatal(err)
	}
	t.Setenv(InventoryEnv, link)
	if code, _, errOut := run([]string{"gc", "local"}, ""); code != 1 || !strings.Contains(errOut, "regular") {
		t.Fatalf("code %d, stderr %q", code, errOut)
	}
}

func TestConfigureTakesPrecedence(t *testing.T) {
	install(t, "echo")
	t.Setenv(ModeEnv, "native")
	t.Setenv(InventoryEnv, "/nao/existe.json")
	called := false
	Configure(func() (executor.Inventory, error) {
		called = true
		f, err := os.Open(writeInventory(t))
		if err != nil {
			return executor.Inventory{}, err
		}
		defer f.Close()
		return executor.DecodeInventory(f)
	})
	t.Cleanup(func() { Configure(nil) })
	if code, out, errOut := run([]string{"gc", "local"}, ""); code != 0 || !called || strings.TrimSpace(out) != "{}" {
		t.Fatalf("code %d, called %v, out %q, stderr %q", code, called, out, errOut)
	}
}

func TestUnknownModeIsRefused(t *testing.T) {
	install(t, "echo")
	t.Setenv(ModeEnv, "nativo")
	code, out, errOut := run([]string{"gc", "local"}, "")
	if code != 2 || out != "" || !strings.Contains(errOut, ModeEnv) {
		t.Fatalf("code %d, out %q, stderr %q", code, out, errOut)
	}
}

func TestExplicitAgentHomeModeForwards(t *testing.T) {
	install(t, "echo")
	t.Setenv(ModeEnv, "agent-home")
	t.Setenv("FLEET_LEGACY_CODE", "0")
	code, out, _ := run([]string{"gc", "local"}, "")
	if code != 0 || !strings.Contains(out, `"fleet"`) {
		t.Fatalf("code %d, out %q", code, out)
	}
}

func TestNativeModeStillRefusesLoop(t *testing.T) {
	install(t, "echo")
	t.Setenv(ModeEnv, "native")
	t.Setenv(BridgeEnv, "1")
	if code, _, errOut := run([]string{"gc", "local"}, ""); code != 1 || !strings.Contains(errOut, BridgeEnv) {
		t.Fatalf("code %d, stderr %q", code, errOut)
	}
}

func TestNativeWorker(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv(InventoryEnv, writeInventory(t))
	var out, stderr strings.Builder
	if code := Worker(strings.NewReader(`{"machine":"alfa","op":"gc","data":{"apply":false}}`), &out, &stderr); code != 0 || strings.TrimSpace(out.String()) != "{}" {
		t.Fatal(code, stderr.String())
	}
	if code := Worker(strings.NewReader(`{"machine":"beta","op":"gc","data":{"apply":false}}`), &out, &stderr); code != 1 {
		t.Fatal(code)
	}
}

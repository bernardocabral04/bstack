package fleet

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const splitDefinition = `{"machines":{"station":{
	"host":"mac-test","environment":"env-mac","ssh":"dedicated","transferSsh":"files.test-1",
	"limits":{"jobs":1,"reserve_gib":1,"free_disk_gib":2,"load_per_cpu":1}
}}}`

func TestTransferSSHInventory(t *testing.T) {
	home := agentHome(t)
	t.Setenv("HOME", home)
	stubInventoryNames(t)
	original := fingerprint(t, home)
	stage := func(home, src string) string {
		t.Helper()
		path := filepath.Join(home, "in.json")
		putFile(t, home, "in.json", src)
		rep, err := initInventory(home, path, false, t0)
		if err != nil {
			t.Fatal(err)
		}
		raw, err := os.ReadFile(path)
		if err != nil || string(raw) != src {
			t.Fatal("source changed", err)
		}
		d, err := readNative(home)
		if err != nil || d == nil || d.Active || d.Source.Digest != rep.Digest {
			t.Fatal("stage", err, rep)
		}
		inv, err := d.check()
		if err != nil {
			t.Fatal(err)
		}
		out, err := inv.ExecutionInventory()
		m := out.Machines["station"]
		if err != nil || !out.Standalone || m.SSH != "dedicated" || m.TransferSSH != "files.test-1" {
			t.Fatal("projection", err, m)
		}
		return rep.Digest
	}
	digest := stage(home, splitDefinition)
	if code, v := runInventoryJSON(t, "activate"); code != 0 {
		t.Fatal(v)
	}
	var out, stderr bytes.Buffer
	if code := InventoryCommand([]string{"export", "--json"}, &out, &stderr); code != 0 {
		t.Fatal(code, stderr.String())
	}
	var report struct{ Data json.RawMessage }
	if err := json.Unmarshal(out.Bytes(), &report); err != nil || stage(agentHome(t), string(report.Data)) != digest {
		t.Fatal("export did not reproduce definition", err)
	}
	if fingerprint(t, home) != original {
		t.Fatal("Agent Home changed")
	}
}

func TestTransferSSHInvalidDefinitions(t *testing.T) {
	home := agentHome(t)
	for _, tc := range []struct{ name, before, after string }{
		{"empty", `"files.test-1"`, `""`},
		{"null", `"files.test-1"`, "null"},
		{"type", `"files.test-1"`, "true"},
		{"case", "transferSsh", "transferSSH"},
		{"escaped case", "transferSsh", `transfer\u0053SH`},
		{"case ssh", `"ssh"`, `"SSH"`},
		{"duplicate ssh", `"ssh":`, `"SSH":"second","ssh":`},
		{"duplicate transfer", `"transferSsh":`, `"transferSsh":"first","transferSsh":`},
		{"same", "files.test-1", "dedicated"},
		{"case only", "files.test-1", "DEDICATED"},
		{"space", "files.test-1", "host command"},
		{"option", "files.test-1", "-i"},
		{"long", "files.test-1", strings.Repeat("a", 254)},
		{"user", "files.test-1", "user@host"},
		{"invalid primary", "dedicated", "host alias"},
		{"no primary", "dedicated", ""},
		{"no environment", "env-mac", ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			putFile(t, home, "in.json", strings.Replace(splitDefinition, tc.before, tc.after, 1))
			if _, err := initInventory(home, filepath.Join(home, "in.json"), false, t0); !errors.Is(err, errInventory) {
				t.Fatal(err)
			}
			if d, err := readNative(home); d != nil || err != nil {
				t.Fatal("invalid definition staged", err)
			}
		})
	}
}

func TestTransferSSHLegacyExtension(t *testing.T) {
	for _, raw := range []string{`"files"`, `{"unknown":true}`} {
		home := agentHome(t)
		path := ".agents/fleet/machines.json"
		b, err := os.ReadFile(filepath.Join(home, path))
		if err != nil {
			t.Fatal(err)
		}
		putFile(t, home, path, strings.Replace(string(b), `"future":`, `"transferSsh":`+raw+`,"future":`, 1))
		before := fingerprint(t, home)
		legacy, err := loadInventory(home, "mac-test", "")
		if err != nil {
			t.Fatal(err)
		}
		mustImport(t, home)
		d, err := readNative(home)
		if err != nil || d == nil || !bytes.Contains(d.Machines["macbook"], []byte(`"transferSsh"`)) {
			t.Fatal("extension not preserved", err)
		}
		imported, err := d.check()
		if err != nil {
			t.Fatal(err)
		}
		for _, inv := range []Inventory{legacy, imported} {
			out, err := inv.ExecutionInventory()
			m := out.Machines["macbook"]
			if err != nil || out.Standalone || m.SSH != "mac-test" || m.TransferSSH != "" {
				t.Fatal(err, m)
			}
		}
		if fingerprint(t, home) != before {
			t.Fatal("legacy inventory changed")
		}
	}
}

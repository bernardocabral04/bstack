package fleet

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

var t0 = time.Date(2026, 12, 21, 12, 0, 0, 0, time.UTC)

// agentHome builds a synthetic Agent Home with an unknown field, a port,
// an exclusion and the T3 environment of the Mac.
func agentHome(t *testing.T) string {
	t.Helper()
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	putFile(t, home, ".agents/fleet/machines.json", `{
  "macbook": {"host": "mac-test", "environment": "env-mac", "system": "macOS", "use": "Local.", "ssh": "mac-test",
    "t3": {"host": "127.0.0.1", "cli": "~/.t3/bin/t3"}, "future": {"kept": [1, 2.50]},
    "limits": {"reserve_gib": 4, "free_disk_gib": 10, "load_per_cpu": 0.75, "jobs": 1}},
  "linux-box-1": {"host": "linux-test", "environment": "env-linux", "system": "Linux", "use": "Pesado <&>.", "ssh": "linux-test",
    "t3": {"host": "100.64.0.2", "port": 3773, "cli": "~/.local/bin/t3"},
    "limits": {"reserve_gib": 4, "free_disk_gib": 10, "load_per_cpu": 0.9, "jobs": 3}}
}`)
	putFile(t, home, ".agents/fleet/devices.json", `{"phone": {"model": "Test phone", "type": "telemóvel", "system": "iOS", "t3Client": true, "test": "Safari"}}`)
	putFile(t, home, ".agents/config.json", `{"active": ["claude"], "machineExclusions": {"linux-box-1": {"plugins": ["caveman"], "harnesses": ["opencode"]}}}`)
	putFile(t, home, ".t3/userdata/environment-id", "env-mac\n")
	return home
}

func putFile(t *testing.T, home, rel, body string) {
	t.Helper()
	path := filepath.Join(home, rel)
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

// fingerprint proves the Agent Home tree is never written.
func fingerprint(t *testing.T, home string) [32]byte {
	t.Helper()
	h := sha256.New()
	filepath.Walk(filepath.Join(home, ".agents"), func(path string, info os.FileInfo, err error) error {
		if err != nil {
			t.Fatal(err)
		}
		h.Write([]byte(path + info.Mode().String()))
		if info.Mode().IsRegular() {
			b, _ := os.ReadFile(path)
			h.Write(b)
		}
		return nil
	})
	var out [32]byte
	copy(out[:], h.Sum(nil))
	return out
}

func mustImport(t *testing.T, home string) importReport {
	t.Helper()
	rep, err := importInventory(home, false, t0)
	if err != nil {
		t.Fatal(err)
	}
	return rep
}

func stubInventoryNames(t *testing.T) {
	t.Helper()
	old := inventoryNames
	inventoryNames = func() (string, string, error) { return "mac-test", "", nil }
	t.Cleanup(func() { inventoryNames = old })
}

func TestNativeDefaultKeepsLegacy(t *testing.T) {
	home := agentHome(t)
	want, err := loadInventory(home, "mac-test", "")
	if err != nil || want.Local != "macbook" {
		t.Fatal(err, want.Local)
	}
	got, err := loadAuto(home, "mac-test", "")
	if err != nil || !reflect.DeepEqual(got, want) {
		t.Fatal("default reader changed", err)
	}
	mustImport(t, home)
	putFile(t, home, ".agents/fleet/devices.json", `{}`)
	got, err = loadAuto(home, "mac-test", "")
	if err != nil || len(got.Devices) != 0 {
		t.Fatal("an inactive copy must not be read", err)
	}
}

func TestImportDryRunWritesNothing(t *testing.T) {
	home := agentHome(t)
	rep, err := importInventory(home, true, t0)
	if err != nil || rep.Action != "create" || rep.Counts != (Counts{2, 1, 1, 2}) || !rep.DryRun {
		t.Fatal(err, rep)
	}
	if _, err := os.Lstat(filepath.Join(home, ".local")); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("dry run created state")
	}
	mustImport(t, home)
	if rep, err = importInventory(home, true, t0); err != nil || rep.Action != "unchanged" {
		t.Fatal(err, rep)
	}
}

func TestImportExportIsLossless(t *testing.T) {
	home := agentHome(t)
	t.Setenv("HOME", home)
	before := fingerprint(t, home)
	mustImport(t, home)
	info, err := os.Stat(NativePath(home))
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatal("native file not private", err)
	}
	if info, err = os.Stat(filepath.Dir(NativePath(home))); err != nil || info.Mode().Perm() != 0o700 {
		t.Fatal("native directory not private", err)
	}
	d, err := readNative(home)
	if err != nil || d.Active || !reflect.DeepEqual(d.Roles, map[string]string{"heavy": "linux-box-1", "desktop": "macbook"}) {
		t.Fatal(err, d)
	}
	to := filepath.Join(home, "export")
	if code := InventoryCommand([]string{"export", "--to", to, "--json"}, &bytes.Buffer{}, &bytes.Buffer{}); code != 0 {
		t.Fatal(code)
	}
	legacy, _, err := readLegacy(home)
	if err != nil {
		t.Fatal(err)
	}
	for file, want := range map[string]map[string]json.RawMessage{"machines.json": legacy.Machines, "devices.json": legacy.Devices, "machine-exclusions.json": legacy.Exclusions} {
		b, err := os.ReadFile(filepath.Join(to, file))
		if err != nil {
			t.Fatal(err)
		}
		got, err := canonObjects(b)
		if err != nil || !reflect.DeepEqual(got, want) {
			t.Fatalf("%s lost data", file)
		}
	}
	b, _ := os.ReadFile(filepath.Join(to, "machines.json"))
	if !strings.Contains(string(b), `"kept": [`) || !strings.Contains(string(b), "2.50") || !strings.Contains(string(b), "<&>") || !strings.Contains(string(b), "3773") {
		t.Fatalf("unknown field, number or text changed:\n%s", b)
	}
	if fingerprint(t, home) != before {
		t.Fatal("Agent Home was written")
	}
}

func TestActivateReadsNativeAndDetectsSecondWriter(t *testing.T) {
	home := agentHome(t)
	stubInventoryNames(t)
	before := fingerprint(t, home)
	if _, err := activateInventory(home, t0); !errors.Is(err, errNotImported) {
		t.Fatal(err)
	}
	mustImport(t, home)
	rep, err := activateInventory(home, t0)
	if err != nil || rep.Action != "activated" || rep.Backup == "" || !rep.Parity.Equal || rep.Parity.Identity != "equal" || rep.Parity.Local != "macbook" {
		t.Fatal(err, rep)
	}
	if rep, err = activateInventory(home, t0); err != nil || rep.Action != "already_active" {
		t.Fatal(err, rep)
	}
	legacy, _ := loadInventory(home, "mac-test", "")
	got, source, err := loadSource(home, "mac-test", "")
	if err != nil || source != SourceNative || !reflect.DeepEqual(got, legacy) {
		t.Fatal("native read differs from Agent Home", source, err)
	}
	if _, err := importInventory(home, false, t0); !errors.Is(err, errActive) {
		t.Fatal("import over an active copy", err)
	}
	if fingerprint(t, home) != before {
		t.Fatal("Agent Home was written")
	}

	// A change in Agent Home after the import is a second writer.
	putFile(t, home, ".agents/fleet/devices.json", `{"tablet": {"model": "Tab", "type": "tablet", "system": "Android", "t3Client": false, "test": "Chrome"}}`)
	if _, err := loadAuto(home, "mac-test", ""); !errors.Is(err, errTwoWriters) {
		t.Fatal("second writer not detected", err)
	}
	d, _ := readNative(home)
	p := parity(home, "mac-test", "", d)
	want := []Difference{{"devices", "phone", "missing_agent_home"}, {"devices", "tablet", "missing_native"}}
	if p.Equal || !reflect.DeepEqual(p.Differences, want) {
		t.Fatalf("%+v", p)
	}
	t.Setenv(InventoryEnv, "agent-home")
	if got, source, err := loadSource(home, "mac-test", ""); err != nil || source != SourceAgentHome || len(got.Devices) != 1 || got.Devices["tablet"].Model != "Tab" {
		t.Fatal("override did not force Agent Home", err)
	}
	t.Setenv(InventoryEnv, "other")
	if _, err := loadAuto(home, "mac-test", ""); !errors.Is(err, errMode) {
		t.Fatal(err)
	}
	t.Setenv(InventoryEnv, "")

	r, err := rollbackInventory(home, t0)
	if err != nil || r.Action != "deactivated" {
		t.Fatal(err, r)
	}
	if got, source, err := loadSource(home, "mac-test", ""); err != nil || source != SourceAgentHome || got.Devices["tablet"].Model != "Tab" {
		t.Fatal("rollback did not restore the Agent Home reader", err)
	}
	if r, err = rollbackInventory(home, t0); err != nil || r.Action != "already_inactive" {
		t.Fatal(err, r)
	}
}

func TestIdentityParityWithLocalRegistration(t *testing.T) {
	home := agentHome(t)
	putFile(t, home, ".t3/userdata/environment-id", "env-new\n")
	putFile(t, home, ".agents/.local/machine.json", `{"host": "new-box", "environment": "env-new", "system": "Linux",
		"limits": {"reserve_gib": 4, "free_disk_gib": 10, "load_per_cpu": 0.75, "jobs": 1}}`)
	mustImport(t, home)
	d, _ := readNative(home)
	p := parity(home, "new-box", "", d)
	if !p.Equal || p.Local != "new-box" {
		t.Fatalf("%+v", p)
	}
	if p := parity(home, "mac-test", "", d); p.Equal || p.Identity != "conflict" {
		t.Fatalf("foreign registration accepted: %+v", p)
	}
	if d.Machines["new-box"] != nil {
		t.Fatal("local registration published into the copy")
	}
}

func TestInvalidSources(t *testing.T) {
	for name, change := range map[string]func(t *testing.T, home string){
		"unknown machine exclusion": func(t *testing.T, home string) {
			putFile(t, home, ".agents/config.json", `{"machineExclusions": {"ghost": {"plugins": ["x"]}}}`)
		},
		"unknown exclusion key": func(t *testing.T, home string) {
			putFile(t, home, ".agents/config.json", `{"machineExclusions": {"macbook": {"mcp": ["x"]}}}`)
		},
		"duplicate environment": func(t *testing.T, home string) {
			putFile(t, home, ".agents/fleet/machines.json", `{"a": {"host": "a", "environment": "e", "limits": {"load_per_cpu": 1, "jobs": 1}},
				"b": {"host": "b", "environment": "e", "limits": {"load_per_cpu": 1, "jobs": 1}}}`)
		},
		"trailing data": func(t *testing.T, home string) {
			putFile(t, home, ".agents/fleet/devices.json", `{} {}`)
		},
		"device named like machine": func(t *testing.T, home string) {
			putFile(t, home, ".agents/fleet/devices.json", `{"macbook": {"model": "x"}}`)
		},
	} {
		t.Run(name, func(t *testing.T) {
			home := agentHome(t)
			change(t, home)
			if _, err := importInventory(home, true, t0); err == nil {
				t.Fatal("accepted")
			}
			if _, err := importInventory(home, false, t0); err == nil {
				t.Fatal("accepted")
			}
			if _, err := os.Lstat(NativePath(home)); !errors.Is(err, os.ErrNotExist) {
				t.Fatal("wrote an invalid copy")
			}
		})
	}
	home, _ := filepath.EvalSymlinks(t.TempDir())
	if _, err := importInventory(home, false, t0); !errors.Is(err, errNoAgentHome) {
		t.Fatal(err)
	}
}

func TestUnsafeNativePaths(t *testing.T) {
	home := agentHome(t)
	mustImport(t, home)
	dir := filepath.Dir(NativePath(home))
	os.Chmod(NativePath(home), 0o644)
	if _, err := loadAuto(home, "mac-test", ""); !errors.Is(err, errNativeUnsafe) {
		t.Fatal("readable file accepted", err)
	}
	os.Chmod(NativePath(home), 0o600)
	os.Chmod(dir, 0o755)
	if _, err := readNative(home); !errors.Is(err, errNativeUnsafe) {
		t.Fatal("open directory accepted", err)
	}
	os.Chmod(dir, 0o700)

	other := agentHome(t)
	if err := os.MkdirAll(filepath.Join(other, ".local/state/fleet"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(dir, filepath.Join(other, ".local/state/fleet/inventory")); err != nil {
		t.Fatal(err)
	}
	if _, err := readNative(other); !errors.Is(err, errNativeUnsafe) {
		t.Fatal("linked directory accepted", err)
	}
	if _, err := importInventory(other, false, t0); !errors.Is(err, errNativeUnsafe) {
		t.Fatal("wrote through a link", err)
	}
}

func TestSingleWriterLock(t *testing.T) {
	home := agentHome(t)
	mustImport(t, home)
	release, err := lockFile(pathsFor(home).lock)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := activateInventory(home, t0); !errors.Is(err, errNativeBusy) {
		t.Fatal("second writer entered", err)
	}
	if _, err := rollbackInventory(home, t0); !errors.Is(err, errNativeBusy) {
		t.Fatal("second writer entered", err)
	}
	release()
	stubInventoryNames(t)
	if _, err := activateInventory(home, t0); err != nil {
		t.Fatal(err)
	}
}

func TestCorruptCopyFailsClosedAndRollsBack(t *testing.T) {
	home := agentHome(t)
	mustImport(t, home)
	putFile(t, home, ".local/state/fleet/inventory/inventory.json", `{"version": 1, "active": tru`)
	if _, err := loadAuto(home, "mac-test", ""); !errors.Is(err, errNativeCorrupt) {
		t.Fatal("corrupt copy ignored", err)
	}
	r, err := rollbackInventory(home, t0)
	if err != nil || r.Action != "quarantined" || r.Backup == "" {
		t.Fatal(err, r)
	}
	if got, err := loadAuto(home, "mac-test", ""); err != nil || got.Local != "macbook" {
		t.Fatal(err)
	}
	b, _ := os.ReadFile(filepath.Join(pathsFor(home).backups, r.Backup))
	if !strings.Contains(string(b), "tru") {
		t.Fatal("quarantined copy lost")
	}
	if _, err := restoreInventory(home, r.Backup, t0); !errors.Is(err, errNativeCorrupt) {
		t.Fatal("restored a corrupt copy", err)
	}
}

func TestRestoreBackup(t *testing.T) {
	home := agentHome(t)
	stubInventoryNames(t)
	first := mustImport(t, home)
	putFile(t, home, ".agents/fleet/devices.json", `{}`)
	second := mustImport(t, home)
	if second.Action != "replace" || second.Backup == "" || second.Digest == first.Digest {
		t.Fatal(second)
	}
	if _, err := restoreInventory(home, "inventory-x.json", t0); !errors.Is(err, errUnknownBackup) {
		t.Fatal(err)
	}
	if _, err := restoreInventory(home, "inventory-20990101T000000.000000000Z.json", t0); !errors.Is(err, errUnknownBackup) {
		t.Fatal(err)
	}
	if _, err := restoreInventory(home, "../inventory.json", t0); !errors.Is(err, errUnknownBackup) {
		t.Fatal(err)
	}
	if _, err := activateInventory(home, t0); err != nil {
		t.Fatal(err)
	}
	if _, err := restoreInventory(home, second.Backup, t0); !errors.Is(err, errActive) {
		t.Fatal("restore over an active copy", err)
	}
	rollbackInventory(home, t0)
	r, err := restoreInventory(home, second.Backup, t0)
	if err != nil || r.Action != "restored" {
		t.Fatal(err)
	}
	d, _ := readNative(home)
	if d.Active || d.Source.Digest != first.Digest {
		t.Fatal("wrong copy restored")
	}
	if _, err := activateInventory(home, t0); !errors.Is(err, errParity) {
		t.Fatal("activated a copy that differs from Agent Home", err)
	}
}

func TestBackupsArePruned(t *testing.T) {
	home := agentHome(t)
	mustImport(t, home)
	p := pathsFor(home)
	for i := 0; i < keepBackups+5; i++ {
		if _, err := p.backup([]byte("{}"), t0); err != nil {
			t.Fatal(err)
		}
	}
	names, err := p.list()
	if err != nil || len(names) != keepBackups {
		t.Fatal(err, len(names))
	}
}

func TestExportRefusesAgentHomeAndExisting(t *testing.T) {
	home := agentHome(t)
	t.Setenv("HOME", home)
	mustImport(t, home)
	for _, to := range []string{filepath.Join(home, ".agents/fleet/out"), filepath.Join(home, ".agents"), home, "relative", filepath.Join(home, "missing/child")} {
		if code := InventoryCommand([]string{"export", "--to", to}, &bytes.Buffer{}, &bytes.Buffer{}); code != 2 {
			t.Errorf("%s: %d", to, code)
		}
	}
	if err := os.Symlink(filepath.Join(home, ".agents"), filepath.Join(home, "link")); err != nil {
		t.Fatal(err)
	}
	if err := writeExport(home, filepath.Join(home, "link/out"), map[string][]byte{}); !errors.Is(err, errExportPath) {
		t.Fatal("exported through a link into Agent Home")
	}
}

func runInventoryJSON(t *testing.T, args ...string) (int, inventoryResult) {
	t.Helper()
	var out, errOut bytes.Buffer
	code := InventoryCommand(append(args, "--json"), &out, &errOut)
	var r inventoryResult
	if err := json.Unmarshal(out.Bytes(), &r); err != nil {
		t.Fatalf("%v: %s %s", args, out.String(), errOut.String())
	}
	if r.Reasons == nil || r.Version != 1 || r.Source != "fleet-inventory" {
		t.Fatalf("%+v", r)
	}
	return code, r
}

func TestInventoryCommand(t *testing.T) {
	home := agentHome(t)
	t.Setenv("HOME", home)
	stubInventoryNames(t)
	before := fingerprint(t, home)
	steps := []struct {
		args   []string
		code   int
		status string
		reason string
	}{
		{[]string{"bogus"}, 2, "error", "invalid_arguments"},
		{[]string{"status", "--dry-run"}, 2, "error", "invalid_arguments"},
		{[]string{"restore"}, 2, "error", "invalid_arguments"},
		{[]string{"status"}, 0, "ok", ""},
		{[]string{"verify"}, 3, "error", "not_imported"},
		{[]string{"export"}, 3, "error", "not_imported"},
		{[]string{"import", "--dry-run"}, 0, "ok", ""},
		{[]string{"import"}, 0, "ok", ""},
		{[]string{"verify"}, 0, "ok", ""},
		{[]string{"activate"}, 0, "ok", ""},
		{[]string{"import"}, 3, "error", "active_inventory"},
		{[]string{"status"}, 0, "ok", ""},
		{[]string{"export"}, 0, "ok", ""},
		{[]string{"rollback"}, 0, "ok", ""},
		{[]string{"backups"}, 0, "ok", ""},
		{[]string{"restore", "nope.json"}, 2, "error", "unknown_backup"},
	}
	for _, s := range steps {
		code, r := runInventoryJSON(t, s.args...)
		reason := ""
		if len(r.Reasons) > 0 {
			reason = r.Reasons[0].Code
		}
		if code != s.code || r.Status != s.status || reason != s.reason {
			t.Fatalf("%v => %d %+v", s.args, code, r)
		}
	}
	_, r := runInventoryJSON(t, "status")
	data, _ := json.Marshal(r.Data)
	var st InventoryStatus
	json.Unmarshal(data, &st)
	if st.Effective != "agent-home" || !st.Exists || st.Active || st.Backups != 2 || st.Counts.Machines != 2 {
		t.Fatalf("%+v", st)
	}
	if fingerprint(t, home) != before {
		t.Fatal("Agent Home was written")
	}

	var out, errOut bytes.Buffer
	if code := InventoryCommand([]string{"status"}, &out, &errOut); code != 0 || !strings.Contains(out.String(), "Leitura: agent-home") {
		t.Fatal(out.String(), errOut.String())
	}
	out.Reset()
	if code := InventoryCommand([]string{"--help"}, &out, &errOut); code != 0 || !strings.Contains(out.String(), "fleet inventory import") {
		t.Fatal(out.String())
	}
}

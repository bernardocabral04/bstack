package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"testing"
	"time"
)

func providerSample(t *testing.T, name string) providerReport {
	t.Helper()
	contract := providerContracts[name]
	report := providerReport{Version: 1, Command: "eligibility", Provider: name, Status: "blocked", Model: contract.model, Checks: map[string]string{}}
	for _, check := range contract.checks {
		v := strings.Fields(check.values)[0]
		report.Checks[check.name] = v
		if v != "ok" && !slices.Contains(report.Blockers, v) {
			report.Blockers = append(report.Blockers, v)
		}
	}
	if name == "openai" {
		report.Price = map[string]string{"model": contract.model, "unit": "credits_per_million", "input": "1.0", "cachedInput": "0.01", "output": "2.00"}
	}
	return report
}

func TestProviderContractStrict(t *testing.T) {
	for _, name := range []string{"anthropic", "openai"} {
		report := providerSample(t, name)
		data, _ := json.Marshal(report)
		if _, ok := parseProviderReport(name, data); !ok {
			t.Fatal(name)
		}
		for _, change := range []func(map[string]any){
			func(v map[string]any) { v["provider"] = "private" },
			func(v map[string]any) { v["account"] = "private" },
			func(v map[string]any) { v["model"] = "unreviewed" },
			func(v map[string]any) { delete(v, "browserOpened") },
			func(v map[string]any) { v["modelTurns"] = true },
			func(v map[string]any) { v["modelTurns"] = 1 },
			func(v map[string]any) { v["canSend"] = true },
			func(v map[string]any) { v["canSend"] = nil },
			func(v map[string]any) { v["checks"].(map[string]any)["quota"] = "private" },
			func(v map[string]any) { v["checks"].(map[string]any)["quota"] = "config_invalid" },
			func(v map[string]any) { v["checks"].(map[string]any)["release"] = "ok" },
			func(v map[string]any) { v["checks"].(map[string]any)["extra"] = "ok" },
			func(v map[string]any) { v["price"] = nil },
			func(v map[string]any) { v["price"] = map[string]any{"model": "private"} },
			func(v map[string]any) { v["blockers"] = []string{} },
			func(v map[string]any) { v["blockers"] = append(report.Blockers, report.Blockers[0]) },
			func(v map[string]any) { slices.Reverse(v["blockers"].([]any)) },
		} {
			var v map[string]any
			if err := json.Unmarshal(data, &v); err != nil {
				t.Fatal(err)
			}
			change(v)
			altered, _ := json.Marshal(v)
			if _, ok := parseProviderReport(name, altered); ok {
				t.Fatal(string(altered))
			}
		}
		for _, raw := range [][]byte{append(bytes.Clone(data), []byte("{}")...), append([]byte(`{"modelTurns":0,`), data[1:]...),
			bytes.Replace(data, []byte(`"status"`), []byte(`"Status"`), 1), append(bytes.Repeat([]byte("X"), 20000), data...)} {
			if _, ok := parseProviderReport(name, raw); ok {
				t.Fatal("ambiguous response", name)
			}
		}
	}
	v := providerSample(t, "openai")
	for _, price := range []string{"0", "-1", "0.0000", "1e10", "1.000000001", "operator", "00.1"} {
		v.Price["output"] = price
		data, _ := json.Marshal(v)
		if _, ok := parseProviderReport("openai", data); ok {
			t.Fatal(price)
		}
	}
}

func TestProviderDoctorLocalBeforeLive(t *testing.T) {
	h, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", h)
	t.Setenv("FLEET_POLICY", filepath.Join(h, "not-a-policy"))
	var out, stderr bytes.Buffer
	for _, args := range [][]string{
		{"openai", "--live"}, {"openai", "--json"}, {"openai", "--live", "--live", "--json"}, {"openai", "--live", "--json", "--json"},
		{"anthropic", "--live", "--simulate", "--json"}, {"openai", "--live", "--target", "/private", "--json"},
		{"openai", "--live", "--target", "UPPER", "--json"}, {"anthropic", "--live", "--target", "--json"},
		{"openai", "--target", "ok", "--target", "again", "--live", "--json"},
		{"other", "--live", "--json"}, {"anthropic", "--live", "--json", "--", "message"},
		{"openai", "--live", "--json", "--file", "/tmp/other"},
	} {
		out.Reset()
		stderr.Reset()
		if code := run(append([]string{"doctor", "provider"}, args...), &out, &stderr); code != 2 {
			t.Fatal(args, code)
		}
		if slices.Contains(args, "--json") && (!strings.Contains(out.String(), "invalid_arguments") || stderr.Len() != 0) {
			t.Fatal(out.String())
		}
	}
	for _, args := range [][]string{{"doctor", "provider", "openai", "--live", "--json"}, {"doctor", "provider", "anthropic", "--target", "Lab.1", "--json", "--live"}} {
		out.Reset()
		stderr.Reset()
		if code := run(args, &out, &stderr); code != 5 || !strings.Contains(out.String(), "provider_installation_unconfirmed") || stderr.Len() != 0 {
			t.Fatal(code, out.String(), stderr.String())
		}
	}
	if files, err := os.ReadDir(h); err != nil || len(files) != 0 {
		t.Fatal(files, err)
	}
}

func TestProviderReaderBounded(t *testing.T) {
	h, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	script := filepath.Join(h, "fixture")
	t.Setenv("FLEET_TEST_SECRET", "private")
	t.Setenv("PATH", h)
	for _, tc := range []struct {
		script string
		want   bool
	}{
		{`import os,sys
assert os.getcwd()=="/" and os.getenv("FLEET_TEST_SECRET") is None
assert sys.argv[1:]==["eligibility","valid"]
assert sys.stdin.read()==""
print("ok")
sys.exit(1)`, true},
		{`print("unexpected_success")`, false},
		{`import sys
print("unconfirmed",file=sys.stderr)
sys.exit(1)`, false},
		{`import sys
print("X"*25000)
sys.exit(1)`, false},
	} {
		if err := os.WriteFile(script, []byte(tc.script), 0600); err != nil {
			t.Fatal(err)
		}
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		data, ok := readProvider(ctx, h, script, providerRequest{target: "valid"})
		cancel()
		if ok != tc.want || (ok && string(data) != "ok\n") || (!ok && len(data) > 0) {
			t.Fatal(tc.script, ok, len(data))
		}
	}
	if err := os.WriteFile(script, []byte("import time\ntime.sleep(30)\n"), 0600); err != nil {
		t.Fatal(err)
	}
	start := time.Now()
	ctx, cancel := context.WithTimeout(context.Background(), 150*time.Millisecond)
	defer cancel()
	if data, ok := readProvider(ctx, h, script, providerRequest{}); ok || len(data) > 0 || ctx.Err() == nil || time.Since(start) > 4*time.Second {
		t.Fatal("timeout", ok, ctx.Err())
	}
}

// Real test executable in a private installation. No account, external
// client, coordinator, browser or network participates in this test.
func TestProviderInstalledReport(t *testing.T) {
	h, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	prefix := filepath.Join(h, ".local/opt/fleet")
	p := testInstall{t: t, root: filepath.Join(prefix, "versions", fixtureVersion+"-"+runtime.GOOS+"-"+runtime.GOARCH)}
	manifest := map[string]versionFile{}
	put := func(path string, data []byte, executable bool) {
		mode := os.FileMode(0400)
		if executable {
			mode = 0500
		}
		p.write(path, data, mode)
		manifest[path] = versionFile{Exec: &executable, Size: int64(len(data)), SHA256: fmt.Sprintf("%x", sha256.Sum256(data))}
	}
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	exe, err := os.ReadFile(self)
	if err != nil {
		t.Fatal(err)
	}
	put("bin/fleet", exe, true)
	put(versionSkill, []byte("installed\n"), false)
	sample, _ := json.Marshal(providerSample(t, "openai"))
	put("adapters/openai/fleet-openai-cli", []byte("import os,sys\nassert os.environ.get('FLEET_PROVIDER_PROFILE') == (sys.argv[2] if len(sys.argv)==3 else None)\nprint('"+string(sample)+"')\nsys.exit(1)\n"), true)
	module := "adapters/openai/fleet_openai/__init__.py"
	put(module, nil, false)
	raw, err := json.Marshal(map[string]any{"format": 1, "version": fixtureVersion, "os": runtime.GOOS, "arch": runtime.GOARCH, "fleet": "native", "files": manifest})
	if err != nil {
		t.Fatal(err)
	}
	p.write("manifest.json", raw, 0400)
	current := filepath.Join(prefix, "current")
	if err := os.Symlink(p.root, current); err != nil {
		t.Fatal(err)
	}
	check := func(want int, reason string, extra ...string) {
		t.Helper()
		args := append([]string{"fleet-cli", "doctor", "provider", "openai", "--live", "--json"}, extra...)
		cmd := exec.Command(filepath.Join(p.root, "bin/fleet"), args...)
		cmd.Env = []string{"HOME=" + h, "PATH=", "GORACE=atexit_sleep_ms=0", "FLEET_PROVIDER_PROFILE=should-not-be-inherited"}
		cmd.Dir = h
		data, err := cmd.CombinedOutput()
		var r result
		if cmd.ProcessState == nil || cmd.ProcessState.ExitCode() != want || json.Unmarshal(data, &r) != nil ||
			r.Command != "doctor provider" || r.Source != "installed_adapter" || len(r.Reasons) != 1 || r.Reasons[0].Code != reason ||
			(want == 3) != (r.Data != nil) || bytes.Contains(data, []byte(h)) {
			t.Fatal(err, string(data))
		}
	}
	check(3, "provider_ineligible")
	pin := fmt.Sprintf("%x", sha256.Sum256(raw))
	check(3, "provider_ineligible", "--manifest-sha256", pin, "--client-profile", "sample", "--target", "sample")
	check(5, "provider_installation_unconfirmed", "--manifest-sha256", strings.Repeat("a", 64))
	for _, bad := range []string{"", "..", "a/b", "a.1", "-lab", "A", "é", strings.Repeat("x", 33)} {
		check(2, "invalid_arguments", "--client-profile", bad)
	}
	check(2, "invalid_arguments", "--client-profile", "one", "--client-profile", "two")
	check(2, "invalid_arguments", "--manifest-sha256", "opaque")
	check(2, "invalid_arguments", "--manifest-sha256", pin, "--manifest-sha256", pin)
	extra := "adapters/openai/fleet_openai/extra.py"
	p.write(extra, []byte("private"), 0400)
	check(5, "provider_installation_unconfirmed")
	if err := os.Remove(filepath.Join(p.root, extra)); err != nil {
		t.Fatal(err)
	}
	p.write(module, []byte("# changed\n"), 0400)
	check(5, "provider_installation_unconfirmed")
	p.write(module, nil, 0400)
	check(3, "provider_ineligible")
	if err := os.Remove(current); err != nil {
		t.Fatal(err)
	}
	check(5, "provider_installation_unconfirmed")
	alt := filepath.Join(h, "private-lab")
	if err := os.Rename(prefix, alt); err != nil {
		t.Fatal(err)
	}
	p.root = filepath.Join(alt, "versions", filepath.Base(p.root))
	if err := os.Symlink(p.root, filepath.Join(alt, "current")); err != nil {
		t.Fatal(err)
	}
	check(5, "provider_installation_unconfirmed")
	check(5, "provider_installation_unconfirmed", "--manifest-sha256", strings.Repeat("0", 64))
	check(3, "provider_ineligible", "--manifest-sha256", pin)
	check(3, "provider_ineligible", "--manifest-sha256", pin, "--target", "lab", "--client-profile", "lab")
	versions := filepath.Join(alt, "versions")
	if err := os.Chmod(versions, 0770); err != nil {
		t.Fatal(err)
	}
	check(5, "provider_installation_unconfirmed", "--manifest-sha256", pin)
	if err := os.Chmod(versions, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(alt, 0770); err != nil {
		t.Fatal(err)
	}
	check(5, "provider_installation_unconfirmed", "--manifest-sha256", pin)
	if err := os.Chmod(alt, 0700); err != nil {
		t.Fatal(err)
	}
	h = t.TempDir()
	check(5, "provider_installation_unconfirmed", "--manifest-sha256", pin)
}

func TestProviderEmptyInitializer(t *testing.T) {
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	executable := false
	entry := versionFile{Exec: &executable, Size: 0, SHA256: fmt.Sprintf("%x", sha256.Sum256(nil))}
	for _, name := range []string{"__init__.py", "helper.py", "fleet-openai-cli", "manifest.json", "SKILL.md"} {
		path := filepath.Join(dir, name)
		if err := os.WriteFile(path, nil, 0600); err != nil {
			t.Fatal(err)
		}
		if f, _, ok := openVersionFile(path, 4096); ok {
			f.Close()
			t.Fatal("general check allowed empty", name)
		}
		if entry.checkFile(path, false, false) != (name == "__init__.py") {
			t.Fatal(name)
		}
		bad := entry
		bad.SHA256 = strings.Repeat("0", 64)
		if bad.checkFile(path, false, false) {
			t.Fatal("digest", name)
		}
		bad = entry
		bad.Size = 1
		if bad.checkFile(path, false, false) {
			t.Fatal("size", name)
		}
		if err := os.Chmod(path, 0700); err != nil {
			t.Fatal(err)
		}
		executable = true
		if entry.checkFile(path, true, false) {
			t.Fatal("empty executable", name)
		}
		executable = false
		if err := os.Chmod(path, 0601); err != nil {
			t.Fatal(err)
		}
		if entry.checkFile(path, false, false) {
			t.Fatal("executable bit", name)
		}
	}
}

package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func TestVersionUnpackaged(t *testing.T) {
	t.Setenv("HOME", "")
	t.Setenv("PATH", "")
	for _, alias := range []string{"version", "--version"} {
		r := command(t, 0, alias)
		info, ok := r.Data.(map[string]any)
		if !ok || r.Command != "version" || r.Status != "ok" || r.Source != "binary" ||
			info["package"] != "unpackaged" || info["version"] != nil ||
			info["os"] != runtime.GOOS || info["arch"] != runtime.GOARCH {
			t.Fatalf("%s returned %+v", alias, r)
		}
		var out, stderr bytes.Buffer
		if code := run([]string{alias}, &out, &stderr); code != 0 || stderr.Len() != 0 ||
			!strings.Contains(out.String(), "sem pacote") {
			t.Fatalf("%s: code %d, out %q, err %q", alias, code, out.String(), stderr.String())
		}
	}
}

func TestVersionArgumentErrorsDoNotRequireHome(t *testing.T) {
	t.Setenv("HOME", "")
	for _, args := range [][]string{
		{"version", "unexpected"}, {"version", "--snapshot", "absent"},
		{"--version", "--urgent"}, {"version", "--simulate"}, {"version", "--managed"},
		{"version", "--pool", "cloud"}, {"--version", "--version"}, {"version", "--json"},
	} {
		if r := command(t, 2, args...); r.Status != "error" || len(r.Reasons) != 1 ||
			r.Reasons[0].Code != "invalid_arguments" {
			t.Fatalf("%v: %+v", args, r)
		}
	}
	for _, alias := range []string{"version", "--version"} {
		r := command(t, 0, alias, "--help")
		if r.Command != "help" || !strings.Contains(r.Data.(string), "fleet version [--json]") {
			t.Fatalf("missing help for %s", alias)
		}
	}
}

const fixtureVersion = "0.2.0-rc126.1"

func versionFixture(t *testing.T) (testInstall, string, []byte) {
	t.Helper()
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	binary, err := os.ReadFile(self)
	if err != nil {
		t.Fatal(err)
	}
	base := t.TempDir()
	p := testInstall{t: t, root: filepath.Join(base, "versions", fixtureVersion+"-"+runtime.GOOS+"-"+runtime.GOARCH)}
	skill := []byte("name: manage\n")
	p.write("bin/fleet", binary, 0o500)
	p.write("plugin/skills/manage/SKILL.md", skill, 0o400)
	files := map[string]any{
		"bin/fleet":                     map[string]any{"exec": true, "size": len(binary), "sha256": fmt.Sprintf("%x", sha256.Sum256(binary))},
		"plugin/skills/manage/SKILL.md": map[string]any{"exec": false, "size": len(skill), "sha256": fmt.Sprintf("%x", sha256.Sum256(skill))},
	}
	raw, err := json.Marshal(map[string]any{"format": 1, "version": fixtureVersion, "os": runtime.GOOS,
		"arch": runtime.GOARCH, "fleet": "native", "files": files, "stateSchema": 16})
	if err != nil {
		t.Fatal(err)
	}
	p.write("manifest.json", raw, 0o400)
	link := filepath.Join(base, "fleet")
	if err = os.Symlink(p.root, filepath.Join(base, "current")); err != nil {
		t.Fatal(err)
	}
	if err = os.Symlink("current/bin/fleet", link); err != nil {
		t.Fatal(err)
	}
	return p, link, raw
}

func runVersion(t *testing.T, path string, exit int, args ...string) []byte {
	t.Helper()
	cmd := exec.Command(path, append([]string{"fleet-cli"}, args...)...)
	cmd.Env = []string{"PATH=", "GORACE=atexit_sleep_ms=0"}
	cmd.Dir = t.TempDir()
	raw, err := cmd.CombinedOutput()
	if cmd.ProcessState == nil || cmd.ProcessState.ExitCode() != exit {
		t.Fatalf("%s: %v, out %q", args, err, raw)
	}
	return raw
}

func TestVersionFromInstalledLauncher(t *testing.T) {
	p, link, manifest := versionFixture(t)
	for _, alias := range []string{"version", "--version"} {
		var r result
		raw := runVersion(t, link, 0, alias, "--json")
		if json.Unmarshal(raw, &r) != nil || r.Version != 1 || r.Status != "ok" || r.Command != "version" ||
			r.Source != "manifest" || bytes.Contains(raw, []byte(p.root)) {
			t.Fatalf("unexpected envelope %s", raw)
		}
		info := r.Data.(map[string]any)
		if info["package"] != "local_match" || info["version"] != fixtureVersion ||
			info["manifestSha256"] != fmt.Sprintf("%x", sha256.Sum256(manifest)) ||
			info["skillSha256"] != fmt.Sprintf("%x", sha256.Sum256([]byte("name: manage\n"))) ||
			info["fleetSha256"] == nil {
			t.Fatalf("bad local evidence %s", raw)
		}
		if line := runVersion(t, p.self(), 0, alias); !strings.Contains(string(line), "fleet "+fixtureVersion) {
			t.Fatalf("missing version in %s", line)
		}
	}
}

func TestVersionRejectsUnconfirmedInstallation(t *testing.T) {
	p, link, good := versionFixture(t)
	tests := []struct {
		name   string
		body   []byte
		reason string
	}{
		{"missing", nil, "invalid_manifest"},
		{"syntax", []byte(`{"private":"not-for-output"`), "invalid_manifest"},
		{"duplicate", append([]byte(`{"Version":"shadow",`), good[1:]...), "invalid_manifest"},
		{"trailing", append(bytes.Clone(good), []byte(`{}`)...), "invalid_manifest"},
		{"different release", bytes.Replace(good, []byte(fixtureVersion), []byte("9.0.0"), 1), "invalid_manifest"},
		{"wrong OS", bytes.Replace(good, []byte(runtime.GOOS), []byte("unsupported"), 1), "invalid_manifest"},
		{"wrong binary", bytes.Replace(good, []byte(`"sha256":"`), []byte(`"sha256":"00`), 1), "binary_mismatch"},
		{"non-executable", bytes.Replace(good, []byte(`"exec":true`), []byte(`"exec":false`), 1), "binary_mismatch"},
		{"huge", bytes.Repeat([]byte(" "), (1<<20)+1), "invalid_manifest"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if tt.body == nil {
				if err := os.Remove(filepath.Join(p.root, "manifest.json")); err != nil {
					t.Fatal(err)
				}
			} else {
				p.write("manifest.json", tt.body, 0o400)
			}
			raw := runVersion(t, link, 5, "version", "--json")
			var r result
			if json.Unmarshal(raw, &r) != nil || len(r.Reasons) != 1 || r.Reasons[0].Code != tt.reason ||
				r.Status != "error" || bytes.Contains(raw, []byte("not-for-output")) || bytes.Contains(raw, []byte(p.root)) {
				t.Fatalf("unexpected error %s", raw)
			}
			info := r.Data.(map[string]any)
			if info["package"] != "invalid" || info["version"] != nil || info["manifestSha256"] != nil {
				t.Fatalf("unverified release %s", raw)
			}
		})
	}
}

func TestVersionRejectsRedirectedEvidence(t *testing.T) {
	p, link, good := versionFixture(t)
	for _, tt := range []struct {
		name, reason string
		body         []byte
	}{
		{"manifest.json", "invalid_manifest", good},
		{"plugin/skills/manage/SKILL.md", "skill_mismatch", []byte("name: manage\n")},
	} {
		path := filepath.Join(p.root, tt.name)
		other := filepath.Join(t.TempDir(), "outside")
		if err := os.Rename(path, other); err != nil {
			t.Fatal(err)
		}
		for _, redirect := range []func(string, string) error{os.Symlink, os.Link} {
			if err := redirect(other, path); err != nil {
				t.Fatal(err)
			}
			raw := runVersion(t, link, 5, "--version", "--json")
			if !bytes.Contains(raw, []byte(tt.reason)) || bytes.Contains(raw, []byte(other)) {
				t.Fatalf("unexpected result for %q: %s", tt.name, raw)
			}
			if err := os.Remove(path); err != nil {
				t.Fatal(err)
			}
		}
		p.write(tt.name, tt.body, 0o400)
	}
	p.write("plugin/skills/manage/SKILL.md", []byte("name: manual\n"), 0o400)
	if raw := runVersion(t, link, 5, "version", "--json"); !bytes.Contains(raw, []byte("skill_mismatch")) {
		t.Fatal(string(raw))
	}
}

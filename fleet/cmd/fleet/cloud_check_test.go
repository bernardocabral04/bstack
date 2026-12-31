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
	"syscall"
	"testing"
	"time"
)

func TestCloudCheckArguments(t *testing.T) {
	pin := strings.Repeat("a", 64)
	for _, good := range [][]string{{"status"}, {"run", "agent-flow"}, {"finish", "a"}, {"run", "a", "--manifest-sha256", pin}} {
		if _, _, ok := cloudCheckArgs(good); !ok {
			t.Fatal(good)
		}
	}
	for _, bad := range [][]string{{}, {"run"}, {"status", "x"}, {"run", "A"}, {"run", "--all"}, {"run", "a", "b"}, {"run", "../a"}, {"manual", "plan"},
		{"plan"}, {"run", "a", "--manifest-sha256", "x"}, {"--manifest-sha256", pin}, {"run", "a", "--force"}} {
		if _, _, ok := cloudCheckArgs(bad); ok {
			t.Fatal(bad)
		}
		var out, errOut bytes.Buffer
		if code := cloudCheck(bad, &out, &errOut); code != 2 || !strings.Contains(out.String(), "arguments_invalid") {
			t.Fatal(bad, code, out.String())
		}
	}
	var out, errOut bytes.Buffer
	if code := run([]string{"cloud-check", "--help"}, &out, &errOut); code != 0 || !strings.Contains(out.String(), "finish nunca envia") {
		t.Fatal(code, out.String())
	}
	out.Reset()
	// This test binary is not an installation.
	if code := run([]string{"cloud-check", "run", "demo"}, &out, &errOut); code != 2 || !strings.Contains(out.String(), "installation_unconfirmed") {
		t.Fatal(code, out.String())
	}
}

// The installed command runs only the adapter of its own checked package.
func TestCloudCheckInstalled(t *testing.T) {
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
	put("adapters/anthropic/fleet-anthropic-cli", []byte("raise SystemExit(9)\n"), true)
	put("adapters/anthropic/fleet-anthropic", []byte(`import json, os, signal, sys, time
def stop(*_):
    time.sleep(0.5); print("put back", flush=True); sys.exit(2)
signal.signal(signal.SIGTERM, stop)
print(json.dumps({"args": sys.argv[1:], "env": sorted(os.environ), "cli": os.environ["FLEET_CLI"]}), flush=True)
if sys.argv[-1] == "slow": time.sleep(30)
sys.exit({"demo": 0, "broken": 1, "free": 3}.get(sys.argv[-1], 0))
`), true)
	put("adapters/anthropic/fleet_anthropic/__init__.py", nil, false)
	raw, err := json.Marshal(map[string]any{"format": 1, "version": fixtureVersion, "os": runtime.GOOS, "arch": runtime.GOARCH, "fleet": "native", "files": manifest})
	if err != nil {
		t.Fatal(err)
	}
	p.write("manifest.json", raw, 0400)
	if err := os.Symlink(p.root, filepath.Join(prefix, "current")); err != nil {
		t.Fatal(err)
	}
	fleetPath := filepath.Join(p.root, "bin/fleet")
	command := func(args ...string) *exec.Cmd {
		cmd := exec.Command(fleetPath, append([]string{"fleet-cli", "cloud-check"}, args...)...)
		cmd.Env = []string{"HOME=" + h, "PATH=", "GORACE=atexit_sleep_ms=0", "ANTHROPIC_API_KEY=x", "PYTHONPATH=/x", "FLEET_CLI=/x"}
		return cmd
	}
	for name, want := range map[string]int{"demo": 0, "broken": 1, "free": 3} {
		cmd := command("run", name)
		data, _ := cmd.CombinedOutput()
		var seen struct {
			Args, Env []string
			CLI       string
		}
		if cmd.ProcessState.ExitCode() != want || json.Unmarshal(data, &seen) != nil || strings.Join(seen.Args, " ") != "cloud-check run "+name || seen.CLI != fleetPath {
			t.Fatal(name, string(data))
		}
		if env := strings.Join(seen.Env, " "); strings.Contains(env, "ANTHROPIC") || strings.Contains(env, "PYTHONPATH") {
			t.Fatal(env)
		}
	}
	// A signal reaches the adapter once and waits for it to finish.
	cmd := command("run", "slow")
	var out bytes.Buffer
	cmd.Stdout = &out
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	time.Sleep(2 * time.Second)
	if err := cmd.Process.Signal(syscall.SIGTERM); err != nil {
		t.Fatal(err)
	}
	_ = cmd.Wait()
	if cmd.ProcessState.ExitCode() != 2 || strings.Count(out.String(), "put back") != 1 {
		t.Fatal(cmd.ProcessState, out.String())
	}
	p.write("adapters/anthropic/fleet_anthropic/extra.py", []byte("x"), 0400)
	cmd = command("run", "demo")
	if data, _ := cmd.CombinedOutput(); cmd.ProcessState.ExitCode() != 2 || !bytes.Contains(data, []byte("installation_unconfirmed")) {
		t.Fatal(string(data))
	}
}

package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// A copy of the test binary acts as bin/fleet of a synthetic installation.
func init() {
	if len(os.Args) > 1 && os.Args[1] == "provision" {
		os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
	}
}

const testController = `import json, os, sys
import rc33_provision
print(json.dumps({"argv": sys.argv[1:], "env": dict(os.environ), "module": rc33_provision.VALUE,
                  "path": sys.path[0], "file": __file__, "nosite": sys.flags.no_site}))
sys.exit(5)
`

type testInstall struct {
	t            *testing.T
	root, policy string
}

func (p testInstall) write(name string, data []byte, mode fs.FileMode) {
	p.t.Helper()
	path := filepath.Join(p.root, name)
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		p.t.Fatal(err)
	}
	os.Remove(path)
	if err := os.WriteFile(path, data, mode); err != nil {
		p.t.Fatal(err)
	}
	if err := os.Chmod(path, mode); err != nil {
		p.t.Fatal(err)
	}
}

func (p testInstall) pin(path string) {
	p.t.Helper()
	raw, err := os.ReadFile(filepath.Join(p.root, "manifest.json"))
	if err != nil {
		p.t.Fatal(err)
	}
	sum := sha256.Sum256(raw)
	doc, _ := json.Marshal(map[string]any{"version": 1, "state": "/private", "package": map[string]string{"path": path, "manifestSha256": hex.EncodeToString(sum[:])}})
	if err := os.WriteFile(p.policy, doc, 0o600); err != nil {
		p.t.Fatal(err)
	}
}

func (p testInstall) self() string { return filepath.Join(p.root, "bin/fleet") }

func newTestInstall(t *testing.T, binary []byte, drop ...string) testInstall {
	t.Helper()
	base, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	p := testInstall{t, filepath.Join(base, "versions/x"), filepath.Join(base, "operator.json")}
	files := map[string]map[string]any{}
	for name, data := range map[string][]byte{
		"bin/fleet":                 binary,
		"adapters/lab/fleet-lab":    []byte("#!/bin/sh\n"),
		"scripts/rc34_wired.py":     []byte(testController),
		"scripts/rc33_provision.py": []byte("VALUE = 'packaged'\n"),
	} {
		if slices.Contains(drop, name) {
			continue
		}
		executable := !strings.HasSuffix(name, ".py")
		mode := fs.FileMode(0o400)
		if executable {
			mode = 0o500
		}
		p.write(name, data, mode)
		sum := sha256.Sum256(data)
		files[name] = map[string]any{"sha256": hex.EncodeToString(sum[:]), "size": len(data), "exec": executable}
	}
	manifest, _ := json.Marshal(map[string]any{"format": 1, "files": files})
	p.write("manifest.json", manifest, 0o400)
	p.pin(p.root)
	return p
}

func TestProvisionArguments(t *testing.T) {
	const id, job = "0123456789", "rc32-0123456789-job1"
	for _, a := range [][]string{{"preflight"}, {"run", id}, {"status", id}, {"close", id}, {"job", "status", job}, {"job", "logs", job}} {
		if !provisionArgs(a) {
			t.Errorf("refused %q", a)
		}
	}
	for _, a := range [][]string{nil, {"run"}, {"preflight", id}, {"trial", id, "/hook"}, {"run", "0123456789\n"}, {"run", "ABCDEF0123"},
		{"run", "-h"}, {"run", id, "--close"}, {"job", "cancel", job}, {"job", "status", id}, {"job", "logs", job + "1"},
		{"job", "logs", "rc32-0123456789-job2"}, {"--", "run", id}} {
		if provisionArgs(a) {
			t.Errorf("accepted %q", a)
		}
	}
	var out, errOut bytes.Buffer
	if code := run([]string{"provision", "trial", id, "/hook"}, &out, &errOut); code != 2 || !strings.Contains(out.String(), `"invalid_arguments"`) || errOut.Len() == 0 {
		t.Fatal(code, out.String(), errOut.String())
	}
	// This test binary is not an installation, so a valid command stops there.
	out.Reset()
	if code := run([]string{"provision", "status", id}, &out, &errOut); code != 3 || !strings.Contains(out.String(), `"package_required"`) {
		t.Fatal(code, out.String())
	}
}

func TestProvisionPackageRefusals(t *testing.T) {
	const script = "scripts/rc34_wired.py"
	cases := map[string]struct {
		change func(testInstall)
		want   string
	}{
		"intact":            {func(testInstall) {}, ""},
		"bytecode cache":    {func(p testInstall) { p.write("scripts/__pycache__/x.pyc", []byte("x"), 0o600) }, ""},
		"changed script":    {func(p testInstall) { p.write(script, []byte("print()\n"), 0o400) }, "package_mismatch"},
		"changed binary":    {func(p testInstall) { p.write("bin/fleet", []byte("other"), 0o500) }, "package_mismatch"},
		"changed manifest":  {func(p testInstall) { p.write("manifest.json", []byte("{}"), 0o400) }, "package_mismatch"},
		"missing file":      {func(p testInstall) { os.Remove(filepath.Join(p.root, "scripts/rc33_provision.py")) }, "package_mismatch"},
		"shadowing module":  {func(p testInstall) { p.write("scripts/json.py", []byte(""), 0o400) }, "package_mismatch"},
		"writable by group": {func(p testInstall) { os.Chmod(filepath.Join(p.root, script), 0o620) }, "package_mismatch"},
		"writable folder":   {func(p testInstall) { os.Chmod(filepath.Join(p.root, "scripts"), 0o770) }, "package_mismatch"},
		"lost exec bit":     {func(p testInstall) { os.Chmod(filepath.Join(p.root, "adapters/lab/fleet-lab"), 0o400) }, "package_mismatch"},
		"linked script": {func(p testInstall) {
			path := filepath.Join(p.root, script)
			os.Rename(path, filepath.Join(filepath.Dir(p.policy), "real.py"))
			os.Symlink(filepath.Join(filepath.Dir(p.policy), "real.py"), path)
		}, "package_mismatch"},
		"no manifest":   {func(p testInstall) { os.Remove(filepath.Join(p.root, "manifest.json")) }, "package_required"},
		"other package": {func(p testInstall) { p.pin(filepath.Dir(p.root)) }, "package_not_this_installation"},
		"linked package": {func(p testInstall) {
			link := filepath.Join(filepath.Dir(p.policy), "current")
			os.Symlink(p.root, link)
			p.pin(link)
		}, ""},
		"no policy":       {func(p testInstall) { os.Remove(p.policy) }, "policy_missing"},
		"open policy":     {func(p testInstall) { os.Chmod(p.policy, 0o640) }, "policy_insecure"},
		"no package":      {func(p testInstall) { os.WriteFile(p.policy, []byte(`{"version":1}`), 0o600) }, "policy_invalid"},
		"null package":    {func(p testInstall) { os.WriteFile(p.policy, []byte(`{"package":null}`), 0o600) }, "policy_invalid"},
		"repeated key":    {func(p testInstall) { os.WriteFile(p.policy, []byte(`{"package":{},"package":{}}`), 0o600) }, "policy_invalid"},
		"relative policy": {nil, "policy_missing"},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			p := newTestInstall(t, []byte("fleet"))
			if c.change == nil {
				p.policy = "operator.json"
			} else {
				c.change(p)
			}
			root, err := provisionPackage(p.self(), p.policy)
			got := ""
			if err != nil {
				got = err.Error()
			} else if root != p.root {
				t.Fatal(root)
			}
			if got != c.want {
				t.Fatalf("%q, want %q", got, c.want)
			}
		})
	}
	old := newTestInstall(t, []byte("fleet"), script)
	if _, err := provisionPackage(old.self(), old.policy); err == nil || err.Error() != "controller_not_packaged" {
		t.Fatal(err)
	}
}

// The real process replacement, through a link such as ~/.local/bin/fleet.
func TestProvisionRunsThePackagedController(t *testing.T) {
	if provisionPython() == "" {
		t.Skip("needs Python 3.11 or later")
	}
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	binary, err := os.ReadFile(exe)
	if err != nil {
		t.Fatal(err)
	}
	p := newTestInstall(t, binary)
	link := filepath.Join(filepath.Dir(p.policy), "fleet")
	if err := os.Symlink(p.self(), link); err != nil {
		t.Fatal(err)
	}
	planted := filepath.Join(filepath.Dir(p.policy), "planted")
	os.Mkdir(planted, 0o700)
	os.WriteFile(filepath.Join(planted, "rc33_provision.py"), []byte("VALUE = 'planted'\n"), 0o600)
	cmd := exec.Command(link, "provision", "job", "logs", "rc32-0123456789-job1")
	cmd.Dir = planted
	cmd.Env = []string{"HOME=" + planted, "PATH=" + planted, "PYTHONPATH=" + planted, "CPA_POOL_KEY=secret", "T3CODE_THREAD_ID=thread", "RC34_WIRED_POLICY=" + p.policy}
	raw, err := cmd.Output()
	var got struct {
		Argv         []string
		Env          map[string]string
		Module, Path string
		File         string
		NoSite       int
	}
	if cmd.ProcessState == nil || cmd.ProcessState.ExitCode() != 5 || json.Unmarshal(raw, &got) != nil {
		t.Fatalf("%v %q", err, raw)
	}
	if !slices.Equal(got.Argv, []string{"job", "logs", "rc32-0123456789-job1"}) || got.Module != "packaged" || got.NoSite != 1 ||
		got.Path != filepath.Join(p.root, "scripts") || got.File != filepath.Join(p.root, "scripts/rc34_wired.py") {
		t.Fatalf("%+v", got)
	}
	want := map[string]string{"HOME": planted, "PATH": provisionPath, "T3CODE_THREAD_ID": "thread", "RC34_WIRED_POLICY": p.policy}
	for k, v := range want {
		if got.Env[k] != v {
			t.Errorf("%s = %q", k, got.Env[k])
		}
	}
	for _, k := range []string{"CPA_POOL_KEY", "PYTHONPATH"} {
		if _, ok := got.Env[k]; ok {
			t.Errorf("%s reached the controller", k)
		}
	}
	// Nothing runs once a file changes.
	p.write("scripts/rc33_provision.py", []byte("VALUE = 'changed'\n"), 0o400)
	cmd = exec.Command(link, "provision", "preflight")
	cmd.Env = []string{"HOME=" + planted, "RC34_WIRED_POLICY=" + p.policy}
	raw, _ = cmd.Output()
	if cmd.ProcessState.ExitCode() != 3 || !strings.Contains(string(raw), `"package_mismatch"`) {
		t.Fatalf("%d %q", cmd.ProcessState.ExitCode(), raw)
	}
}

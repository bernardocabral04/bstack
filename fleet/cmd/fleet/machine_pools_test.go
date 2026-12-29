package main

import (
	"bytes"
	"fleet/internal/fleet"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func poolHome(t *testing.T, c string) string {
	t.Helper()
	h, p := standaloneHome(t)
	command(t, 0, "inventory", "init", p)
	command(t, 0, "inventory", "activate")
	if err := os.WriteFile(filepath.Join(filepath.Dir(fleet.NativePath(h)), "machine-pools.json"), []byte(c), 0600); err != nil {
		t.Fatal(err)
	}
	return h
}
func TestPoolCLI(t *testing.T) {
	poolHome(t, `{"pools":{"first":{"members":[],"strategy":"priority"},"cloud":{"members":[],"strategy":"capacity"},"boxes":{"members":["station"],"strategy":"capacity"}},"routes":{"build":["first","boxes"]}}`)
	command(t, 0, "pool", "list")
	command(t, 0, "pool", "status", "boxes")
	command(t, 2, "pool", "status", "missing")
	command(t, 2, "route", "ios", "--pool", "cloud")
	command(t, 2, "route", "normal", "--pool", "missing")
	command(t, 2, "route", "build", "--pool", "boxes", "--prefer", "other")
	if r := command(t, 0, "route", "build"); r.Data.(map[string]any)["target"] != "station" {
		t.Fatal(r)
	}
	if r := command(t, 0, "route", "build", "--pool", "cloud"); r.Status != "wait" {
		t.Fatal(r)
	}
	if r := command(t, 0, "route", "tests"); r.Status != "wait" {
		t.Fatal("legacy fallback", r)
	}
	var b bytes.Buffer
	if code := run([]string{"run", "--pool", "boxes", "--", "/bin/echo", "--pool", "--on", "two words"}, &b, &b); code != 0 || b.String() != "--pool --on two words\n" {
		t.Fatal(code, b.String())
	}
	if code := run([]string{"run", "--pool", "cloud", "--", "/usr/bin/true"}, &b, &b); code != 3 {
		t.Fatal(code)
	}
	if code := run([]string{"run", "--pool", "boxes", "--on", "other", "--", "/usr/bin/true"}, &b, &b); code != 2 {
		t.Fatal(code)
	}
}
func TestPoolSSHIsolation(t *testing.T) {
	h := poolHome(t, `{"pools":{"remote":{"members":["other"],"strategy":"priority"}},"runFrom":{"other":["station"]}}`)
	script := `#!/bin/sh
set -eu
while [ "$1" != "--" ]; do shift; done
[ "$2" = other.invalid ] && [ "$#" = 3 ] || exit 2
read -r request || :
case "$3" in
'"$HOME/.local/bin/fleet" worker') echo '{"machine":"other","host":"other.invalid","environment":"test-other","environment_matches":true,"cores":4,"load":0,"ram_gib":8,"available_gib":6,"disk_free_gib":10,"heavy_jobs":0,"blockers":[]}' ;;
'"$HOME/.local/bin/fleet" pool-exec') printf '%s\n' "$request" >>"$HOME/calls"; exit 255 ;;
*) exit 2;;
esac`
	if err := os.WriteFile(filepath.Join(h, "ssh"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", h)
	var b bytes.Buffer
	args := []string{"run", "--pool", "remote", "--home", "--", "echo", "a $(exit 4)"}
	if code := run(append([]string{"run", "--dry-run"}, args[1:]...), &b, &b); code != 0 {
		t.Fatal(code, b.String())
	}
	if code := run(args, &b, &b); code != 255 {
		t.Fatal(code, b.String())
	}
	data, err := os.ReadFile(filepath.Join(h, "calls"))
	if err != nil || bytes.Count(data, []byte("\n")) != 1 || !strings.Contains(string(data), "a $(exit 4)") {
		t.Fatal(string(data), err)
	}
}
func TestPoolPolicyRefused(t *testing.T) {
	h := poolHome(t, `{"pools":{},"pools":{}}`)
	command(t, 4, "route", "build")
	p := filepath.Join(filepath.Dir(fleet.NativePath(h)), "machine-pools.json")
	if err := os.Chmod(p, 0644); err != nil {
		t.Fatal(err)
	}
	command(t, 4, "route", "tests")
}

func TestPoolReceiveRefusesMisdirectedCommand(t *testing.T) {
	poolHome(t, `{"pools":{"boxes":{"members":["station"],"strategy":"priority"}},"runFrom":{"station":["other"]}}`)
	valid := `{"source":"other","target":"station","environment":"test-local","pool":"boxes","home":true,"args":["/bin/echo","hi"]}`
	for _, bad := range []string{
		strings.Replace(valid, "test-local", "wrong", 1), strings.Replace(valid, "other", "unknown", 1),
		strings.Replace(valid, "station", "other", 1), strings.Replace(valid, "boxes", "wrong", 1),
		valid + "{}", strings.Replace(valid, "{", `{"args":[],`, 1),
	} {
		var out, errOut bytes.Buffer
		if code := machinePoolCommand([]string{"pool-exec"}, strings.NewReader(bad), &out, &errOut); code == 0 || out.Len() != 0 {
			t.Fatal(code, out.String())
		}
	}
}

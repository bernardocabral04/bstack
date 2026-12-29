package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"fleet/executor"
	"fleet/internal/fleet"
)

func TestDirectRunLocalWithoutPools(t *testing.T) {
	home := poolHome(t, `{"pools":{}}`)
	var out, stderr bytes.Buffer
	args := []string{"run", "--machine", "station", "--home", "--dry-run", "--", "/bin/pwd"}
	if code := run(args, &out, &stderr); code != 0 {
		t.Fatal(code, stderr.String())
	}
	var plan fleet.PoolReport
	if err := json.Unmarshal(out.Bytes(), &plan); err != nil || plan.Strategy != "machine" || plan.Target != "station" || len(plan.Members) != 1 || !plan.Members[0].CanRun {
		t.Fatal(err, out.String())
	}
	out.Reset()
	if code := run(append(args[:4:4], args[5:]...), &out, &stderr); code != 0 || strings.TrimSpace(out.String()) != home {
		t.Fatal(code, out.String(), stderr.String())
	}
	out.Reset()
	if code := run([]string{"run", "--machine", "station", "--", "/bin/echo", "--machine", "two words"}, &out, &stderr); code != 0 || out.String() != "--machine two words\n" {
		t.Fatal(code, out.String(), stderr.String())
	}
}

func TestDirectRunRejectAmbiguousSelector(t *testing.T) {
	poolHome(t, `{"pools":{"cloud":{"strategy":"capacity","members":[]}}}`)
	for _, flags := range [][]string{{"--machine"}, {"--machine", "missing"}, {"--machine", "station", "--machine", "other"}, {"--prefer", "other", "--machine", "station"}, {"--pool", "cloud", "--machine", "station"}, {"--machine", "station", "--on", "other"}, {"--machine", "station", "--diagnostic", "openai"}} {
		args := append(append([]string{"run"}, flags...), "--", "/bin/echo", "wrong")
		var out, stderr bytes.Buffer
		if code := run(args, &out, &stderr); code != 2 || out.Len() != 0 {
			t.Fatal(args, code, out.String(), stderr.String())
		}
	}
}

func TestDirectRunRemoteNoFallback(t *testing.T) {
	h := poolHome(t, `{"pools":{"both":{"strategy":"priority","members":["station","other"]}},"runFrom":{"other":["station"]}}`)
	script := `#!/bin/sh
set -eu
while [ "$1" != "--" ]; do shift; done
[ "$2" = other.invalid ] && [ "$#" = 3 ] || exit 2
read -r request || :
case "$3" in
'"$HOME/.local/bin/fleet" worker') echo '{"machine":"other","host":"other.invalid","environment":"test-other","environment_matches":true,"cores":4,"load":0,"ram_gib":8,"available_gib":6,"disk_free_gib":10,"heavy_jobs":0,"blockers":'${BLOCKERS:-[]}' }' ;;
'"$HOME/.local/bin/fleet" pool-exec') printf '%s\n' "$request" >>"$HOME/calls"; exit 255 ;;
*) exit 2;;
esac`
	if err := os.WriteFile(filepath.Join(h, "ssh"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", h)
	args := []string{"run", "--machine", "other", "--home", "--", "/bin/echo", "wrong"}
	var out, stderr bytes.Buffer
	t.Setenv("BLOCKERS", `["slots"]`)
	if code := run(args, &out, &stderr); code != 3 || out.Len() != 0 || !strings.Contains(stderr.String(), "slots") {
		t.Fatal(code, out.String(), stderr.String())
	}
	if _, err := os.Stat(filepath.Join(h, "calls")); !os.IsNotExist(err) {
		t.Fatal("blocked target dispatched")
	}
	t.Setenv("BLOCKERS", "[]")
	if code := run(args, &out, &stderr); code != 255 {
		t.Fatal(code, stderr.String())
	}
	data, err := os.ReadFile(filepath.Join(h, "calls"))
	var req executor.PoolRequest
	if err != nil || bytes.Count(data, []byte("\n")) != 1 || json.Unmarshal(data, &req) != nil || req.Target != "other" || req.Pool != "both" || req.Direct {
		t.Fatal(err, string(data))
	}
}

func TestDirectRunReceiverWithoutPool(t *testing.T) {
	poolHome(t, `{"pools":{},"runFrom":{"station":["other"]}}`)
	valid := `{"direct":true,"source":"other","target":"station","environment":"test-local","home":true,"args":["/bin/echo","ok"]}`
	for _, bad := range []string{strings.Replace(valid, "true", "false", 1), strings.Replace(valid, "other", "unknown", 1), strings.Replace(valid, "test-local", "wrong", 1), strings.Replace(valid, `"direct":true`, `"direct":true,"pool":"x"`, 1)} {
		var out, stderr bytes.Buffer
		if code := machinePoolCommand([]string{"pool-exec"}, strings.NewReader(bad), &out, &stderr); code == 0 || out.Len() != 0 {
			t.Fatal(code, out.String())
		}
	}
	var out, stderr bytes.Buffer
	if code := machinePoolCommand([]string{"pool-exec"}, strings.NewReader(valid), &out, &stderr); code != 0 || out.String() != "ok\n" {
		t.Fatal(code, out.String(), stderr.String())
	}
}

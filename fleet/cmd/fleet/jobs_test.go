package main

import (
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestJobCLI(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	command(t, 0, "create", "anthropic", "--simulate", "--request-id", "create", "--name", "test")
	var out, stderr bytes.Buffer
	args := []string{"run", "--simulate", "--json", "--on", "default", "--request-id", "job1", "--", "echo", "--help", "--json", "--on"}
	code := run(args, &out, &stderr)
	var r result
	if code != 3 || json.Unmarshal(out.Bytes(), &r) != nil || r.Status != "running" || r.Next != "job status job1" {
		t.Fatal(code, out.String(), stderr.String())
	}
	command(t, 0, "job", "status", "job1", "--simulate")
	command(t, 0, "job", "logs", "job1", "--simulate")
	command(t, 2, "job", "submit", "job1", "--simulate")
	command(t, 2, "thread", "--simulate", "--on", "default", "--request-id", "t")
	out.Reset()
	if code = run([]string{"thread", "--simulate", "--on", "default", "--request-id", "t", "--", "--json"}, &out, &stderr); code != 3 || json.Valid(out.Bytes()) {
		t.Fatal(code, out.String())
	}
	command(t, 0, "job", "status", "t", "--simulate")
}

// Exercise the actual CLI through separate short-lived clients. Host registration
// and T3 use isolated fixtures. Only the local compute adapter runs a real job.
func TestWorkloadAdapters(t *testing.T) {
	if testing.Short() {
		t.Skip("integration")
	}
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	wrapper := filepath.Join(t.TempDir(), "fleet")
	quoted := "'" + strings.ReplaceAll(exe, "'", "'\\''") + "'"
	script := "#!/bin/sh\nexport FLEET_TEST_PEER=rc11 GORACE=atexit_sleep_ms=0 GOMAXPROCS=1\nexec " + quoted + " -test.run '^TestReplicaCLIPeer$' -- \"$@\"\n"
	if err = os.WriteFile(wrapper, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command("python3", "-B", "../../scripts/smoke_workloads.py", wrapper)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("%v: %s", err, out)
	}
}

func TestJobWait(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	check := func(want int, args ...string) {
		t.Helper()
		var out, stderr bytes.Buffer
		if code := run(args, &out, &stderr); code != want || !json.Valid(out.Bytes()) {
			t.Fatal(code, out.String(), stderr.String())
		}
	}
	for _, bad := range []string{"0", "-1", "86401", "30s"} {
		check(2, "run", "--json", "--simulate", "--on", "default", "--wait", bad, "--provision", "auto", "--request-id", "dedicated", "--", "echo", "hello")
	}
	check(0, "run", "--json", "--simulate", "--on", "default", "--wait", "5", "--provision", "auto", "--request-id", "dedicated", "--", "echo", "hello")
	check(0, "thread", "--json", "--simulate", "--on", "default", "--wait", "5", "--request-id", "follow", "--", "question")
}

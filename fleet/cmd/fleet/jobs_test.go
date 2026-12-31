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

func TestJobDiscardLossConfirmation(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	pin := strings.Repeat("a", 64)
	for _, action := range []string{"status", "logs", "reconcile", "collect", "cancel-queued", "cancel-turn"} {
		r := command(t, 2, "job", action, "missing", "--loss-sha256", pin, "--simulate")
		if len(r.Reasons) == 0 || r.Reasons[0].Code != "invalid_arguments" {
			t.Fatal(r)
		}
	}
	for _, value := range []string{"", strings.ToUpper(pin), pin[1:], "sha256:" + pin, strings.Repeat("g", 64), pin} {
		r := command(t, 2, "job", "discard", "missing", "--loss-sha256", value, "--simulate")
		want := "invalid_arguments"
		if value == pin {
			want = "not_found"
		}
		if len(r.Reasons) == 0 || r.Reasons[0].Code != want {
			t.Fatal(r)
		}
	}
	command(t, 2, "job", "discard", "missing", "--loss-sha256", pin, "--loss-sha256", pin, "--simulate")
	command(t, 2, "job", "discard", "missing", "--loss-sha256", pin, "--confirm", pin, "--simulate")
}

func TestJobRevokeProjectReceipt(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	pin := strings.Repeat("a", 64)
	for _, action := range []string{"status", "collect", "cancel-turn", "reconcile", "discard"} {
		command(t, 2, "job", action, "missing", "--receipt", pin, "--simulate")
	}
	for _, flags := range [][]string{
		{}, {"--receipt", ""}, {"--receipt", pin[1:]}, {"--receipt", strings.ToUpper(pin)},
		{"--receipt", "sha256:" + pin}, {"--receipt", pin, "--receipt", pin},
		{"--loss-sha256", pin}, {"--receipt", pin, "--loss-sha256", pin},
	} {
		r := command(t, 2, append([]string{"job", "revoke-project", "missing", "--simulate"}, flags...)...)
		if len(r.Reasons) == 0 || r.Reasons[0].Code != "invalid_arguments" {
			t.Fatal(flags, r)
		}
	}
	var out, stderr bytes.Buffer
	if code := run([]string{"job", "revoke-project", "missing", "--simulate", "--receipt", pin, "--", "echo"}, &out, &stderr); code != 2 || !strings.Contains(stderr.String(), "Argumentos inválidos") {
		t.Fatal(code, out.String(), stderr.String())
	}
	r := command(t, 2, "job", "revoke-project", "missing", "--receipt", pin, "--simulate")
	if len(r.Reasons) == 0 || r.Reasons[0].Code != "not_found" {
		t.Fatal(r)
	}
}

func TestRunHelpSelectors(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	for _, args := range [][]string{{"run", "--help"}, {"run", "-h"}, {"run", "--pool", "linux-boxes", "--help"}} {
		var out, stderr bytes.Buffer
		if code := run(args, &out, &stderr); code != 0 || stderr.Len() != 0 {
			t.Fatal(args, code, stderr.String())
		}
		for _, flag := range []string{"--machine", "--pool", "--wait-ready", "--suite", "--reuse-only", "--on", "fleet pool receipt ID", "--machine NOME [--request-id ID]"} {
			if !strings.Contains(out.String(), flag) {
				t.Fatal(args, flag, out.String())
			}
		}
		if strings.Contains(out.String(), "protection repõe") {
			t.Fatal("unrelated help", out.String())
		}
	}
}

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

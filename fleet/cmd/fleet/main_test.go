package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"fleet/internal/fleet"
)

func command(t *testing.T, code int, args ...string) result {
	t.Helper()
	var out, stderr bytes.Buffer
	got := run(append(args, "--json"), &out, &stderr)
	var r result
	if got != code || stderr.Len() != 0 || json.Unmarshal(out.Bytes(), &r) != nil || r.Version != 1 || r.At.IsZero() {
		t.Fatalf("%v: code %d, out %q, err %q", args, got, out.String(), stderr.String())
	}
	return r
}

func TestSnapshotCLI(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("PATH", "")
	s, err := fleet.Replay("../../testdata/snapshot.json")
	if err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(t.TempDir(), "data.json")
	save := func() {
		b, err := json.Marshal(s)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(file, b, 0600); err != nil {
			t.Fatal(err)
		}
	}
	save()
	args := []string{"--snapshot", file}
	call := func(code int, cmd ...string) result {
		t.Helper()
		return command(t, code, append(args, cmd...)...)
	}
	if r := call(0, "list"); r.Source != "snapshot" || r.Status != "ok" {
		t.Fatal(r)
	}
	if r := call(2, "inspect", "phone"); r.Reasons[0].Code != "unknown_machine" {
		t.Fatal(r)
	}
	if r := call(3, "inspect", "macbook"); r.Next != "refresh" {
		t.Fatal(r)
	}
	if r := call(0, "route", "tests"); r.Status != "wait" || r.Reasons[0].Code != "stale_observation" {
		t.Fatal(r)
	}
	for name, o := range s.Observations {
		o.At = time.Now().UTC().Add(-5 * time.Second)
		s.Observations[name] = o
	}
	save()
	if r := call(0, "inspect", "macbook"); r.Data.(map[string]any)["ageSeconds"].(float64) < 5 {
		t.Fatal(r)
	}
	if r := call(0, "route", "tests", "--urgent"); r.Data.(map[string]any)["target"] != "macbook" || r.Reasons[0].Code != "slots" {
		t.Fatal(r)
	}
	if r := call(0, "--urgent", "route", "scheduled"); r.Data.(map[string]any)["target"] != nil || r.Next != "refresh" {
		t.Fatal(r)
	}
	for _, cmd := range [][]string{{"list"}, {"inspect", "macbook"}, {"route", "tests"}, {"route", "normal"}} {
		var out bytes.Buffer
		if code := run(append(args, cmd...), &out, &out); code != 0 || !strings.Contains(out.String(), "Simulação") {
			t.Fatal(cmd, out.String())
		}
	}
	o := s.Observations["macbook"]
	o.Matches = false
	s.Observations["macbook"] = o
	save()
	if r := call(3, "inspect", "macbook"); r.Reasons[0].Code != "identity_mismatch" || r.Data != nil {
		t.Fatal(r)
	}
	if r := call(0, "route", "ios"); r.Status != "wait" || r.Reasons[0].Code != "identity_mismatch" {
		t.Fatal(r)
	}
	s.Local = ""
	save()
	if r := call(3, "route", "normal"); r.Reasons[0].Code != "unknown_origin" {
		t.Fatal(r)
	}
}

func TestInvalidArgs(t *testing.T) {
	for _, args := range [][]string{{}, {"run"}, {"route", "wrong"}, {"inspect"}, {"list", "--urgent"}, {"list", "--snapshot"}, {"--snapshot", "--json", "list"}, {"list", "unexpected"}} {
		if r := command(t, 2, args...); r.Status != "error" {
			t.Fatal(r)
		}
	}
	command(t, 4, "list", "--snapshot", filepath.Join(t.TempDir(), "missing"))
}

func TestProbeFailureIsSanitized(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	s, err := fleet.Replay("../../testdata/snapshot.json")
	if err != nil {
		t.Fatal(err)
	}
	root := filepath.Join(home, ".agents", "fleet")
	if err = os.MkdirAll(root, 0700); err != nil {
		t.Fatal(err)
	}
	for f, v := range map[string]any{"machines.json": s.Machines, "devices.json": s.Devices} {
		b, err := json.Marshal(v)
		if err != nil {
			t.Fatal(err)
		}
		if err = os.WriteFile(filepath.Join(root, f), b, 0600); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("PATH", home)
	if err = os.WriteFile(filepath.Join(home, "python3"), []byte("#!/bin/sh\necho 'sensitive info' >&2\nexit 1\n"), 0700); err != nil {
		t.Fatal(err)
	}
	r := command(t, 3, "inspect", "macbook")
	if r.Reasons[0].Code != "unconfirmed" || r.Data != nil {
		t.Fatal(r)
	}
}

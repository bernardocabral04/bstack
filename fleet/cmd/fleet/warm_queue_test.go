package main

import (
	"bytes"
	"encoding/json"
	"testing"
)

func TestWarmQueueCLI(t *testing.T) {
	poolHome(t, `{"pools":{"cloud":{"members":[],"strategy":"capacity"}}}`)
	check := func(code int, id string, flags ...string) result {
		t.Helper()
		args := []string{"run", "--json", "--pool", "cloud", "--enqueue", "--simulate"}
		if id != "" {
			args = append(args, "--request-id", id)
		}
		args = append(args, flags...)
		args = append(args, "--", "git-roundtrip-v1")
		var out, stderr bytes.Buffer
		var r result
		if got := run(args, &out, &stderr); got != code || json.Unmarshal(out.Bytes(), &r) != nil {
			t.Fatal(args, got, out.String(), stderr.String())
		}
		return r
	}
	check(2, "")
	check(2, "ticket", "--wait", "-1")
	if check(0, "ticket", "--dry-run").Status != "planned" {
		t.Fatal("dry run")
	}
	command(t, 2, "job", "status", "ticket", "--simulate")
	for range 2 {
		r := check(3, "ticket")
		if r.Status != "queued" || r.Next != "job status ticket" {
			t.Fatal(r)
		}
	}
	command(t, 3, "job", "cancel-queued", "ticket", "--simulate")
	if check(3, "ticket").Status != "blocked" {
		t.Fatal("requeued cancellation")
	}
	check(3, "next")
	command(t, 3, "warm", "reconcile", "--simulate")
	command(t, 0, "daemon", "start", "--once", "--simulate")
	if r := command(t, 0, "job", "status", "next", "--simulate"); r.Status != "succeeded" {
		t.Fatal(r)
	}
}

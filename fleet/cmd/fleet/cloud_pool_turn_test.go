package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"fleet/internal/control"
	"fleet/internal/profile"
)

// The installed CLI path, from the private policy to the archive, with the
// real Codex adapter modules and a scripted page.
func TestCloudPoolTurnCLI(t *testing.T) {
	home := poolHome(t, `{"pools":{"cloud":{"members":[],"strategy":"capacity"}}}`)
	repo, err := filepath.Abs("../..")
	if err != nil {
		t.Fatal(err)
	}
	write := func(path, body string, mode os.FileMode) {
		t.Helper()
		if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(body), mode); err != nil {
			t.Fatal(err)
		}
	}
	script, err := os.ReadFile("../../internal/control/testdata/cloud_turn.py")
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(home, "provider")
	write(path, strings.Replace(string(script), "@REPO@", repo, 1), 0700)
	sha, err := control.AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(repo, "examples/pilot.yaml")
	pro, err := profile.Load(file, "openai-task")
	if err != nil {
		t.Fatal(err)
	}
	write(filepath.Join(home, ".config/fleet/openai.json"), `{"version":1,"operator":"Bernardo","defaultTarget":"dev","chromeMcp":"/usr/bin/true","targets":{"dev":{"environment":"fleet-dev","t3Path":"/usr/local/bin/t3","t3Version":"0.1.16","archiveTask":true,"firstTask":"git-roundtrip-v1"}}}`, 0600)
	policy := func(supports ...string) {
		t.Helper()
		raw, err := json.Marshal(map[string]any{
			"version": 1, "budgetCents": 0, "profiles": map[string]string{"openai-task": pro.Digest},
			"providers": map[string]any{"openai": map[string]any{"path": path, "sha256": sha, "mode": "automatic", "limit": 1, "costCents": 0, "supports": supports}},
			"cloudPool": map[string]any{"profile": "openai-task", "file": file, "provision": "openai", "commands": [][]string{{"git-roundtrip-v1"}}},
		})
		if err != nil {
			t.Fatal(err)
		}
		write(filepath.Join(home, ".config/fleet/policy.json"), string(raw), 0600)
	}
	call := func(code int, opts ...string) result {
		t.Helper()
		// command appends --json, which belongs before the separator here.
		var out, stderr strings.Builder
		args := append([]string{"run", "--pool", "cloud", "--request-id", "ticket", "--json"}, opts...)
		got := run(append(args, "--", "git-roundtrip-v1"), &out, &stderr)
		var r result
		if got != code || json.Unmarshal([]byte(out.String()), &r) != nil {
			t.Fatal(got, out.String(), stderr.String())
		}
		return r
	}

	policy("tool:git", "t3")
	if r := call(3); r.Status != "blocked" {
		t.Fatal(r)
	}
	policy("tool:git", "t3", "git-roundtrip-v1")
	if r := call(0, "--dry-run"); r.Status != "planned" || len(r.Data.(map[string]any)["obstacles"].([]any)) != 0 {
		t.Fatal(r)
	}
	if _, err := os.Stat(filepath.Join(home, "calls")); !os.IsNotExist(err) {
		t.Fatal("plan reached the adapter")
	}
	for range 2 {
		r := call(3)
		data, _ := r.Data.(map[string]any)
		job, ok := data["job"].(map[string]any)
		if !ok {
			t.Fatalf("missing job after adapter call: status=%q reasons=%v", r.Status, r.Reasons)
		}
		if r.Status != "cleanup_pending" || !strings.HasPrefix(r.Next, "operation get release-") || job["status"] != "succeeded" || job["reason"] != "task_verified" || job["exitCode"] != nil {
			t.Fatal(r)
		}
	}
	calls, err := os.ReadFile(filepath.Join(home, "calls"))
	if err != nil || strings.Join(strings.Fields(string(calls)), " ") != "preflight create bootstrap verify destroy" {
		t.Fatal(string(calls), err)
	}
	r := command(t, 0, "job", "status", "ticket")
	job, ok := r.Data.(map[string]any)
	receipt, _ := job["receiptId"].(string)
	if !ok || r.Status != "succeeded" || job["status"] != "succeeded" || job["reason"] != "task_verified" ||
		job["requestId"] != "ticket" || receipt == "" || job["job"] != nil || job["exitCode"] != nil {
		t.Fatal(r)
	}
}

func TestCancelTurnCLI(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	command(t, 2, "job", "cancel-turn", "missing", "--simulate")
	command(t, 2, "job", "cancel-turn", "--simulate")
	command(t, 2, "job", "cancel-turn", "bad/id", "--simulate")
}

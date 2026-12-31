package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

func TestCloudPoolLifecycle(t *testing.T) {
	home := poolHome(t, `{"pools":{"cloud":{"members":[],"strategy":"capacity"}}}`)
	check := func(code int, opts ...string) result {
		t.Helper()
		args := append([]string{"run", "--json", "--pool", "cloud", "--request-id", "ticket"}, opts...)
		args = append(args, "--", "bun", "test", "--json", "--pool", "not-a-flag")
		var out, stderr bytes.Buffer
		var r result
		got := run(args, &out, &stderr)
		if got != code || json.Unmarshal(out.Bytes(), &r) != nil || bytes.Contains(out.Bytes(), []byte("not-a-flag")) {
			t.Fatal(got, out.String(), stderr.String())
		}
		return r
	}
	check(3)
	check(2, "--simulate", "--on", "default")
	check(2, "--simulate", "--wait", "-1")
	check(2, "--simulate", "--pool", "cloud")
	check(2, "--simulate", "--reuse-only", "--enqueue")
	check(2, "--simulate", "--reuse-only", "--reuse-only")
	if r := check(0, "--simulate", "--dry-run", "--reuse-only"); r.Status != "planned" || r.Data.(map[string]any)["obstacles"].([]any)[0] != "ready_capacity_required" {
		t.Fatal(r)
	}
	check(3, "--simulate", "--reuse-only")
	if check(0, "--dry-run", "--simulate").Status != "planned" {
		t.Fatal("no plan")
	}
	if _, err := os.Stat(filepath.Join(home, ".local/state/fleet/simulation")); !os.IsNotExist(err) {
		t.Fatal("dry run wrote state")
	}
	for range 2 {
		r := check(0, "--simulate", "--wait", "5")
		if r.Status != "succeeded" || r.Data.(map[string]any)["cleanup"].(map[string]any)["status"] != "completed" {
			t.Fatal(r)
		}
	}
	s := command(t, 0, "status", "--simulate").Data.(map[string]any)
	if len(s["jobs"].(map[string]any)) != 1 || len(s["operations"].(map[string]any)) != 0 || len(s["machines"].(map[string]any)) != 0 {
		t.Fatal(s)
	}
}

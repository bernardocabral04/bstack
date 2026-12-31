package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestMeshReadyCLI(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	r := command(t, 3, "mesh", "ready", "--expect", "4")
	if r.Status != "blocked" || r.Command != "mesh ready" || len(r.Reasons) == 0 || r.Data.(map[string]any)["ready"] != false {
		t.Fatal(r)
	}
	command(t, 2, "mesh", "ready", "--expect", "1")
	command(t, 2, "mesh", "ready", "--expect", "invalid")
	command(t, 2, "mesh", "status", "--expect", "4")
	command(t, 2, "mesh", "ready", "--enqueue")
}

func TestCloudDoctorCLI(t *testing.T) {
	checkBasis := func(r result, basis string) {
		t.Helper()
		if r.Capacity == nil || r.Capacity.Basis != basis || r.Capacity.ProviderVerified {
			t.Fatal("local selection or reuse claimed a verified provider")
		}
	}
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	command(t, 0, "doctor")
	r := command(t, 3, "doctor", "cloud")
	checkBasis(r, "local_policy")
	if r.Status != "blocked" || r.Command != "doctor cloud" || len(r.Reasons) != 1 || r.Reasons[0].Code != "no_eligible_provider" {
		t.Fatal(r)
	}
	if reuse := r.Data.(map[string]any)["reuse"].(map[string]any); reuse["state"] != "not_configured" || reuse["slots"] != float64(0) {
		t.Fatal(reuse)
	}
	if _, err := os.Stat(filepath.Join(home, ".local")); !os.IsNotExist(err) {
		t.Fatal("state created", err)
	}
	command(t, 2, "doctor", "cloud", "--profile", "missing")
	command(t, 2, "doctor", "cloud", "--enqueue")
	command(t, 2, "doctor", "cloud", "--managed")
	command(t, 2, "doctor", "--file", "unused")
	r = command(t, 0, "doctor", "cloud", "--simulate", "--file", "../../examples/pilot.yaml", "--profile", "openai-task")
	checkBasis(r, "simulation")
	data := r.Data.(map[string]any)
	if r.Status != "planned" || r.Source != "simulation" || data["selected"] != "anthropic" || data["profile"] != "openai-task" {
		t.Fatal(r)
	}
	var out, stderr bytes.Buffer
	if code := run([]string{"doctor", "cloud"}, &out, &stderr); code != 3 || stderr.Len() != 0 || !strings.Contains(out.String(), "server_turn_scoped") || strings.Contains(out.String(), home) {
		t.Fatal(code, out.String(), stderr.String())
	}
}

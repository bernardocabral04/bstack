package main

import (
	"os"
	"path/filepath"
	"testing"

	"fleet/internal/control"
)

func TestRevisionNextAction(t *testing.T) {
	op := &control.Operation{Status: "uncertain", Stage: "verify", Pending: &control.Call{Action: "verify"}}
	op.ID = "trial"
	if operationNext(op, false) != "operation get trial" {
		t.Fatal("changed old verify")
	}
	op.Task = &control.RevisionCheck{}
	for _, reason := range []string{"internal_error", "result_not_visible", "terminal_unconfirmed"} {
		op.Reason = reason
		if got := operationNext(op, false); got != "operation resume trial" {
			t.Fatal(reason, got)
		}
	}
	for _, reason := range []string{"identity_mismatch", "duplicate_environment", "duplicate_identity", "missing_identity"} {
		op.Reason = reason
		if got := operationNext(op, false); got != "operation get trial" {
			t.Fatal(reason, got)
		}
	}
	op.Pending = nil
	op.Reason = "internal_error"
	if got := operationNext(op, false); got != "operation get trial" {
		t.Fatal(got)
	}
}

func TestTurnWaitNextAction(t *testing.T) {
	op := &control.Operation{Stage: "bootstrap", Pending: &control.Call{Action: "bootstrap"}}
	op.ID = "trial"
	for _, status := range []string{"running", "uncertain"} {
		op.Status = status
		if got := operationNext(op, false); got != "operation get trial" {
			t.Fatal("offered an unapproved wait", got)
		}
		if got := operationNext(op, true); got != "operation resume trial" {
			t.Fatal("lost the original request", got)
		}
	}
}

func TestIdentityConflictCannotOfferResume(t *testing.T) {
	for _, action := range []string{"create", "adopt", "verify"} {
		op := &control.Operation{Status: "uncertain", Stage: action, Pending: &control.Call{Action: action}}
		op.ID = "trial"
		for _, reason := range []string{"identity_mismatch", "duplicate_environment", "duplicate_identity", "missing_identity"} {
			op.Reason = reason
			for _, wait := range []bool{false, true} {
				if got := operationNext(op, wait); got != "operation get trial" {
					t.Errorf("action %q reason %q wait %t: %q", action, reason, wait, got)
				}
			}
		}
		op.Reason = "lookup_inconclusive"
		if action != "verify" && operationNext(op, false) != "operation resume trial" {
			t.Errorf("%s lost its lookup", action)
		}
	}
}

func TestNextActionRequiresOriginalWorkload(t *testing.T) {
	op := &control.Operation{Status: "blocked", Reason: "workload_mode_required"}
	op.ID = "trial"
	if got := operationNext(op, false); got != "operation get trial" {
		t.Fatal(got)
	}
	op.Workload = "compute"
	if got := operationNext(op, false); got != "operation resume trial" {
		t.Fatal(got)
	}
	op.Status, op.Reason = "uncertain", "manual_reconciliation_required"
	op.Pending = &control.Call{Action: "create"}
	if got := operationNext(op, false); got != "operation get trial" {
		t.Fatal(got)
	}
}

func TestControlCLI(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	if r := command(t, 0, "create", "auto", "--dry-run"); r.Status != "planned" || r.Data.(map[string]any)["provider"] != "auto" {
		t.Fatal(r)
	}
	if _, err := os.Stat(filepath.Join(home, ".local")); !os.IsNotExist(err) {
		t.Fatal("plan wrote state")
	}
	command(t, 2, "create", "anthropic")
	command(t, 2, "create", "anthropic", "--fault", "auth", "--dry-run")
	command(t, 2, "add", "ssh", "-V", "--name", "x", "--simulate")
	command(t, 2, "create", "openai", "--simulate", "--name", "a", "--name", "b")
	command(t, 2, "create", "anthropic", "--simulate", "--dry-run", "--enqueue")
	command(t, 3, "discover", "local", "--name", "trial")
	command(t, 3, "create", "anthropic", "--request-id", "missing-policy")
	cmd := []string{"create", "auto", "--simulate", "--name", "trial", "--request-id", "r", "--fault", "lost-reply"}
	if r := command(t, 5, cmd...); r.Source != "simulation" || r.Status != "uncertain" {
		t.Fatal(r)
	}
	command(t, 0, "operation", "resume", "r", "--simulate")
	command(t, 0, cmd...)
	command(t, 2, "inspect", "trial", "--managed")
	command(t, 0, "inspect", "trial", "--managed", "--simulate")
	command(t, 2, "destroy", "trial", "--simulate")
	command(t, 0, "destroy", "trial", "--generation", "1", "--simulate")
	command(t, 3, "create", "anthropic", "--simulate", "--name", "new", "--enqueue")
	command(t, 0, "daemon", "start", "--once", "--simulate")
	command(t, 0, "inspect", "new", "--simulate")
}

func TestManagerCommands(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	command(t, 3, "daemon", "watch", "--once")
	dir := filepath.Join(home, ".config", "fleet")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	policy := filepath.Join(dir, "policy.json")
	if err := os.WriteFile(policy, []byte(`{"version":1,"manager":{"id":"test","failoverSeconds":3}}`), 0600); err != nil {
		t.Fatal(err)
	}
	if res := command(t, 3, "create", "anthropic", "--name", "test", "--request-id", "trial"); res.Status != "queued" || res.Next != "operation get trial" {
		t.Fatal(res)
	}
	command(t, 0, "daemon", "start", "--once")
	data := command(t, 0, "daemon", "status").Data.(map[string]any)
	if data["epoch"] != float64(1) || data["active"] != false || data["id"] != "test" || data["role"] != "" || data["writer"] != nil {
		t.Fatal(data)
	}
	if res := command(t, 3, "operation", "get", "trial"); res.Status != "blocked" {
		t.Fatal(res)
	}
	if err := os.Remove(policy); err != nil {
		t.Fatal(err)
	}
	command(t, 3, "daemon", "start", "--once")
	command(t, 3, "status")
}

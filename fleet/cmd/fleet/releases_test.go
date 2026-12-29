package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"fleet/internal/control"
)

func TestReleaseReviewCLI(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	if r := command(t, 0, "operation", "releases"); r.Command != "operation releases" || r.Data.(map[string]any)["cleanupPending"] != float64(0) {
		t.Fatal(r)
	}
	if _, err = os.Stat(filepath.Join(home, ".local")); !os.IsNotExist(err) {
		t.Fatal("read created local state")
	}
	command(t, 2, "operation", "releases", "--confirm", strings.Repeat("a", 64))
	command(t, 2, "operation", "reconcile-release")
	command(t, 2, "operation", "reconcile-release", "--confirm", "not-a-digest")
	command(t, 0, "create", "openai", "--simulate", "--name", "test", "--request-id", "new")
	e, err := control.Home(true)
	if err != nil {
		t.Fatal(err)
	}
	e.Invoke = func(_ context.Context, c control.Call) control.Reply {
		if c.Action != "destroy" {
			t.Fatal(c)
		}
		return control.Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
	}
	if _, err = e.Submit(context.Background(), control.Request{Action: "destroy", ID: "archive", Name: "test", Generation: 1}, false); err != nil {
		t.Fatal(err)
	}
	r := command(t, 5, "operation", "releases", "--simulate")
	item := r.Data.(map[string]any)["cases"].([]any)[0].(map[string]any)
	if item["blocker"] != "release_proof_missing" || r.Status != "cleanup_pending" ||
		len(item["journalRef"].(string)) != 64 || item["journalRef"] == item["ref"] {
		t.Fatal(item)
	}
	totals := r.Data.(map[string]any)
	if item["state"] != "archived_unverified" || totals["archivedUnverified"] != float64(1) || totals["cleanupActive"] != float64(0) || totals["cleanupPending"] != float64(1) {
		t.Fatal(totals)
	}
	for _, args := range [][]string{{"status", "--simulate"}, {"list", "--managed", "--simulate"}, {"inspect", "test", "--managed", "--simulate"}} {
		view := command(t, 0, args...).Data.(map[string]any)
		if args[0] == "status" {
			view = view["machines"].(map[string]any)
		}
		if args[0] != "inspect" {
			view = view["test"].(map[string]any)
		}
		if view["phase"] != "cleanup_pending" || view["reason"] != "archived" || view["releaseState"] != item["state"] || view["releaseBlocker"] != item["blocker"] {
			t.Fatal(args, view)
		}
	}
	command(t, 2, "operation", "reconcile-release", "--confirm", item["journalRef"].(string), "--simulate")
	command(t, 2, "operation", "reconcile-release", "--confirm", item["retirementRef"].(string), "--simulate")
	r = command(t, 5, "operation", "reconcile-release", "--confirm", item["ref"].(string), "--simulate")
	if r.Next != "operation releases" || r.Data.(map[string]any)["released"] != false {
		t.Fatal(r)
	}
	snapshot, err := e.Read()
	if err != nil {
		t.Fatal(err)
	}
	command(t, 0, "operation", "confirm-release", "archive", "--generation", "1", "--external-id",
		snapshot.Machines["test"].ExternalID, "--simulate")
	r = command(t, 0, "operation", "releases", "--simulate")
	settled := r.Data.(map[string]any)["settled"].([]any)
	if len(settled) != 1 {
		t.Fatal(r)
	}
	entry := settled[0].(map[string]any)
	if entry["retirementRef"] != item["retirementRef"] || entry["reason"] != "operator_confirmed_release" ||
		entry["billedCents"] != nil || entry["recordedAt"] == nil {
		t.Fatal(r)
	}
}

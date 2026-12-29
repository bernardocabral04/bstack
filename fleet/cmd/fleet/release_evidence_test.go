package main

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"fleet/internal/control"
)

func TestReleaseEvidenceCLI(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	const id = "12345678-1234-1234-1234-123456789abc"
	e, err := control.Home(true)
	if err != nil {
		t.Fatal(err)
	}
	e.Invoke = func(_ context.Context, c control.Call) control.Reply {
		r := control.Reply{Version: 1, Status: "ok", Verified: true, ExternalID: id, EnvironmentID: "test-env", BootID: "boot"}
		if c.Action == "destroy" {
			r.Reason = "archived"
		}
		return r
	}
	for _, req := range []control.Request{
		{Action: "create", ID: "new", Provider: "openai", Name: "temp"},
		{Action: "destroy", ID: "retire", Name: "temp", Generation: 1},
	} {
		if _, err := e.Submit(context.Background(), req, false); err != nil {
			t.Fatal(err)
		}
	}
	report, err := e.Releases()
	if err != nil || report.Pending != 1 {
		t.Fatal(report, err)
	}
	item := report.Cases[0]
	restore := os.Stdin
	t.Cleanup(func() { os.Stdin = restore })
	claim := map[string]any{"version": 1, "retirementRef": item.RetirementRef, "journalRef": item.JournalRef, "provider": "openai", "generation": 1,
		"kind": "released", "statement": id + " resources released", "releasedAt": time.Now().UTC()}
	invoke := func(code int, confirm string) result {
		in, w, err := os.Pipe()
		if err != nil {
			t.Fatal(err)
		}
		defer in.Close()
		if err = json.NewEncoder(w).Encode(claim); err != nil {
			t.Fatal(err)
		}
		if err = w.Close(); err != nil {
			t.Fatal(err)
		}
		os.Stdin = in
		defer func() { os.Stdin = restore }()
		args := []string{"operation", "record-evidence", "--stdin", "--simulate"}
		if confirm != "" {
			args = append(args, "--confirm", confirm)
		}
		r := command(t, code, args...)
		raw, _ := json.Marshal(r)
		if strings.Contains(string(raw), id) || strings.Contains(string(raw), "resources released") {
			t.Fatal("private statement leaked")
		}
		return r
	}
	command(t, 2, "operation", "record-evidence", "--simulate")
	command(t, 2, "operation", "record-evidence", "--stdin", "--dry-run", "--simulate")
	invoke(2, item.RetirementRef)
	for _, kind := range []string{"released", "final_bill"} {
		if kind == "final_bill" {
			delete(claim, "releasedAt")
			claim["kind"], claim["currency"], claim["billedCents"], claim["statement"] = kind, "USD", 0, id+" final USD 0.00"
		}
		p := invoke(0, "")
		if p.Status != "planned" || p.Source != "simulation" || p.Command != "operation record-evidence" {
			t.Fatal(p)
		}
		digest := p.Data.(map[string]any)["confirmation"].(string)
		for range 2 {
			w := invoke(0, digest)
			if w.Status != "ok" || w.Data.(map[string]any)["recordedAt"] == nil {
				t.Fatal(w)
			}
		}
	}
	r := command(t, 0, "operation", "releases", "--simulate")
	item2 := r.Data.(map[string]any)["settled"].([]any)[0].(map[string]any)
	if item2["billedCents"] != float64(0) || item2["currency"] != "USD" || item2["reason"] != "operator_confirmed_release" || item2["retirementRef"] != item.RetirementRef {
		t.Fatal(r)
	}
}

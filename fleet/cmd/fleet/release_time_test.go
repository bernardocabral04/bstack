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

func TestReleaseBeforeRetirementCLI(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	e, err := control.Home(true)
	if err != nil {
		t.Fatal(err)
	}
	const id, other = "12345678-1234-1234-1234-123456789abc", "87654321-4321-4321-4321-cba987654321"
	e.Invoke = func(_ context.Context, c control.Call) control.Reply {
		r := control.Reply{Version: 1, Status: "ok", Verified: true, ExternalID: id, EnvironmentID: "test-env", BootID: "boot"}
		if c.Action == "destroy" {
			r.Reason = "archived"
		}
		return r
	}
	early := time.Now().UTC().Add(-time.Hour)
	for _, req := range []control.Request{
		{Action: "create", ID: "new", Provider: "openai", Name: "temp"},
		{Action: "destroy", ID: "retire", Name: "temp", Generation: 1},
	} {
		if _, err := e.Submit(context.Background(), req, false); err != nil {
			t.Fatal(err)
		}
	}
	report, err := e.Releases()
	if err != nil || report.Pending != 1 || !report.Cases[0].HasEnvironment {
		t.Fatal(report, err)
	}
	item := report.Cases[0]
	stored := func() string {
		s, err := e.Read()
		if err != nil {
			t.Fatal(err)
		}
		raw, err := json.Marshal(s)
		if err != nil {
			t.Fatal(err)
		}
		return string(raw)
	}
	before := stored()
	restore := os.Stdin
	t.Cleanup(func() { os.Stdin = restore })
	for _, want := range []struct {
		native  string
		at      time.Time
		confirm string
		code    int
		reason  string
	}{
		{id, early, "", 3, "release_before_retirement"},
		{id, early, item.RetirementRef, 2, "request_conflict"},
		{other, early, "", 2, "request_conflict"},
		{id, time.Now().UTC().Add(time.Hour), "", 2, "request_conflict"},
		{id, time.Now().UTC(), "", 0, ""},
	} {
		in, w, err := os.Pipe()
		if err != nil {
			t.Fatal(err)
		}
		if err = json.NewEncoder(w).Encode(map[string]any{"version": 1, "retirementRef": item.RetirementRef, "journalRef": item.JournalRef,
			"provider": "openai", "generation": 1, "kind": "released", "statement": want.native + " synthetic document", "releasedAt": want.at}); err != nil {
			t.Fatal(err)
		}
		if err = w.Close(); err != nil {
			t.Fatal(err)
		}
		os.Stdin = in
		args := []string{"operation", "record-evidence", "--stdin", "--simulate"}
		if want.confirm != "" {
			args = append(args, "--confirm", want.confirm)
		}
		r := command(t, want.code, args...)
		in.Close()
		if stored() != before {
			t.Fatal("changed on ", want.reason)
		}
		if want.code == 0 {
			if r.Status != "planned" {
				t.Fatal(r)
			}
			continue
		}
		if r.Status != "error" || r.Data != nil || len(r.Reasons) != 1 || r.Reasons[0].Code != want.reason {
			t.Fatal(want.reason, r)
		}
		raw, err := json.Marshal(r)
		if err != nil {
			t.Fatal(err)
		}
		for _, private := range []string{id, other, "synthetic document", "temp", item.JournalRef, item.RetirementRef, early.Format(time.RFC3339Nano)} {
			if strings.Contains(string(raw), private) {
				t.Fatal("refusal exposes ", private)
			}
		}
	}
}

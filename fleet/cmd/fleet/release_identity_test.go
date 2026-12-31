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

func TestReleaseIdentityCLI(t *testing.T) {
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
		switch c.Action {
		case "bootstrap":
			return control.Reply{Version: 1, Status: "blocked", Reason: "unsupported"}
		case "destroy":
			return control.Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: id}
		}
		return control.Reply{Version: 1, Status: "ok", ExternalID: id}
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
	if err != nil || report.Pending != 1 || report.Cases[0].HasEnvironment || report.Cases[0].RequestRef == "" {
		t.Fatal(report, err)
	}
	item := report.Cases[0]
	restore := os.Stdin
	t.Cleanup(func() { os.Stdin = restore })
	for _, want := range []struct {
		native, kind string
		code         int
		reason       string
	}{
		{id, "released", 3, "identity_incomplete"}, {other, "released", 2, "request_conflict"},
		{id, "final_bill", 3, "identity_incomplete"}, {other, "final_bill", 2, "request_conflict"},
	} {
		claim := map[string]any{"version": 1, "retirementRef": item.RetirementRef, "journalRef": item.JournalRef,
			"provider": "openai", "generation": 1, "kind": want.kind, "statement": want.native + " synthetic document"}
		if want.kind == "released" {
			claim["releasedAt"] = time.Now().UTC()
		} else {
			claim["billedCents"], claim["currency"] = 0, "EUR"
		}
		in, w, err := os.Pipe()
		if err != nil {
			t.Fatal(err)
		}
		if err = json.NewEncoder(w).Encode(claim); err != nil {
			t.Fatal(err)
		}
		w.Close()
		os.Stdin = in
		r := command(t, want.code, "operation", "record-evidence", "--stdin", "--simulate")
		in.Close()
		if r.Data != nil || len(r.Reasons) != 1 || r.Reasons[0].Code != want.reason {
			t.Fatal(want, r)
		}
		raw, err := json.Marshal(r)
		if err != nil {
			t.Fatal(err)
		}
		for _, private := range []string{id, other, "synthetic document", "temp", item.JournalRef, item.RetirementRef} {
			if strings.Contains(string(raw), private) {
				t.Fatal("refusal exposes ", private)
			}
		}
	}
}

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"fleet/internal/control"
	"fleet/internal/store"
)

func TestReleaseAuditCLI(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	const id = "12345678-1234-1234-1234-123456789abc"

	r := command(t, 5, "operation", "release-audit")
	if r.Command != "operation release-audit" || r.Status != "unconfirmed" || len(r.Reasons) != 1 || r.Reasons[0].Code != "no_cases" {
		t.Fatal(r)
	}
	if _, err = os.Stat(filepath.Join(home, ".local")); !os.IsNotExist(err) {
		t.Fatal("read created local state")
	}
	command(t, 2, "operation", "release-audit", "--confirm", strings.Repeat("a", 64))
	command(t, 2, "operation", "release-audit", "extra")
	var out, stderr bytes.Buffer
	if code := run([]string{"operation", "release-audit"}, &out, &stderr); code != 2 || out.Len() != 0 {
		t.Fatal(code, out.String())
	}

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
	// The same archive in a real manager of this temporary home.
	s, err := e.Read()
	if err != nil {
		t.Fatal(err)
	}
	s.Simulated = false
	raw, err := json.Marshal(s)
	if err != nil {
		t.Fatal(err)
	}
	live, err := control.Home(false)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.MkdirAll(filepath.Dir(filepath.Dir(live.Path)), 0700); err != nil {
		t.Fatal(err)
	}
	if err = store.Update(live.Path, func([]byte) ([]byte, error) { return raw, nil }); err != nil {
		t.Fatal(err)
	}

	for _, mode := range []struct {
		engine *control.Engine
		args   []string
		code   int
	}{{e, []string{"--simulate"}, 5}, {live, nil, 0}} {
		audit := func(code int) map[string]any {
			t.Helper()
			r := command(t, code, append([]string{"operation", "release-audit"}, mode.args...)...)
			data := r.Data.(map[string]any)
			simulated := len(mode.args) > 0
			if data["simulated"] != simulated || (r.Source == "simulation") != simulated || data["complete"] != (code == 0) || (r.Status == "ok") != (code == 0) {
				t.Fatal(r)
			}
			raw, _ := json.Marshal(r)
			for _, private := range []string{id, "test-env", `"temp"`, `"retire"`, "final USD"} {
				if strings.Contains(string(raw), private) {
					t.Fatal("private data leaked")
				}
			}
			return data["cases"].([]any)[0].(map[string]any)
		}
		item := audit(5)
		if item["releaseOrigin"] != "pending" || item["billedCents"] != nil {
			t.Fatal(item)
		}
		record := func(claim map[string]any) {
			t.Helper()
			claim["version"], claim["provider"], claim["generation"] = 1, "openai", 1
			claim["retirementRef"], claim["journalRef"] = item["retirementRef"], item["journalRef"]
			raw, _ := json.Marshal(claim)
			preview, err := mode.engine.RecordEvidence(bytes.NewReader(raw), "")
			if err == nil {
				_, err = mode.engine.RecordEvidence(bytes.NewReader(raw), preview.Confirmation)
			}
			if err != nil {
				t.Fatal(err)
			}
		}
		record(map[string]any{"kind": "released", "statement": id + " resources released", "releasedAt": time.Now().UTC()})
		// The release report answers 0 without a bill. The audit does not.
		command(t, 0, append([]string{"operation", "releases"}, mode.args...)...)
		if item = audit(5); item["releaseOrigin"] != "operator_document" || item["billedCents"] != nil {
			t.Fatal(item)
		}
		record(map[string]any{"kind": "final_bill", "statement": id + " final USD 0.19", "billedCents": 19, "currency": "USD"})
		if item = audit(mode.code); item["billedCents"] != float64(19) || item["currency"] != "USD" || item["billRecordedAt"] == nil {
			t.Fatal(item)
		}
	}
}

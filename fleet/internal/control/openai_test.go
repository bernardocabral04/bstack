package control

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"testing"
)

func TestOpenAIRecovery(t *testing.T) {
	e := lab(t)
	r := create("trial")
	r.Provider, r.File, r.Profile = "openai", "../../examples/pilot.yaml", "openai-task"
	submit(t, e, r, "completed")
	if err := e.update(func(s *State) error {
		m := s.Machines["trial"]
		s.Simulated = false
		m.Phase, m.BootID = "task_verified", "original"
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	e.Simulated = false
	m := state(t, e).Machines["trial"]
	path := filepath.Join(filepath.Dir(e.Path), "driver")
	if err := os.WriteFile(path, []byte("fake"), 0700); err != nil {
		t.Fatal(err)
	}
	d := e.Policy.Providers["openai"]
	d.Path = path
	d.SHA, _ = AdapterDigest(path)
	d.Supports = []string{"tool:git", "t3"}
	e.Policy.Providers["openai"] = d
	e.Policy.Profiles = map[string]string{m.Profile.Name: m.Profile.Digest}
	req := Request{Action: "recover", ID: "test", Name: m.Name}
	if _, err := e.Preview(req); !errors.Is(err, ErrInput) {
		t.Fatal(err)
	}
	req.Generation = 1
	if plan, err := e.Preview(req); err != nil || !slices.Contains(plan.Obstacles, "unsupported:recover") {
		t.Fatal(err, plan)
	}
	d.Supports = append(d.Supports, "recover")
	e.Policy.Providers["openai"] = d
	var calls []string
	e.Invoke = func(_ context.Context, c Call) Reply {
		calls = append(calls, c.Action)
		if c.Action == "recover" {
			return problem("uncertain", "lost_reply")
		}
		return Reply{Version: 1, Status: "ok", Reason: "restarted", ExternalID: c.ExternalID, EnvironmentID: c.EnvironmentID, BootID: "original", Verified: c.Action == "verify"}
	}
	submit(t, e, req, "uncertain")
	if o, err := e.Resume(ctx, req.ID); err != nil || o.Status != "completed" {
		t.Fatal(err, o)
	}
	submit(t, e, req, "completed")
	if !slices.Equal(calls, []string{"recover", "check_recovery", "verify"}) || state(t, e).Machines["trial"].Phase != "task_verified" {
		t.Fatal(calls)
	}
	e.Invoke = func(_ context.Context, c Call) Reply {
		return Reply{Version: 1, Status: "ok", Reason: "restarted", ExternalID: c.ExternalID, EnvironmentID: c.EnvironmentID, BootID: "other"}
	}
	req.ID = "drift"
	submit(t, e, req, "uncertain")
	if m := state(t, e).Machines["trial"]; m.Phase != "quarantined" || m.BootID != "original" {
		t.Fatal(m)
	}
	if _, err := e.Preview(req); !errors.Is(err, ErrInput) {
		t.Fatal(err)
	}
}

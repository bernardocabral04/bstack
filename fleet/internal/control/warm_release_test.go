package control

import (
	"context"
	"errors"
	"testing"
	"time"
)

// warmArchive leaves one retired machine whose release nobody confirmed.
func warmArchive(t *testing.T) (e *Engine, now *time.Time, answer *func(Call) Reply, id string) {
	t.Helper()
	e, now = warmLab(t)
	e.Policy.Warm.MinReady, e.Policy.Warm.MaxMachines = 1, 1
	d := e.Policy.Providers["anthropic"]
	d.Supports = []string{"*", releaseProof}
	e.Policy.Providers["anthropic"] = d
	answer = new(func(Call) Reply)
	e.Invoke = func(_ context.Context, c Call) Reply {
		switch c.Action {
		case "destroy":
			return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
		case "check_release":
			return (*answer)(c)
		}
		return e.simulate(c)
	}
	fill(t, e)
	*now = now.Add(2 * time.Hour)
	r := warm(t, e)
	warmHas(t, r, "retire", "cleanup_pending")
	return e, now, answer, r.Action.ID
}
func gone(c Call) Reply {
	return Reply{Version: 1, Status: "ok", Reason: "released", Verified: true, ExternalID: c.ExternalID, EnvironmentID: c.EnvironmentID}
}

func TestWarmReleaseNeedsProof(t *testing.T) {
	e, now, answer, id := warmArchive(t)
	for name, change := range map[string]func(*Reply){
		"archived":          func(r *Reply) { r.Reason = "archived" },
		"no reason":         func(r *Reply) { r.Reason = "" },
		"unverified":        func(r *Reply) { r.Verified = false },
		"missing":           func(r *Reply) { r.Status, r.Reason = "failed", "not_found" },
		"blocked":           func(r *Reply) { r.Status = "blocked" },
		"silence":           func(r *Reply) { *r = Reply{} },
		"lost":              func(r *Reply) { *r = problem("uncertain", "invalid_receipt") },
		"other session":     func(r *Reply) { r.ExternalID = "sim-other" },
		"no session":        func(r *Reply) { r.ExternalID = "" },
		"other environment": func(r *Reply) { r.EnvironmentID = "env-other" },
		"other boot":        func(r *Reply) { r.BootID = "boot-other" },
	} {
		*answer = func(c Call) Reply { r := gone(c); change(&r); return r }
		*now = now.Add(time.Hour)
		r := warm(t, e)
		warmHas(t, r, "release", "cleanup_pending", "max_machines")
		if r.Action.ID != id || r.Action.Status != "blocked" || r.Action.Reason != "release_unconfirmed" || r.Cleanup != 1 || r.Occupied != 1 {
			t.Fatal(name, r, r.Action)
		}
	}
	// Repeated checks do not grow the record.
	if o := state(t, e).Operations[id]; o.Reason != "archived" || o.Events[len(o.Events)-1].Reason != "release_unconfirmed" || o.Events[len(o.Events)-2].Reason == "release_unconfirmed" {
		t.Fatal(o.Events)
	}
	*answer = gone
	*now = now.Add(time.Hour)
	r := warm(t, e)
	warmHas(t, r, "release")
	if r.Action.Status != "completed" || r.Action.Reason != "provider_confirmed_release" || r.Occupied != 0 {
		t.Fatal(r, r.Action)
	}
	warmHas(t, warm(t, e), "create")
}

func TestWarmReleaseSchedule(t *testing.T) {
	e, now, answer, id := warmArchive(t)
	asked := 0
	*answer = func(Call) Reply { asked++; return problem("blocked", "archived") }
	start := *now
	for now.Sub(start) < 6*time.Hour {
		warm(t, e)
		*now = now.Add(5 * time.Minute)
	}
	// At 0, 5, 10, 20, 40, 80, 140, 200, 260 and 320 minutes.
	if asked != 10 {
		t.Fatal(asked)
	}
	// Without the declared capability nobody asks and the operator decides.
	d := e.Policy.Providers["anthropic"]
	d.Supports = []string{"*"}
	e.Policy.Providers["anthropic"] = d
	*now = now.Add(2 * time.Hour)
	warmHas(t, warm(t, e), "", "cleanup_pending")
	m := state(t, e).Machines[state(t, e).Operations[id].Name]
	if o, err := e.ConfirmRelease(id, m.ExternalID, m.Generation); err != nil || o.Reason != "operator_confirmed_release" || asked != 10 {
		t.Fatal(o, err)
	}
}

// The answer may arrive after the operator settled the same retirement.
func TestWarmReleaseRace(t *testing.T) {
	e, _, answer, id := warmArchive(t)
	*answer = func(c Call) Reply {
		if _, err := e.ConfirmRelease(id, c.ExternalID, c.Generation); err != nil {
			t.Error(err)
		}
		return gone(c)
	}
	r := warm(t, e)
	warmHas(t, r, "release", "state_changed")
	if o := state(t, e).Operations[id]; o.Reason != "operator_confirmed_release" || r.Occupied != 0 {
		t.Fatal(o)
	}
}

// A client never asks, and a scheduler that lost its grant cannot record.
func TestWarmReleaseManager(t *testing.T) {
	e, _, answer, id := warmArchive(t)
	e.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3}
	primary := elected(t, e, nil)
	*answer = func(Call) Reply { t.Error("asked by a client"); return Reply{} }
	warmHas(t, warm(t, e), "", "cleanup_pending")
	*answer = func(c Call) Reply { elected(t, e, state(t, e)); return gone(c) }
	if _, err := primary.Warm(ctx, true); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	if s := state(t, e); s.Operations[id].Status != "blocked" || len(s.Machines) != 1 {
		t.Fatal(s.Operations[id])
	}
}

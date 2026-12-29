package control

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"fleet/internal/profile"
)

// warmLab has a settable clock and room for one machine above the target.
func warmLab(t *testing.T) (*Engine, *time.Time) {
	t.Helper()
	e := lab(t)
	file, err := filepath.Abs("../../examples/pilot.yaml")
	if err != nil {
		t.Fatal(err)
	}
	now := time.Unix(1600000000, 0)
	e.Now = func() time.Time { return now }
	e.Policy.Warm = &WarmPolicy{Profile: "pilot", File: file, Provider: "anthropic", MinReady: 2, MaxMachines: 3, MaxAgeSeconds: 7200, RetireBeforeSeconds: 900, IdleSeconds: 1800}
	return e, &now
}
func warm(t *testing.T, e *Engine) WarmReport {
	t.Helper()
	r, err := e.Warm(ctx, true)
	if err != nil {
		t.Fatal(err)
	}
	return r
}
func fill(t *testing.T, e *Engine) {
	t.Helper()
	for range e.Policy.Warm.MinReady {
		if r := warm(t, e); r.Action == nil || r.Action.Kind != "create" || r.Action.Status != "completed" {
			t.Fatalf("%+v %+v", r, r.Action)
		}
	}
}
func warmHas(t *testing.T, r WarmReport, kind string, blockers ...string) {
	t.Helper()
	got := ""
	if r.Action != nil {
		got = r.Action.Kind
	}
	if got != kind {
		t.Fatalf("action %q, want %q: %+v", got, kind, r)
	}
	for _, b := range blockers {
		if !slices.Contains(r.Blockers, b) {
			t.Fatalf("missing %s: %v", b, r.Blockers)
		}
	}
}

func TestWarmPolicyValid(t *testing.T) {
	good := WarmPolicy{Profile: "default", Provider: "anthropic", MinReady: 5, MaxMachines: 6, MaxAgeSeconds: 7200, RetireBeforeSeconds: 900, IdleSeconds: 1800}
	if !good.Valid() || (*WarmPolicy)(nil).Valid() {
		t.Fatal("valid")
	}
	for i, change := range []func(*WarmPolicy){
		func(p *WarmPolicy) { p.Provider = "openai" },
		func(p *WarmPolicy) { p.Provider = "auto" },
		func(p *WarmPolicy) { p.Provider = "" },
		func(p *WarmPolicy) { p.Profile = "" },
		func(p *WarmPolicy) { p.File = "relative.yaml" },
		func(p *WarmPolicy) { p.MinReady = 0 },
		func(p *WarmPolicy) { p.MaxMachines = 4 },
		func(p *WarmPolicy) { p.MaxMachines = 101 },
		func(p *WarmPolicy) { p.MaxAgeSeconds = 1800 },
		func(p *WarmPolicy) { p.MaxAgeSeconds = 0 },
		func(p *WarmPolicy) { p.RetireBeforeSeconds = 0 },
		func(p *WarmPolicy) { p.IdleSeconds = 0 },
		func(p *WarmPolicy) { p.MaxCreationsPerDay = 4 },
		func(p *WarmPolicy) { p.MaxCreationsPerDay = -1 },
	} {
		p := good
		change(&p)
		if p.Valid() {
			t.Fatal(i, p)
		}
		e := lab(t)
		e.Policy.Warm = &p
		if _, err := e.Warm(ctx, true); !errors.Is(err, ErrPolicy) || e.WarmCandidates(state(t, e)) != nil {
			t.Fatal(i, err)
		}
	}
}

func TestWarmFillsOneStepAtATime(t *testing.T) {
	e, _ := warmLab(t)
	e.Policy.Warm.MinReady, e.Policy.Warm.MaxMachines = 5, 6
	calls := 0
	e.Invoke = func(_ context.Context, c Call) Reply { calls++; return e.simulate(c) }
	r, err := e.Warm(ctx, false)
	if err != nil || r.Target != 5 || r.Ready != 0 || r.Action == nil || r.Action.Applied || calls != 0 {
		t.Fatal(r, err, calls)
	}
	if _, err := os.Stat(filepath.Dir(e.Path)); !os.IsNotExist(err) {
		t.Fatal("dry run wrote state")
	}
	planned := r.Action.ID
	for i := 1; i <= 5; i++ {
		r = warm(t, e)
		if i == 1 && r.Action.ID != planned || r.Ready != i || len(state(t, e).Operations) != i {
			t.Fatal(i, r)
		}
	}
	for range 3 {
		warmHas(t, warm(t, e), "")
	}
	s := state(t, e)
	if got := e.WarmCandidates(s); len(got) != 5 || len(s.Machines) != 5 || len(s.Operations) != 5 {
		t.Fatal(got)
	}
}

func TestWarmWorkIsNeverRetired(t *testing.T) {
	e, now := warmLab(t)
	fill(t, e)
	name := e.WarmCandidates(state(t, e))[0]
	if _, err := e.RunJob(ctx, "compute", "pilot", name, "work", []string{firstTask}); err != nil {
		t.Fatal(err)
	}
	if slices.Contains(e.WarmCandidates(state(t, e)), name) {
		t.Fatal("busy candidate")
	}
	r := warm(t, e)
	warmHas(t, r, "create")
	if r.Ready != 2 || r.Working != 1 || r.Occupied != 3 {
		t.Fatal(r)
	}
	other := e.WarmCandidates(state(t, e))[0]
	if _, err := e.RunJob(ctx, "compute", "pilot", other, "more", []string{firstTask}); err != nil {
		t.Fatal(err)
	}
	warmHas(t, warm(t, e), "", "max_machines")
	// Past the deadline the idle ones go, one by one. The jobs keep theirs.
	*now = now.Add(3 * time.Hour)
	for range 4 {
		if r = warm(t, e); r.Occupied > 3 {
			t.Fatal(r)
		}
	}
	s := state(t, e)
	if s.Machines[name] == nil || s.Machines[other] == nil || r.Working != 2 || !slices.Contains(r.Blockers, "work_past_deadline") {
		t.Fatal(r)
	}
	if _, err := e.QueryJob(ctx, "status", "work"); err != nil {
		t.Fatal(err)
	}
	r = warm(t, e)
	warmHas(t, r, "retire")
	if r.Action.Name != name || r.Action.Why != "age" || state(t, e).Machines[other] == nil {
		t.Fatal(r.Action)
	}
}

func TestWarmSurplusWaitsForIdle(t *testing.T) {
	e, now := warmLab(t)
	fill(t, e)
	name := e.WarmCandidates(state(t, e))[0]
	if _, err := e.RunJob(ctx, "compute", "pilot", name, "work", []string{firstTask}); err != nil {
		t.Fatal(err)
	}
	warmHas(t, warm(t, e), "create")
	if _, err := e.QueryJob(ctx, "status", "work"); err != nil {
		t.Fatal(err)
	}
	warmHas(t, warm(t, e), "")
	*now = now.Add(29 * time.Minute)
	warmHas(t, warm(t, e), "")
	*now = now.Add(2 * time.Minute)
	r := warm(t, e)
	warmHas(t, r, "retire")
	if r.Action.Why != "surplus" || r.Occupied != 2 {
		t.Fatal(r)
	}
	warmHas(t, warm(t, e), "")
}

// The real scheduler through several rotations: never more than one step per cycle,
// never above the limit and never below the target once it was reached.
func TestWarmRotationThroughTick(t *testing.T) {
	e, now := warmLab(t)
	e.Policy.Warm.MaxAgeSeconds, e.Policy.Warm.RetireBeforeSeconds = 1800, 450
	steps, retired := 0, 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		switch c.Action {
		case "create":
			steps++
		case "destroy":
			steps++
			retired++
		case "wake":
			t.Fatal("keepalive")
		}
		return e.simulate(c)
	}
	for i := range 32 {
		steps = 0
		if err := e.Tick(ctx, "scheduler"); err != nil {
			t.Fatal(err)
		}
		s := state(t, e)
		if ready := len(e.WarmCandidates(s)); steps > 1 || len(s.Machines) > 3 || i > 1 && ready < 2 {
			t.Fatal(i, steps, len(s.Machines), ready)
		}
		*now = now.Add(100 * time.Second)
	}
	if retired < 4 {
		t.Fatal(retired)
	}
}

// The Anthropic adapter reads the page and never returns a proof. Missing
// proof removes readiness, but replacing the machines would repeat it forever.
func TestWarmMissingProofDoesNotChurn(t *testing.T) {
	for _, reply := range []Reply{{Version: 1, Status: "ok", Reason: "idle"}, problem("blocked", "observe_unavailable")} {
		e, now := warmLab(t)
		fill(t, e)
		sent := 0
		e.Invoke = func(_ context.Context, c Call) Reply {
			if c.Action == "observe" {
				return reply
			}
			sent++
			return e.simulate(c)
		}
		for range 6 {
			*now = now.Add(4 * time.Minute)
			if err := e.Tick(ctx, "scheduler"); err != nil {
				t.Fatal(err)
			}
		}
		r, err := e.Warm(ctx, false)
		if err != nil || sent != 0 || r.Ready != 0 || r.Unproven != 2 || !slices.Contains(r.Blockers, "proof_expired") || e.WarmCandidates(state(t, e)) != nil {
			t.Fatal(sent, r, err)
		}
	}
}

func TestWarmUncertainCreationStops(t *testing.T) {
	e, _ := warmLab(t)
	creates := 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "create" {
			creates++
			e.simulate(c)
			return problem("uncertain", "lost_reply")
		}
		return e.simulate(c)
	}
	r := warm(t, e)
	id := r.Action.ID
	for range 3 {
		warmHas(t, warm(t, e), "", "creation_unresolved")
	}
	if creates != 1 || len(state(t, e).Machines) != 1 {
		t.Fatal(creates)
	}
	if o, err := e.Resume(ctx, id); err != nil || o.Status != "completed" {
		t.Fatal(o, err)
	}
	e.Invoke = nil
	if r = warm(t, e); r.Ready != 2 {
		t.Fatal(r)
	}
}

func TestWarmArchiveKeepsItsPlace(t *testing.T) {
	e, now := warmLab(t)
	fill(t, e)
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "destroy" {
			return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
		}
		return e.simulate(c)
	}
	*now = now.Add(2 * time.Hour)
	for range 5 {
		if r := warm(t, e); r.Occupied > 3 {
			t.Fatal(r)
		}
	}
	r := warm(t, e)
	warmHas(t, r, "", "cleanup_pending", "max_machines")
	if r.Cleanup != 2 || r.Ready != 1 {
		t.Fatal(r)
	}
	for _, o := range state(t, e).Operations {
		if o.Stage == "cleanup_pending" {
			if _, err := e.ConfirmRelease(o.ID, state(t, e).Machines[o.Name].ExternalID, o.Generation); err != nil {
				t.Fatal(err)
			}
			break
		}
	}
	if r = warm(t, e); r.Ready != 2 || r.Occupied != 3 {
		t.Fatal(r)
	}
}

func TestWarmLimitsRecordNothing(t *testing.T) {
	price := 10
	for want, change := range map[string]func(*Engine){
		"budget_exceeded": func(e *Engine) {
			d := e.Policy.Providers["anthropic"]
			d.Cost = &price
			e.Policy.Warm.MinReady = 3
			e.Policy.Providers["anthropic"], e.Policy.Budget = d, 25
		},
		"capacity": func(e *Engine) {
			d := e.Policy.Providers["anthropic"]
			d.Limit = 2
			e.Policy.Warm.MinReady = 3
			e.Policy.Providers["anthropic"] = d
		},
	} {
		e, _ := warmLab(t)
		change(e)
		for range 2 {
			warm(t, e)
		}
		warmHas(t, warm(t, e), "", want)
		if s := state(t, e); len(s.Operations) != 2 || len(s.Machines) != 2 {
			t.Fatal(want, len(s.Operations))
		}
	}
	for want, change := range map[string]func(*Engine){
		"cost_unknown": func(e *Engine) {
			d := e.Policy.Providers["anthropic"]
			d.Cost = nil
			e.Policy.Providers["anthropic"] = d
		},
		"not_automatic": func(e *Engine) {
			d := e.Policy.Providers["anthropic"]
			d.Mode = "assisted"
			e.Policy.Providers["anthropic"] = d
		},
		"server_required":      func(e *Engine) { e.Policy.Warm.Profile = "openai-task" },
		"profile_unavailable":  func(e *Engine) { e.Policy.Warm.Profile = "missing" },
		"profile_not_approved": func(e *Engine) { e.Simulated = false },
	} {
		e, _ := warmLab(t)
		change(e)
		e.Invoke = func(_ context.Context, c Call) Reply { t.Fatal(want, c); return Reply{} }
		warmHas(t, warm(t, e), "", want)
		if len(state(t, e).Operations) != 0 {
			t.Fatal(want)
		}
	}
}

func TestWarmFailedCreationBacksOff(t *testing.T) {
	e, now := warmLab(t)
	creates := 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "create" {
			creates++
			return problem("failed", "provider_failure")
		}
		return e.simulate(c)
	}
	for range 28 {
		warm(t, e)
		*now = now.Add(5 * time.Minute)
	}
	// At 0, 5, 15, 35 and 75 minutes, then hourly.
	if creates != 6 {
		t.Fatal(creates)
	}
	e.Invoke = nil
	r, err := e.Warm(ctx, false)
	if err != nil || r.NextAttempt.IsZero() {
		t.Fatal(r, err)
	}
	*now = r.NextAttempt
	fill(t, e)
}

func TestWarmBlockedCreation(t *testing.T) {
	e, now := warmLab(t)
	creates := map[string]int{}
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "create" {
			creates[c.ID]++
			return problem("blocked", "browser_busy")
		}
		return e.simulate(c)
	}
	warmHas(t, warm(t, e), "create", "creation_blocked", "creation_cooldown")
	warmHas(t, warm(t, e), "", "creation_blocked")
	*now = now.Add(5 * time.Minute)
	warmHas(t, warm(t, e), "resume", "creation_blocked")
	if len(creates) != 1 || len(state(t, e).Operations) != 1 {
		t.Fatal(creates)
	}
	// A creation without effects does not outlive the need for it.
	e.Policy.Warm.Profile = "bun-pilot"
	warmHas(t, warm(t, e), "cancel")
	e.Invoke = nil
	warmHas(t, warm(t, e), "create")
	if s := state(t, e); len(s.Machines) != 1 || len(s.Operations) != 2 {
		t.Fatal(s)
	}
}

func TestWarmBrokenAndQuarantined(t *testing.T) {
	e, now := warmLab(t)
	e.Policy.Warm.MinReady, e.Policy.Warm.MaxMachines = 3, 4
	fill(t, e)
	names := e.WarmCandidates(state(t, e))
	set := func(name, phase, reason string) {
		if err := e.update(func(s *State) error {
			s.Machines[name].Phase, s.Machines[name].Reason = phase, reason
			return nil
		}); err != nil {
			t.Fatal(err)
		}
	}
	set(names[0], "degraded", "t3_stopped")
	set(names[1], "quarantined", "")
	set(names[2], "degraded", "unreachable")
	warmHas(t, warm(t, e), "create", "machine_quarantined")
	r := warm(t, e)
	warmHas(t, r, "retire")
	if r.Action.Name != names[0] || r.Action.Why != "broken" {
		t.Fatal(r.Action)
	}
	warmHas(t, warm(t, e), "create")
	// Lost visibility and an identity conflict are not proof of loss.
	warmHas(t, warm(t, e), "", "max_machines")
	*now = now.Add(3 * time.Hour)
	for range 6 {
		warm(t, e)
	}
	s := state(t, e)
	if s.Machines[names[1]] == nil || s.Machines[names[2]] != nil || len(s.Machines) > 4 {
		t.Fatal(s.Machines)
	}
}

func TestWarmReplacesOutdatedProfile(t *testing.T) {
	e, _ := warmLab(t)
	fill(t, e)
	e.Policy.Warm.Profile = "bun-pilot"
	if e.WarmCandidates(state(t, e)) != nil {
		t.Fatal("outdated candidate")
	}
	for range 4 {
		if r := warm(t, e); r.Occupied > 3 {
			t.Fatal(r)
		}
	}
	r := warm(t, e)
	warmHas(t, r, "")
	if r.Ready != 2 || r.Occupied != 2 {
		t.Fatal(r)
	}
}

func TestWarmIgnoresOtherMachines(t *testing.T) {
	e, now := warmLab(t)
	r := e.Policy.Warm.warmRequest(0)
	// Same name and profile, but no operation of the reserve behind it.
	foreign := create(r.Name)
	foreign.File, foreign.Profile = r.File, r.Profile
	submit(t, e, foreign, "completed")
	report := warm(t, e)
	warmHas(t, report, "", "name_conflict")
	if report.Occupied != 0 || e.WarmCandidates(state(t, e)) != nil {
		t.Fatal(report)
	}
	*now = now.Add(24 * time.Hour)
	warm(t, e)
	if state(t, e).Machines[r.Name] == nil {
		t.Fatal("retired a foreign machine")
	}
}

// A recycled name under a new generation no longer belongs to the reserve.
func TestWarmGenerationIsBound(t *testing.T) {
	e, _ := warmLab(t)
	warm(t, e)
	name := e.WarmCandidates(state(t, e))[0]
	submit(t, e, Request{ID: "gone", Action: "destroy", Name: name, Generation: 1}, "completed")
	r := create(name)
	r.File, r.Profile = e.Policy.Warm.File, "pilot"
	submit(t, e, r, "completed")
	if report := warm(t, e); report.Ready != 1 || report.Occupied != 1 || report.Machines[0].Name == name {
		t.Fatal(report)
	}
}

func TestWarmConcurrentControllers(t *testing.T) {
	e, _ := warmLab(t)
	for range 3 {
		var wg sync.WaitGroup
		for range 4 {
			wg.Add(1)
			go func() {
				defer wg.Done()
				// A busy store is a refusal, not a second creation.
				_, _ = e.Warm(ctx, true)
			}()
		}
		wg.Wait()
	}
	for range 3 {
		warm(t, e)
	}
	s := state(t, e)
	if len(s.Machines) != 2 || len(s.Operations) != 2 || len(e.WarmCandidates(s)) != 2 {
		t.Fatal(len(s.Machines), len(s.Operations))
	}
}

func TestWarmManager(t *testing.T) {
	e, _ := warmLab(t)
	e.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3}
	warmHas(t, warm(t, e), "", "manager_inactive")
	primary := elected(t, e, nil)
	// A client only enqueues, and only once.
	if r := warm(t, e); r.Action.Status != "queued" || r.Starting != 1 {
		t.Fatal(r)
	}
	warmHas(t, warm(t, e), "")
	// The first scheduler stops after the provider acted. The second one must
	// settle that creation instead of asking for another.
	creates := 0
	var standby *Engine
	invoke := func(_ context.Context, c Call) Reply {
		reply := e.simulate(c)
		if c.Action == "create" {
			creates++
			if standby == nil {
				standby = elected(t, e, state(t, e))
				standby.Invoke = nil
				if _, err := standby.Warm(ctx, true); err != nil {
					t.Fatal(err)
				}
			}
		}
		return reply
	}
	primary.Invoke = invoke
	if err := primary.Tick(ctx, primary.leader.Writer); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	if _, err := primary.Warm(ctx, true); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	if creates != 1 || len(state(t, e).Operations) != 1 {
		t.Fatal(creates)
	}
	for range 3 {
		if err := standby.Tick(ctx, standby.leader.Writer); err != nil {
			t.Fatal(err)
		}
	}
	if s := state(t, e); len(s.Machines) != 2 || len(e.WarmCandidates(s)) != 2 {
		t.Fatal(len(s.Machines))
	}
}

// Losing the grant during the reserve's own creation must stop the scheduler.
func TestWarmLostGrant(t *testing.T) {
	e, _ := warmLab(t)
	e.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3}
	primary := elected(t, e, nil)
	primary.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "create" {
			elected(t, e, state(t, e))
		}
		return e.simulate(c)
	}
	if _, err := primary.Warm(ctx, true); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
}

func TestWarmCancelledContext(t *testing.T) {
	e, _ := warmLab(t)
	stopped, cancel := context.WithCancel(ctx)
	cancel()
	if _, err := e.Warm(stopped, true); !errors.Is(err, context.Canceled) || len(state(t, e).Operations) != 0 {
		t.Fatal(err)
	}
}

// Outside the simulation every approval counts, and a revoked one leaves no
// candidates without touching the machines.
func TestWarmLiveApproval(t *testing.T) {
	e, now := warmLab(t)
	e.Simulated = false
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "provider")
	if err := os.WriteFile(path, []byte("#!/bin/sh\nexit 1\n"), 0700); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	p, err := profile.Load(e.Policy.Warm.File, "pilot")
	if err != nil {
		t.Fatal(err)
	}
	zero := 0
	e.Policy.Providers = map[string]Driver{"anthropic": {Mode: "automatic", Limit: 6, Path: path, SHA: sha, Cost: &zero, Supports: []string{"tool:git", "t3"}}}
	e.Policy.Profiles = map[string]string{"pilot": p.Digest}
	e.Policy.Warm.MinReady = 1
	e.Invoke = func(_ context.Context, c Call) Reply { return e.simulate(c) }
	if r := warm(t, e); r.Ready != 1 || len(r.Blockers) != 0 {
		t.Fatal(r)
	}
	e.Policy.Profiles["pilot"] = "sha256:" + strings.Repeat("a", 64)
	r := warm(t, e)
	warmHas(t, r, "", "profile_not_approved")
	if e.WarmCandidates(state(t, e)) != nil || r.Occupied != 1 {
		t.Fatal(r)
	}
	// Without the approved adapter nothing can be retired either.
	*now = now.Add(3 * time.Hour)
	e.Policy.Profiles["pilot"] = p.Digest
	d := e.Policy.Providers["anthropic"]
	d.SHA = strings.Repeat("b", 64)
	e.Policy.Providers["anthropic"] = d
	warmHas(t, warm(t, e), "", "adapter_not_approved")
	if len(state(t, e).Operations) != 1 {
		t.Fatal("mutation without an approved adapter")
	}
}

// A job admitted just before the retirement keeps its machine. The queued
// retirement neither cuts it nor stops the replacement.
func TestWarmRetirementWaitsForJob(t *testing.T) {
	e, _ := warmLab(t)
	fill(t, e)
	m := state(t, e).Machines[e.WarmCandidates(state(t, e))[0]]
	if _, err := e.RunJob(ctx, "compute", "pilot", m.Name, "work", []string{firstTask}); err != nil {
		t.Fatal(err)
	}
	submit(t, e, Request{ID: warmRetirement(m), Action: "destroy", Name: m.Name, Generation: m.Generation}, "queued")
	r := warm(t, e)
	warmHas(t, r, "create")
	if r.Working != 1 || r.Ready != 2 || state(t, e).Machines[m.Name] == nil {
		t.Fatal(r)
	}
	if _, err := e.QueryJob(ctx, "status", "work"); err != nil {
		t.Fatal(err)
	}
	if err := e.Tick(ctx, "scheduler"); err != nil {
		t.Fatal(err)
	}
	if s := state(t, e); s.Machines[m.Name] != nil || len(s.Machines) != 2 {
		t.Fatal(s.Machines)
	}
}

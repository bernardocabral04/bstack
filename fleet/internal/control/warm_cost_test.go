package control

import (
	"context"
	"path/filepath"
	"slices"
	"testing"
	"time"
)

func warmPrice(e *Engine, cents, budget int) {
	d := e.Policy.Providers["anthropic"]
	d.Cost = &cents
	e.Policy.Providers["anthropic"], e.Policy.Budget = d, budget
}

// A confirmed release gives back the place, never the money. The budget of six
// machines pays for six creations in a day, however fast the releases arrive.
func TestWarmRotationIsPaidOnce(t *testing.T) {
	e, now := warmLab(t)
	warmFiveOfSix(e)
	warmPrice(e, 10, 60)
	fill(t, e)
	created := 5
	e.Invoke = func(_ context.Context, c Call) Reply {
		switch c.Action {
		case "create":
			created++
		case "destroy":
			return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
		case "check_release":
			return gone(c)
		}
		return e.simulate(c)
	}
	start := *now
	var r WarmReport
	for now.Sub(start) < 4*time.Hour {
		r = warm(t, e)
		if r.Cost.Day > 60 || r.Cost.Reserved > 60 {
			t.Fatal(now.Sub(start), r.Cost)
		}
		*now = now.Add(5 * time.Minute)
	}
	if created != 6 || r.Occupied != 0 || r.Cost.Day != 60 || r.Cost.Created != 6 || r.Cost.Reserved != 0 {
		t.Fatal(created, r.Occupied, r.Cost)
	}
	warmHas(t, r, "", "daily_budget_exceeded")
	// The first creation leaves the window a day after it was sent.
	if !r.NextAttempt.Equal(start.Add(24 * time.Hour)) {
		t.Fatal(r.NextAttempt)
	}
	*now = r.NextAttempt.Add(-time.Second)
	warmHas(t, warm(t, e), "", "daily_budget_exceeded")
	*now = now.Add(time.Second)
	warmHas(t, warm(t, e), "create")
	// A declared price of zero has nothing to add up.
	warmPrice(e, 0, 10)
	warmHas(t, warm(t, e), "create")
}

// Other creations spend the same budget. The queue checks it again, because a
// request accepted earlier may only run after they were paid.
func TestWarmBudgetIsCheckedAtAdmission(t *testing.T) {
	e, _ := warmLab(t)
	warmPrice(e, 10, 20)
	req := e.Policy.Warm.warmRequest(0)
	if _, err := e.Submit(ctx, req, true); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"one", "two"} {
		submit(t, e, create(name), "completed")
		submit(t, e, Request{ID: "end-" + name, Action: "destroy", Name: name, Generation: 1}, "completed")
	}
	o, err := e.drive(ctx, req.ID, false)
	if err != nil || o.Status != "blocked" || o.Reason != "daily_budget_exceeded" || len(state(t, e).Machines) != 0 {
		t.Fatal(o, err)
	}
	r := warm(t, e)
	warmHas(t, r, "", "creation_blocked", "daily_budget_exceeded")
	// The operator's own creation is only bound by what is reserved now.
	submit(t, e, create("three"), "completed")
}

func TestWarmRefusedCreationIsNotPaid(t *testing.T) {
	e, now := warmLab(t)
	warmPrice(e, 10, 60)
	refuse := true
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "create" && refuse {
			return problem("blocked", "browser_busy")
		}
		return e.simulate(c)
	}
	r := warm(t, e)
	if r.Cost.Day != 0 || r.Cost.Created != 0 {
		t.Fatal(r.Cost)
	}
	// The machine is as old as the attempt that created it.
	for range 4 {
		*now = now.Add(time.Hour)
		warmHas(t, warm(t, e), "resume")
	}
	refuse = false
	*now = now.Add(time.Hour)
	r = warm(t, e)
	warmHas(t, r, "resume")
	if r.Ready != 1 || r.Cost.Day != 10 || !r.Machines[0].Born.Equal(*now) {
		t.Fatal(r, r.Machines)
	}
}

// A creation without an answer may exist and is paid until proven otherwise.
func TestWarmUncertainCreationIsPaid(t *testing.T) {
	e, now := warmLab(t)
	warmPrice(e, 10, 60)
	born := *now
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "create" {
			e.simulate(c)
			return problem("uncertain", "lost_reply")
		}
		return e.simulate(c)
	}
	if r := warm(t, e); r.Cost.Day != 10 || r.Cost.Reserved != 10 {
		t.Fatal(r.Cost)
	}
	*now = now.Add(time.Hour)
	if r := warm(t, e); r.Cost.Day != 10 || r.Cost.Created != 1 || !r.Machines[0].Born.Equal(born) {
		t.Fatal(r.Cost, r.Machines)
	}
}

// What the first rotation would need is known before the first creation.
func TestWarmRotationForecast(t *testing.T) {
	for _, c := range []struct {
		name          string
		cents, budget int
		change        func(*Engine)
		want          []string
	}{
		{"free", 0, 0, nil, nil},
		{"paid", 1, 80, nil, nil},
		{"day", 1, 79, nil, []string{"daily_budget"}},
		{"peak", 10, 50, nil, []string{"daily_budget", "peak_budget"}},
		{"spare", 0, 0, func(e *Engine) { e.Policy.Warm.MaxMachines = 5 }, []string{"no_spare_place"}},
		{"limit", 0, 0, func(e *Engine) {
			d := e.Policy.Providers["anthropic"]
			d.Limit = 5
			e.Policy.Providers["anthropic"] = d
		}, []string{"provider_limit"}},
		{"release", 1, 80, func(e *Engine) {
			e.Simulated = false
			d := e.Policy.Providers["anthropic"]
			d.Supports = []string{"*"}
			e.Policy.Providers["anthropic"] = d
		}, []string{"release_proof_missing"}},
	} {
		t.Run(c.name, func(t *testing.T) {
			e, _ := warmLab(t)
			warmFiveOfSix(e)
			warmPrice(e, c.cents, c.budget)
			if c.change != nil {
				c.change(e)
			}
			r, err := e.Warm(ctx, false)
			if err != nil || !slices.Equal(r.Rotation.Obstacles, append([]string{}, c.want...)) || r.Rotation.Obstacles == nil {
				t.Fatal(r.Rotation, err)
			}
			if c.name == "paid" && (r.Rotation.PerDay != 80 || *r.Rotation.Cents != 80 || *r.Cost.Peak != 6) {
				t.Fatal(r.Rotation, r.Cost)
			}
		})
	}
	// An unknown price stays unknown. It is never shown as free.
	e, _ := warmLab(t)
	d := e.Policy.Providers["anthropic"]
	d.Cost = nil
	e.Policy.Providers["anthropic"] = d
	if r := warm(t, e); r.Cost.Unit != nil || r.Cost.Peak != nil || r.Rotation.Cents != nil || !slices.Contains(r.Rotation.Obstacles, "cost_unknown") {
		t.Fatal(r.Cost, r.Rotation)
	}
}

// No answer to the closing of a real machine is a release, whatever it claims.
func TestDestroyNeverReleasesCloudMachine(t *testing.T) {
	for _, provider := range []string{"anthropic", "openai"} {
		for name, change := range map[string]func(*Reply){
			"archived without a session": func(r *Reply) { r.Reason, r.ExternalID = "archived", "" },
			"verified":                   func(*Reply) {},
			"released":                   func(r *Reply) { r.Reason = "released" },
			"deleted":                    func(r *Reply) { r.Reason, r.ExternalID, r.EnvironmentID = "deleted", "", "" },
		} {
			t.Run(provider+"/"+name, func(t *testing.T) {
				e, _, file := provisionLab(t)
				submit(t, e, createRequest(file, provider, "plain"), "completed")
				var m Endpoint
				for _, v := range state(t, e).Machines {
					m = v.Endpoint
				}
				next := e.Invoke
				e.Invoke = func(ctx context.Context, c Call) Reply {
					if c.Action == "destroy" {
						r := Reply{Version: 1, Status: "ok", Verified: true, ExternalID: c.ExternalID, EnvironmentID: c.EnvironmentID}
						change(&r)
						return r
					}
					return next(ctx, c)
				}
				o := submit(t, e, Request{ID: "end", Action: "destroy", Name: m.Name, Generation: 1}, "uncertain")
				if o.Reason != "cleanup_unconfirmed" || state(t, e).Machines[m.Name] == nil {
					t.Fatal(o)
				}
			})
		}
	}
	// An archive is not a release in the simulation either.
	e := lab(t)
	submit(t, e, create("trial"), "completed")
	e.Invoke = func(context.Context, Call) Reply {
		return Reply{Version: 1, Status: "ok", Verified: true, Reason: "archived"}
	}
	submit(t, e, Request{ID: "end", Action: "destroy", Name: "trial", Generation: 1}, "uncertain")
	if state(t, e).Machines["trial"] == nil {
		t.Fatal("released")
	}
}

// Lost replies are read again on a schedule, never sent again.
func TestWarmReconcilesLostReplies(t *testing.T) {
	e, now := warmLab(t)
	e.Policy.Warm.MinReady, e.Policy.Warm.MaxMachines = 1, 2
	d := e.Policy.Providers["anthropic"]
	d.Supports = []string{"*", releaseProof}
	e.Policy.Providers["anthropic"] = d
	calls := map[string]int{}
	lost := true
	e.Invoke = func(_ context.Context, c Call) Reply {
		calls[c.Action]++
		switch c.Action {
		case "create":
			e.simulate(c)
			return problem("uncertain", "lost_reply")
		case "lookup":
			if lost {
				return problem("uncertain", "create_unconfirmed")
			}
		case "destroy":
			return problem("uncertain", "archive_unconfirmed")
		case "check_archive":
			return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
		case "check_release":
			return gone(c)
		}
		return e.simulate(c)
	}
	r := warm(t, e)
	warmHas(t, r, "create", "creation_unresolved")
	if !r.NextAttempt.Equal(now.Add(5 * time.Minute)) {
		t.Fatal(r.NextAttempt)
	}
	id := r.Action.ID
	warmHas(t, warm(t, e), "", "creation_unresolved")
	*now = now.Add(5 * time.Minute)
	r = warm(t, e)
	warmHas(t, r, "reconcile", "creation_unresolved")
	if r.Action.ID != id || r.Action.Status != "uncertain" {
		t.Fatal(r.Action)
	}
	warmHas(t, warm(t, e), "")
	lost = false
	*now = now.Add(10 * time.Minute)
	r = warm(t, e)
	warmHas(t, r, "reconcile")
	if r.Ready != 1 || r.Action.Status != "completed" || calls["create"] != 1 || calls["lookup"] != 2 {
		t.Fatal(r, calls)
	}
	// The same for the closing: read, archive, then prove the release.
	e.Invoke = func(next func(context.Context, Call) Reply) func(context.Context, Call) Reply {
		return func(ctx context.Context, c Call) Reply {
			if c.Action == "create" || c.Action == "lookup" {
				return e.simulate(c)
			}
			return next(ctx, c)
		}
	}(e.Invoke)
	*now = now.Add(2 * time.Hour)
	var kinds []string
	for range 12 {
		if r = warm(t, e); r.Action != nil {
			kinds = append(kinds, r.Action.Kind)
		}
		*now = now.Add(time.Minute)
	}
	if !slices.Equal(kinds, []string{"create", "retire", "reconcile", "release"}) || calls["destroy"] != 1 || calls["check_archive"] != 1 || r.Occupied != 1 {
		t.Fatal(kinds, calls, r)
	}
}

func TestWarmReconcileGivesUp(t *testing.T) {
	e, now := warmLab(t)
	asked := 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "lookup" {
			asked++
		}
		return problem("uncertain", "create_unconfirmed")
	}
	for range warmAttempts + 4 {
		warm(t, e)
		*now = now.Add(time.Hour)
	}
	r := warm(t, e)
	warmHas(t, r, "", "creation_unresolved")
	if asked != warmAttempts || !r.NextAttempt.IsZero() || r.Occupied != 1 {
		t.Fatal(asked, r)
	}
}

// A refused setup keeps its paid machine and its request ID.
func TestWarmResumesRefusedSetup(t *testing.T) {
	e, now := warmLab(t)
	ids := map[string]int{}
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "bootstrap" {
			if ids[c.ID]++; ids[c.ID] == 1 {
				return problem("blocked", "browser_busy")
			}
		}
		return e.simulate(c)
	}
	warmHas(t, warm(t, e), "create", "creation_unresolved")
	*now = now.Add(5 * time.Minute)
	r := warm(t, e)
	warmHas(t, r, "reconcile")
	if r.Ready != 1 || len(ids) != 1 || len(state(t, e).Machines) != 1 {
		t.Fatal(r, ids)
	}
	// What the coordinator itself refuses waits for the operator.
	e, now = warmLab(t)
	e.Invoke = nil
	warm(t, e)
	name := state(t, e).Operations[e.Policy.Warm.warmRequest(0).ID].Name
	if err := e.update(func(s *State) error {
		o := s.Operations[e.Policy.Warm.warmRequest(0).ID]
		o.Stage = "mesh"
		o.set("blocked", "identity_approval_required", e.now())
		s.Machines[name].Phase = "linking"
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	*now = now.Add(time.Hour)
	warmHas(t, warm(t, e), "", "creation_unresolved")
}

func TestWarmReconcileNeedsScheduler(t *testing.T) {
	e, now := warmLab(t)
	e.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3600}
	primary := elected(t, e, nil)
	asked := 0
	primary.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "lookup" {
			asked++
		}
		if c.Action == "create" {
			e.simulate(c)
			return problem("uncertain", "lost_reply")
		}
		return e.simulate(c)
	}
	if _, err := primary.Warm(ctx, true); err != nil {
		t.Fatal(err)
	}
	*now = now.Add(5 * time.Minute)
	warmHas(t, warm(t, e), "", "creation_unresolved")
	r, err := primary.Warm(ctx, true)
	if err != nil || r.Action == nil || r.Action.Kind != "reconcile" || r.Action.Status != "completed" || asked != 1 {
		t.Fatal(r, r.Action, err)
	}
}

// The proof found by reading an old turn is as old as that turn.
func TestLateVerificationIsNotFresh(t *testing.T) {
	e, now := warmLab(t)
	d := e.Policy.Providers["anthropic"]
	d.Path = filepath.Join(t.TempDir(), "fleet-anthropic-cli")
	e.Policy.Providers["anthropic"] = d
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "verify" {
			return problem("uncertain", "result_pending")
		}
		return e.simulate(c)
	}
	sent := *now
	warm(t, e)
	*now = now.Add(5 * time.Minute)
	r := warm(t, e)
	warmHas(t, r, "reconcile")
	if m := state(t, e).Machines[r.Action.Name]; !m.Observed.Equal(sent) || r.Action.Status != "completed" {
		t.Fatal(m.Observed, r.Action)
	}
	*now = now.Add(time.Minute)
	r, _ = e.Warm(ctx, false)
	if r.Ready != 0 || r.Unproven != 1 || e.WarmCandidates(state(t, e)) != nil {
		t.Fatal(r)
	}
}

// A refused closing keeps its request ID and never becomes a second one.
func TestWarmResumesRefusedRetirement(t *testing.T) {
	e, now := warmLab(t)
	e.Policy.Warm.MinReady, e.Policy.Warm.MaxMachines = 1, 1
	fill(t, e)
	ids := map[string]int{}
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "destroy" {
			if ids[c.ID]++; ids[c.ID] == 1 {
				return problem("blocked", "browser_busy")
			}
			return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
		}
		return e.simulate(c)
	}
	*now = now.Add(2 * time.Hour)
	warmHas(t, warm(t, e), "retire", "operation_unresolved")
	warmHas(t, warm(t, e), "", "operation_unresolved")
	*now = now.Add(5 * time.Minute)
	r := warm(t, e)
	warmHas(t, r, "reconcile", "cleanup_pending")
	if len(ids) != 1 || r.Cleanup != 1 || r.Occupied != 1 || len(state(t, e).Operations) != 2 {
		t.Fatal(ids, r)
	}
}

// A refused check is not bought again. Its machine leaves at the end of its life.
func TestWarmRefusedCheckIsNotRepeated(t *testing.T) {
	e, now := warmLab(t)
	e.Policy.Warm.MinReady, e.Policy.Warm.MaxMachines = 1, 1
	warmPool(e)
	fill(t, e)
	checks := 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "verify" {
			checks++
			return problem("blocked", "session_busy")
		}
		return e.simulate(c)
	}
	*now = now.Add(10 * time.Minute)
	if v, err := e.CloudRun(ctx, "late", []string{firstTask}, false, time.Time{}); err != nil || v.(*Operation).Status != "blocked" {
		t.Fatal(v, err)
	}
	for range 3 {
		*now = now.Add(20 * time.Minute)
		warmHas(t, warm(t, e), "", "operation_unresolved")
	}
	*now = now.Add(time.Hour)
	r := warm(t, e)
	warmHas(t, r, "retire")
	if checks != 1 || r.Action.Why != "age" || r.Occupied != 0 {
		t.Fatal(checks, r.Action, r)
	}
}

// Attempts are not spent while the approvals would refuse them.
func TestWarmReconcileWaitsForApproval(t *testing.T) {
	e, now := warmLab(t)
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "bootstrap" {
			return problem("blocked", "browser_busy")
		}
		return e.simulate(c)
	}
	warm(t, e)
	d := e.Policy.Providers["anthropic"]
	mode := d.Mode
	d.Mode = "assisted"
	e.Policy.Providers["anthropic"] = d
	*now = now.Add(5 * time.Minute)
	warmHas(t, warm(t, e), "", "not_automatic", "creation_unresolved")
	d.Mode = mode
	e.Policy.Providers["anthropic"], e.Invoke = d, nil
	r := warm(t, e)
	warmHas(t, r, "reconcile")
	if r.Ready != 1 {
		t.Fatal(r)
	}
}

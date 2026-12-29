package control

import (
	"context"
	"slices"
	"testing"
	"time"
)

// stall leaves an operation as a client killed with SIGKILL does.
func stall(t *testing.T, e *Engine, id, status string) {
	t.Helper()
	if err := e.update(func(s *State) error {
		o := s.Operations[id]
		o.Until = e.now().Add(8 * time.Minute)
		o.set(status, "", e.now())
		return nil
	}); err != nil {
		t.Fatal(err)
	}
}

// Without a manager the next command continues what a dead client left. A sent
// request is read, and only after the whole lease of the client that sent it.
func TestWarmContinuesAfterLostClient(t *testing.T) {
	e, now := warmLab(t)
	calls := map[string]int{}
	lose := ""
	e.Invoke = func(_ context.Context, c Call) Reply {
		calls[c.Action]++
		r := e.simulate(c)
		if c.Action == "check_archive" {
			return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
		}
		if c.Action == lose {
			return problem("uncertain", "lost_reply")
		}
		return r
	}
	lose = "create"
	id := warm(t, e).Action.ID
	stall(t, e, id, "running")
	lose = ""
	*now = now.Add(8*time.Minute - time.Second)
	warmHas(t, warm(t, e), "", "operation_in_progress")
	*now = now.Add(time.Second)
	r := warm(t, e)
	warmHas(t, r, "reconcile")
	if r.Action.ID != id || r.Action.Why != "interrupted" || r.Action.Status != "completed" || r.Ready != 1 || calls["create"] != 1 || calls["lookup"] != 1 {
		t.Fatal(r, r.Action, calls)
	}
	// A client may also die between recording a request and claiming it.
	next := e.Policy.Warm.warmRequest(1)
	if _, err := e.Submit(ctx, next, true); err != nil {
		t.Fatal(err)
	}
	r = warm(t, e)
	warmHas(t, r, "resume")
	if r.Action.ID != next.ID || r.Ready != 2 || calls["create"] != 2 {
		t.Fatal(r, r.Action, calls)
	}
	// The same for a retirement that was sent.
	*now = now.Add(2 * time.Hour)
	lose = "destroy"
	var retired string
	for range 3 {
		if r = warm(t, e); r.Action != nil && r.Action.Kind == "retire" {
			retired = r.Action.ID
			break
		}
	}
	stall(t, e, retired, "running")
	*now = now.Add(8 * time.Minute)
	r = warm(t, e)
	warmHas(t, r, "reconcile")
	if r.Action.ID != retired || calls["destroy"] != 1 || calls["check_archive"] != 1 || r.Cleanup != 1 {
		t.Fatal(r, r.Action, calls)
	}
}

// With a manager only the manager continues it.
func TestWarmClientLeavesManagerWork(t *testing.T) {
	e, now := warmLab(t)
	e.Policy.Manager = &Manager{ID: "lab", FailoverSeconds: 30}
	if err := e.update(func(s *State) error {
		s.Owner, s.Heartbeat = "other", e.now().Add(time.Hour)
		s.Leadership.Epoch = 1
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	req := e.Policy.Warm.warmRequest(0)
	if _, err := e.Submit(ctx, req, true); err != nil {
		t.Fatal(err)
	}
	warmHas(t, warm(t, e), "")
	stall(t, e, req.ID, "running")
	*now = now.Add(time.Hour)
	warmHas(t, warm(t, e), "", "operation_in_progress")
}

// A probe only reads. One lost answer must not hold a place for ever, nor buy
// another machine.
func TestWarmReadsLostProbeAgain(t *testing.T) {
	e, now := warmLab(t)
	fill(t, e)
	name := e.WarmCandidates(state(t, e))[0]
	probes := 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "observe" {
			if probes++; probes == 1 {
				return problem("uncertain", "invalid_receipt")
			}
		}
		return e.simulate(c)
	}
	submit(t, e, Request{ID: "probe", Action: "health", Name: name, Generation: 1}, "uncertain")
	r := warm(t, e)
	warmHas(t, r, "", "operation_unresolved")
	if r.Ready != 1 || r.Occupied != 2 {
		t.Fatal(r)
	}
	*now = now.Add(5 * time.Minute)
	r = warm(t, e)
	warmHas(t, r, "reconcile")
	if r.Action.ID != "probe" || r.Action.Status != "completed" || probes != 2 || slices.Contains(r.Blockers, "operation_unresolved") {
		t.Fatal(r, r.Action, probes)
	}
}

// A price of zero says nothing about quota. The count still limits it, and a
// task that ends with its turn is neither a machine nor a creation of one.
func TestWarmDailyCreations(t *testing.T) {
	e, now := warmLab(t)
	e.Policy.Warm.MaxCreationsPerDay = 3
	for _, id := range []string{"turn-1", "turn-2", "turn-3"} {
		submit(t, e, Request{ID: id, Action: "create", Name: id, Provider: "openai", Profile: "pilot", File: e.Policy.Warm.File}, "completed")
	}
	r := warm(t, e)
	if r.Ready != 1 || r.Occupied != 1 || len(r.Machines) != 1 || r.Cost.Created != 4 || r.Cost.CloudCreated != 1 || r.Cost.Basis != "declared" {
		t.Fatal(r, r.Cost)
	}
	if !slices.Contains(r.Rotation.Obstacles, "daily_creations") {
		t.Fatal(r.Rotation)
	}
	warm(t, e)
	first := r.Machines[0].Born
	*now = now.Add(2 * time.Hour)
	for range 8 {
		r = warm(t, e)
	}
	warmHas(t, r, "", "daily_creations_exceeded")
	if r.Cost.CloudCreated != 3 || slices.Contains(r.Blockers, "daily_budget_exceeded") || !r.NextAttempt.Equal(first.Add(24*time.Hour)) {
		t.Fatal(r, r.Cost)
	}
	// Admission checks it again, for a request accepted before the limit.
	next := e.Policy.Warm.warmRequest(3)
	if _, err := e.Submit(ctx, next, true); err != nil {
		t.Fatal(err)
	}
	if o, err := e.drive(ctx, next.ID, false); err != nil || o.Status != "blocked" {
		t.Fatal(o, err)
	}
	*now = first.Add(24 * time.Hour)
	warmHas(t, warm(t, e), "resume")
}

func TestWarmZeroPriceIsReported(t *testing.T) {
	e, _ := warmLab(t)
	e.Simulated = false
	has := func() bool {
		_, r := e.warmForecast(state(t, e), e.Policy.Warm, nil)
		return slices.Contains(r.Obstacles, "cost_not_limiting")
	}
	if !has() {
		t.Fatal("unlimited rotation not reported")
	}
	e.Policy.Warm.MaxCreationsPerDay = 100
	if has() {
		t.Fatal("limited")
	}
	e.Policy.Warm.MaxCreationsPerDay = 0
	warmPrice(e, 1, 100)
	if has() {
		t.Fatal("priced")
	}
}

// Draining ends with nothing left, and never at the cost of running work.
func TestWarmDrain(t *testing.T) {
	e, now := warmLab(t)
	warmPool(e)
	fill(t, e)
	busy := warmWork(t, e, "work")
	if _, err := e.Submit(ctx, e.Policy.Warm.warmRequest(2), true); err != nil {
		t.Fatal(err)
	}
	e.Policy.Warm.Drain = true
	created := len(state(t, e).Generations)
	if len(e.WarmCandidates(state(t, e))) != 0 {
		t.Fatal("a draining reserve offers machines")
	}
	if _, ok := e.warmCheck(state(t, e), "late"); ok {
		t.Fatal("a draining reserve buys a check")
	}
	r := warm(t, e)
	warmHas(t, r, "cancel", "draining")
	if r.Target != 0 {
		t.Fatal(r)
	}
	r = warm(t, e)
	warmHas(t, r, "retire", "draining")
	if r.Action.Why != "draining" || r.Action.Name == busy {
		t.Fatal(r.Action)
	}
	r = warm(t, e)
	warmHas(t, r, "", "draining")
	if r.Working != 1 || r.Occupied != 1 {
		t.Fatal(r)
	}
	// Losing the approval or the price does not stop it.
	d := e.Policy.Providers["anthropic"]
	d.Cost = nil
	e.Policy.Providers["anthropic"] = d
	e.Policy.Warm.File = "/absent/pilot.yaml"
	zero := 0
	warmEnd(t, e, "work", "succeeded", &zero)
	warmHas(t, warm(t, e), "retire")
	r = warm(t, e)
	if r.Occupied != 0 || len(r.Blockers) != 0 || r.Action != nil || len(state(t, e).Generations) != created {
		t.Fatal(r)
	}
	*now = now.Add(48 * time.Hour)
	warmHas(t, warm(t, e), "")
}

// A check accepted before the drain is not paid after it.
func TestWarmDrainWithdrawsCheck(t *testing.T) {
	e, now := warmLab(t)
	warmPool(e)
	fill(t, e)
	*now = now.Add(6 * time.Minute)
	req, ok := e.warmCheck(state(t, e), "work")
	if !ok {
		t.Fatal("no check")
	}
	if _, err := e.Submit(ctx, req, true); err != nil {
		t.Fatal(err)
	}
	e.Policy.Warm.Drain = true
	o, err := e.drive(ctx, req.ID, false)
	if err != nil || o.Status != "failed" || o.Reason != "warm_check_withdrawn" {
		t.Fatal(o, err)
	}
	warmHas(t, warm(t, e), "retire")
}

// Someone may be using a machine in foreign_use, even while draining.
func TestWarmDrainWaitsForForeignUse(t *testing.T) {
	e, now := warmLab(t)
	fill(t, e)
	name := e.WarmCandidates(state(t, e))[0]
	*now = now.Add(6 * time.Minute)
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "observe" {
			return Reply{Version: 1, Status: "ok", Reason: "busy", ExternalID: c.ExternalID}
		}
		return e.simulate(c)
	}
	submit(t, e, Request{ID: "seen", Action: "health", Name: name, Generation: 1}, "failed")
	e.Policy.Warm.Drain = true
	for range 4 {
		warm(t, e)
	}
	if s := state(t, e); len(s.Machines) != 1 || s.Machines[name] == nil {
		t.Fatal(s.Machines)
	}
}

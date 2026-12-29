package control

import (
	"context"
	"slices"
	"testing"
	"time"
)

// Hold an observation open in the adapter callback. A new
// job must route around the pending health read; only its own valid proof
// lets the probed generation serve again.
func TestWarmPresenceAdmissionDuringRenewal(t *testing.T) {
	e, now := presenceLab(t)
	warmPool(e)
	e.Policy.CloudPool.VerifyOnDemand = false
	names := e.WarmCandidates(state(t, e))
	if len(names) != 2 {
		t.Fatal(names)
	}
	var checked string
	e.Invoke = func(run context.Context, c Call) Reply {
		if c.Action != "observe" || c.Name != names[0] {
			t.Fatalf("unexpected call: %s %s", c.Action, c.Name)
		}
		candidates := e.WarmCandidates(state(t, e))
		if !slices.Equal(candidates, names[1:]) {
			t.Fatal("incorrect candidates", candidates)
		}
		for _, dry := range []bool{true, false} {
			v, err := e.CloudRun(run, "during", []string{firstTask}, dry, time.Time{})
			if err != nil {
				t.Fatal(err)
			}
			if dry && v.(Plan).Name != names[1] || !dry && v.(JobReply).Name != names[1] {
				t.Fatal("selected probing machine", v)
			}
		}
		if _, err := e.CloudRun(run, "second", []string{firstTask}, false, time.Time{}); err != ErrBusy {
			t.Fatal("admitted without another ready machine", err)
		}
		checked = c.ID
		return observed(e, c)
	}
	_, err := e.submit(ctx, Request{ID: "probe-renewing", Action: "health", Name: names[0], Generation: 1}, false, true)
	if err != nil {
		t.Fatal(err)
	}
	s := state(t, e)
	if checked == "" || len(s.Jobs) != 1 || s.Jobs["during"].Name != names[1] || !slices.Equal(e.WarmCandidates(s), names[:1]) {
		t.Fatal("invalid routing after renewal", e.WarmCandidates(s), s.Jobs)
	}
	*now = now.Add(45 * time.Second)
	if _, err := e.CloudRun(ctx, "after", []string{firstTask}, false, time.Time{}); err != ErrBusy {
		t.Fatal("admitted expired proof", err)
	}
}

// A normal successful verify has no short-lived proof. Even an explicit
// workload grant must wait for a fresh observation on an opted-in reserve.
func TestWarmPresenceInitialAdmission(t *testing.T) {
	e, now := warmLab(t)
	warmPool(e)
	e.Policy.CloudPool.VerifyOnDemand = false
	e.Policy.Warm.MinReady = 1
	d := e.Policy.Providers["anthropic"]
	d.Supports = append(d.Supports, warmPresence)
	e.Policy.Providers["anthropic"] = d
	reads := 0
	e.Invoke = func(run context.Context, c Call) Reply {
		if c.Action != "observe" {
			return e.simulate(c)
		}
		reads++
		if reads == 1 {
			return problem("blocked", "observe_unavailable")
		}
		return observed(e, c)
	}
	r := warm(t, e)
	if r.Action == nil || r.Action.Status != "completed" || r.Unproven != 1 || r.Ready != 0 || reads != 1 {
		t.Fatalf("paid creation must survive missing observation: %+v", r)
	}
	name := r.Machines[0].Name
	args := []string{firstTask}
	e.Policy.CloudPool.Targets = []string{name}
	refuse := func(id string) {
		t.Helper()
		for _, dry := range []bool{true, false} {
			if _, err := e.CloudRun(ctx, id, args, dry, time.Time{}); err != ErrBusy {
				t.Fatalf("pool admitted %s, dry=%t: %v", id, dry, err)
			}
		}
		if _, err := e.RunJob(ctx, "compute", "pilot", name, id, args); err != ErrBusy {
			t.Fatalf("direct admission %s: %v", id, err)
		}
		if s := state(t, e); len(s.Jobs) != 0 || len(e.WarmCandidates(s)) != 0 {
			t.Fatal("job reserved without valid proof")
		}
	}
	refuse("silent")
	// Manual verification makes the phase ready but cannot replace health.
	submit(t, e, Request{ID: "manual", Action: "verify", Name: name, Generation: 1}, "completed")
	if m := state(t, e).Machines[name]; m.Phase != "ready" || m.PresenceUntil != nil {
		t.Fatal("unexpected baseline", m)
	}
	refuse("generic")
	if err := e.Tick(ctx, "owner"); err != nil {
		t.Fatal(err)
	}
	if r, err := e.CloudRun(ctx, "fresh", args, true, time.Time{}); err != nil || r.(Plan).Name != name || reads != 2 {
		t.Fatal(r, err, reads)
	}
	*now = now.Add(45 * time.Second)
	refuse("fresh")
	if err := e.update(func(s *State) error {
		unbounded := s.Machines[name].Observed.Add(time.Minute + time.Nanosecond)
		s.Machines[name].PresenceUntil = &unbounded
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	refuse("unbounded")
}

func TestWarmPresencePaidVerifyRequiresSeparateRead(t *testing.T) {
	e, now := presenceLab(t)
	warmPool(e)
	*now = now.Add(time.Minute)
	var calls []string
	e.Invoke = func(_ context.Context, c Call) Reply {
		calls = append(calls, c.Action)
		if c.Action == "observe" {
			r := observed(e, c)
			r.ProbeID = "another-probe"
			return r
		}
		return e.simulate(c)
	}
	for range 2 {
		if _, err := e.CloudRun(ctx, "payer", []string{firstTask}, false, time.Time{}); err != ErrBusy {
			t.Fatal(err)
		}
	}
	if len(state(t, e).Jobs) != 0 || !slices.Equal(calls, []string{"verify", "observe"}) {
		t.Fatal("paid twice or assigned on generic verify", calls)
	}
	s := state(t, e)
	paid := s.Operations[provisionID("payer")].Name
	if q, ok := e.warmCheck(s, "other"); !ok || q.Name == paid {
		t.Fatal("offered a second paid verification on a claimed generation", q)
	}
	e.Invoke = nil
	if err := e.Tick(ctx, "owner"); err != nil {
		t.Fatal(err)
	}
	result, err := e.CloudRun(ctx, "payer", []string{firstTask}, false, time.Time{})
	if err != nil || result.(JobReply).Status != "running" {
		t.Fatal(result, err)
	}
	*now = now.Add(time.Minute)
	result, err = e.CloudRun(ctx, "payer", []string{firstTask}, false, time.Time{})
	if err != nil || result.(JobReply).Status != "succeeded" || len(state(t, e).Jobs) != 1 {
		t.Fatal("lost original receipt after proof expired", result, err)
	}
}

func TestWarmPresenceDeadlineAfterReservation(t *testing.T) {
	e, now := presenceLab(t)
	warmPool(e)
	s := state(t, e)
	m := s.Machines[e.WarmCandidates(s)[0]]
	args := []string{firstTask}
	j := Job{Mode: "compute", Profile: "pilot", Intent: cloudIntent("pilot", m.Name, args), Updated: *now,
		JobReply:      JobReply{JobIdentity: jobIdentity(m, "before-send"), Status: "uncertain", Reason: "submission_pending"},
		dispatchUntil: m.PresenceUntil}
	if err := e.update(func(s *State) error { s.Jobs = map[string]Job{j.ID: j}; return nil }); err != nil {
		t.Fatal(err)
	}
	*now = *m.PresenceUntil
	reply, err := e.exchangeJob(ctx, j, "submit", args)
	if err != nil || reply.Status != "blocked" || reply.Reason != "observation_expired" {
		t.Fatal(reply, err)
	}
	repeat, err := e.CloudRun(ctx, j.ID, args, false, time.Time{})
	if err != nil || repeat.(JobReply).Status != "blocked" || state(t, e).busy(j.Name) {
		t.Fatal(repeat, err)
	}
}

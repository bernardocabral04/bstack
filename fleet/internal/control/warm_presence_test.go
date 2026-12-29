package control

import (
	"context"
	"slices"
	"sync/atomic"
	"testing"
	"time"
)

func TestWarmPresenceSurvivesSlowReplacement(t *testing.T) {
	e, start := presenceLab(t)
	names := e.WarmCandidates(state(t, e))
	e.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3}
	e = elected(t, e, nil)
	var seconds atomic.Int64
	e.Now = func() time.Time { return start.Add(time.Duration(seconds.Load()) * time.Second) }
	renewed := make(chan string, 4)
	creates := 0
	e.Invoke = func(run context.Context, c Call) Reply {
		switch c.Action {
		case "observe":
			r := observed(e, c)
			if c.Name == names[0] {
				r.Status, r.Reason = "blocked", "t3_stopped"
			}
			if seconds.Load() != 0 && c.Name == names[1] {
				renewed <- c.Name
				// Hold this observation open until the creation receipt is
				// durable. A slow probe must not delay recording a paid call.
				id := e.Policy.Warm.warmRequest(2).ID
				for {
					s, err := e.readManager(run)
					if err != nil {
						t.Error(err)
						break
					}
					if op := s.Operations[id]; op != nil && op.Receipt != nil {
						break
					}
					select {
					case <-run.Done():
						t.Error("creation receipt not saved until observer finished")
						return problem("uncertain", "receipt_missing")
					case <-time.After(50 * time.Millisecond):
					}
				}
			}
			return r
		case "create", "bootstrap":
			if c.Action == "create" {
				creates++
			}
			// Each read lasts 45s. Force a renewal during each of two
			// consecutive provider calls, without a 70 second sleep.
			seconds.Add(35)
			select {
			case name := <-renewed:
				if name != names[1] {
					t.Fatalf("unexpected probe on %s", name)
				}
			case <-run.Done():
				t.Fatal("no renewal while waiting for", c.Action)
			}
		}
		return e.simulate(c)
	}
	run, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	if err := e.Tick(run, e.leader.Writer); err != nil {
		t.Fatal(err)
	}
	s := state(t, e)
	m := s.Machines[names[1]]
	if creates != 1 || seconds.Load() != 70 || m.PresenceUntil == nil || !m.PresenceUntil.Equal(e.now().Add(45*time.Second)) ||
		!slices.Contains(e.WarmCandidates(s), m.Name) {
		t.Fatalf("lost survivor, creates=%d, now=%s, valid until %v", creates, e.now(), m.PresenceUntil)
	}
	probes := 0
	for _, op := range s.Operations {
		if !terminal(op) {
			t.Fatalf("unfinished %s: %s", op.ID, op.Status)
		}
		if op.Name == m.Name && op.AutomaticProbe && op.Status == "completed" {
			probes++
		}
	}
	if probes < 3 {
		t.Fatalf("only %d durable checks", probes)
	}
}

func TestWarmPresenceParallelClaimRestricted(t *testing.T) {
	e, _ := presenceLab(t)
	e.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3}
	e = elected(t, e, nil)
	s := state(t, e)
	survivor := e.Policy.Warm.warmRequest(0).Name
	filling := s.Operations[e.Policy.Warm.warmRequest(1).ID]
	filling.Pending = &Call{Action: "bootstrap"}
	filling.Status, filling.Epoch, filling.Until = "running", e.leader.Epoch, e.now().Add(time.Minute)
	req := Request{ID: "probe-1", Action: "health", Name: survivor, Generation: 1}
	plan, err := e.plan(s, req)
	if err != nil {
		t.Fatal(err)
	}
	probe := Operation{AutomaticProbe: true, Plan: plan}
	if !e.parallelPresence(s, &probe, filling, e.now()) {
		t.Fatal("eligible presence refused")
	}
	for i, change := range []func(*Operation, *Operation){
		func(p, f *Operation) { p.AutomaticProbe = false },
		func(p, f *Operation) { p.Action = "recover" },
		func(p, f *Operation) { p.Steps = []string{"observe", "recover"} },
		func(p, f *Operation) { p.Pending = &Call{Action: "observe"} },
		func(p, f *Operation) { p.Generation++ },
		func(p, f *Operation) { p.Name = f.Name },
		func(p, f *Operation) { f.Epoch++ },
		func(p, f *Operation) { f.Until = e.now() },
		func(p, f *Operation) { f.JobIntent = "" },
		func(p, f *Operation) { f.Pending = &Call{Source: &Endpoint{}} },
	} {
		p, f := probe, *filling
		change(&p, &f)
		if e.parallelPresence(s, &p, &f, e.now()) {
			t.Fatalf("case %d admitted", i)
		}
	}
	e.Policy.Warm = nil
	if e.parallelPresence(s, &probe, filling, e.now()) {
		t.Fatal("withdrawn policy admitted")
	}
}

func presenceLab(t *testing.T) (*Engine, *time.Time) {
	t.Helper()
	e, now := warmLab(t)
	d := e.Policy.Providers["anthropic"]
	d.Supports = append(d.Supports, warmPresence)
	e.Policy.Providers["anthropic"] = d
	fill(t, e)
	return e, now
}

func observed(e *Engine, c Call) Reply {
	r := e.simulate(c)
	r.ProbeID, r.Reason, r.Expires = c.ID, "verified", e.now().Add(45*time.Second)
	return r
}

func TestWarmPresenceBoundToLiveGeneration(t *testing.T) {
	e, now := presenceLab(t)
	names := e.WarmCandidates(state(t, e))
	other := create("unrelated")
	submit(t, e, other, "completed")
	for i, change := range []func(*Reply){
		func(r *Reply) { r.ProbeID = "stale" },
		func(r *Reply) { r.Verified = false },
		func(r *Reply) { r.BootID = "old-boot" },
		func(r *Reply) { r.ExternalID = "" },
		func(r *Reply) { r.EnvironmentID = "other" },
		func(r *Reply) { r.Expires = *now },
		func(r *Reply) { r.Expires = now.Add(time.Hour) },
		func(r *Reply) { r.Status = "ok" },
		func(r *Reply) { r.Reason = "archived" },
	} {
		calls := 0
		e.Invoke = func(_ context.Context, c Call) Reply {
			if c.Action != "observe" || !slices.Contains(names, c.Name) {
				t.Fatalf("unexpected call: %s %s", c.Action, c.Name)
			}
			calls++
			r := observed(e, c)
			r.Status, r.Reason = "blocked", "t3_stopped"
			change(&r)
			return r
		}
		if err := e.Tick(ctx, "owner"); err != nil {
			t.Fatal(err)
		}
		r := warm(t, e)
		if calls != 2 || r.Action != nil || r.Ready != 0 || r.Unproven != 2 || r.Occupied != 2 {
			t.Fatal(i, calls, r)
		}
	}
	e.Invoke = func(_ context.Context, c Call) Reply { return observed(e, c) }
	if err := e.Tick(ctx, "owner"); err != nil {
		t.Fatal(err)
	}
	if len(e.WarmCandidates(state(t, e))) != 2 {
		t.Fatal("presence not restored")
	}
	*now = now.Add(45 * time.Second)
	if r := warm(t, e); r.Ready != 0 || r.Unproven != 2 || r.Action != nil {
		t.Fatal(r)
	}
}

func TestWarmPresenceTickReplacesOnlyOnce(t *testing.T) {
	e, _ := presenceLab(t)
	e.Policy.Warm.MaxCreationsPerDay = 3
	names := e.WarmCandidates(state(t, e))
	stopped := names[:1]
	created, retired := 0, 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		switch c.Action {
		case "observe":
			r := observed(e, c)
			if slices.Contains(stopped, c.Name) {
				r.Status, r.Reason = "blocked", "t3_stopped"
			}
			return r
		case "destroy":
			retired++
			return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
		case "create":
			created++
		}
		return e.simulate(c)
	}
	for i := range 6 {
		if i == 2 {
			stopped = names
		}
		if err := e.Tick(ctx, "owner"); err != nil {
			t.Fatal(err)
		}
		r, err := e.Warm(ctx, false)
		if err != nil || r.Occupied != 3 || created != 1 {
			t.Fatal(r, err, created)
		}
		if i == 1 && (r.Ready != 2 || r.Cleanup != 1) || i > 2 && (r.Ready != 1 || r.Cleanup != 2 || retired != 2 ||
			!slices.Contains(r.Blockers, "max_machines") || !slices.Contains(r.Blockers, "cleanup_pending")) {
			t.Fatal(i, r, retired)
		}
	}
}

func TestWarmPresenceExpiredStopCannotAuthorizeReplacement(t *testing.T) {
	e, now := presenceLab(t)
	names := e.WarmCandidates(state(t, e))
	name := names[0]
	e.Invoke = func(_ context.Context, c Call) Reply {
		r := observed(e, c)
		r.Status, r.Reason = "blocked", "t3_stopped"
		return r
	}
	submit(t, e, Request{ID: "read", Action: "health", Name: name, Generation: 1}, "failed")
	if r, err := e.Warm(ctx, false); err != nil || r.Action == nil || r.Action.Kind != "create" {
		t.Fatal(r, err)
	}
	*now = now.Add(time.Minute)
	// Both initial probe receipts have expired. Renew the survivor only.
	e.Invoke = nil
	submit(t, e, Request{ID: "renew", Action: "health", Name: names[1], Generation: 1}, "completed")
	if r := warm(t, e); r.Action != nil || r.Unproven != 1 || r.Ready != 1 || r.Occupied != 2 {
		t.Fatal(r)
	}
}

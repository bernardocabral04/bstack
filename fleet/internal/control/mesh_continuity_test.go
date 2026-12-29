package control

import (
	"context"
	"strings"
	"testing"
	"time"

	"fleet/internal/profile"
)

// quad: four admitted machines and twelve proven directions, written in one
// commit, with a clock the test moves. The adapter answers from memory.
func quad(t *testing.T) (*Engine, *time.Time) {
	t.Helper()
	e := lab(t)
	now := e.now()
	e.Now = func() time.Time { return now }
	if err := e.update(func(s *State) error {
		names := []string{"alpha", "beta", "gamma", "delta"}
		for i, n := range names {
			s.Generations[n] = 1
			s.Machines[n] = &Machine{Endpoint: Endpoint{Name: n, Generation: 1, Provider: "anthropic", ExternalID: "ext-" + n, EnvironmentID: "env-" + n, Port: 19000 + i},
				BootID: "boot-" + n, Phase: "ready", Observed: now, Managed: true, Profile: profile.Profile{Name: "default", Peers: "fleet", Scope: "full-access"}}
		}
		for k, l := range e.desired(s) {
			l.Verified, l.Checked, l.Expires = true, now, now.Add(time.Hour)
			s.Links[k] = l
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if n := len(state(t, e).Links); n != 12 {
		t.Fatal(n)
	}
	e.Invoke = func(_ context.Context, c Call) Reply { return answer(e, c) }
	return e, &now
}

func answer(e *Engine, c Call) Reply {
	r := Reply{Version: 1, Status: "ok", Verified: true}
	if c.Source != nil {
		if c.Action != "revoke" {
			r.Expires = e.now().Add(time.Hour)
		}
	} else if c.Endpoint != nil {
		r.ExternalID, r.EnvironmentID, r.BootID = c.ExternalID, c.EnvironmentID, "boot-"+c.Name
	}
	return r
}

func ticks(t *testing.T, e *Engine, now *time.Time, minutes int) {
	t.Helper()
	for i := 0; i < minutes; i += 2 {
		*now = now.Add(2 * time.Minute)
		if err := e.Tick(ctx, "owner"); err != nil {
			t.Fatal(i, err)
		}
	}
}

func touches(key, name string) bool {
	return strings.HasPrefix(key, name+".") || strings.Contains(key, ">"+name+".")
}

// The machine being retired goes silent, lies about its identity or drops the
// call. It can delay only the three cuts that need its own answer. The other
// three complete at once, and the six survivors outlive their session.
func TestRetiredMachineCannotHoldTheMesh(t *testing.T) {
	for _, bad := range []Reply{problem("uncertain", "destination_unreachable"), problem("blocked", "identity_mismatch"),
		problem("blocked", "cancellation_unconfirmed"), problem("failed", "busy"), {Version: 9}} {
		t.Run(bad.Status+bad.Reason, func(t *testing.T) {
			e, now := quad(t)
			away := true
			cut, renewed, tries := map[string]int{}, map[string]int{}, 0
			e.Invoke = func(_ context.Context, c Call) Reply {
				if c.Source == nil {
					return answer(e, c)
				}
				k := edgeKey(*c.Source, *c.Destination)
				if c.Destination.Name == "delta" && away {
					tries++
					return bad
				}
				if c.Action == "revoke" {
					cut[k]++
				}
				if c.Action == "renew" {
					renewed[k]++
				}
				return answer(e, c)
			}
			o := submit(t, e, Request{ID: "retire", Action: "destroy", Name: "delta", Generation: 1}, "blocked")
			if o.Reason != "cancellation_unconfirmed" || len(cut) != 3 || cut["delta.1>alpha.1"] != 1 || cut["delta.1>beta.1"] != 1 || cut["delta.1>gamma.1"] != 1 {
				t.Fatal(o.Reason, cut)
			}
			if bad.Status != "uncertain" {
				return // every refusal leaves the same record; one of them runs the clock
			}
			ticks(t, e, now, 70)
			s := state(t, e)
			live := 0
			for k, l := range s.Links {
				if touches(k, "delta") {
					if !l.CancellationPending || l.Verified {
						t.Fatal("pending cut lost", k, l)
					}
					continue
				}
				if live++; !fresh(l, l, *now) || renewed[k] < 1 || cut[k] != 0 {
					t.Fatal("survivor", k, l, renewed[k], cut[k])
				}
			}
			if live != 6 || len(s.Links) != 9 || s.Machines["delta"] == nil {
				t.Fatal(live, len(s.Links))
			}
			// One attempt per direction every five minutes at most.
			if tries < 6 || tries > 3+3*14 {
				t.Fatal("attempts", tries)
			}
			// The machine answers again: the cuts finish without a new decision
			// and the removal can be resumed.
			away = false
			ticks(t, e, now, 12)
			if n := len(state(t, e).Links); n != 6 {
				t.Fatal("after return", n)
			}
			if o, err := e.Resume(ctx, "retire"); err != nil || o.Status != "completed" {
				t.Fatal(o, err)
			}
		})
	}
}

// An unanswered provider call on one machine says nothing about the others.
func TestUnansweredCreationDoesNotStopExpiryOrRenewal(t *testing.T) {
	e, now := quad(t)
	// quad supplies an in-memory adapter, so route the injected fault to the
	// simulator while keeping the twelve synthetic links in memory.
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "create" {
			return e.simulate(c)
		}
		return answer(e, c)
	}
	r := create("epsilon")
	r.Fault = "lost-reply"
	submit(t, e, r, "uncertain")
	ticks(t, e, now, 70)
	s := state(t, e)
	if len(s.Links) != 12 {
		t.Fatal(len(s.Links))
	}
	for k, l := range s.Links {
		if !fresh(l, l, *now) {
			t.Fatal(k, l)
		}
	}
	if s.Operations[r.ID].Status != "uncertain" {
		t.Fatal(s.Operations[r.ID])
	}
}

// A renewal without an answer is settled by asking again. It is neither
// linked a second time nor allowed to stop the other eleven.
func TestInterruptedRenewalSettlesAlone(t *testing.T) {
	e, now := quad(t)
	const sick = "alpha.1>beta.1"
	failures, after, renewed := 1, []string{}, map[string]int{}
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Source != nil {
			k := edgeKey(*c.Source, *c.Destination)
			if k == sick && c.Action == "renew" && failures > 0 {
				failures--
				return problem("uncertain", "link_unconfirmed")
			}
			if k == sick && failures == 0 {
				after = append(after, c.Action)
			}
			if c.Action == "renew" {
				renewed[k]++
			}
		}
		return answer(e, c)
	}
	// The first renewal is due four minutes before the end of the hour and the
	// cut one minute before it. The second attempt has to fit in between.
	ticks(t, e, now, 58)
	if failures != 0 || len(after) != 1 || after[0] != "renew" {
		t.Fatal("not settled before its cutoff", failures, after)
	}
	ticks(t, e, now, 10)
	for k, l := range state(t, e).Links {
		if !fresh(l, l, *now) {
			t.Fatal(k, l)
		}
	}
	if len(state(t, e).Links) != 12 || len(renewed) != 12 {
		t.Fatal(len(state(t, e).Links), len(renewed))
	}
	for _, a := range after {
		if a == "link" || a == "revoke" {
			t.Fatal(after)
		}
	}
}

// One direction can never be renewed. Only that one is cut at its end.
func TestExpiryIsSelective(t *testing.T) {
	e, now := quad(t)
	const dead = "beta.1>gamma.1"
	cut := []string{}
	revoked := false
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Source != nil {
			k := edgeKey(*c.Source, *c.Destination)
			if c.Action == "revoke" {
				cut = append(cut, k)
				revoked = revoked || k == dead
			} else if k == dead {
				if revoked {
					return problem("blocked", "direction_revoked")
				}
				return problem("failed", "proof_unreachable")
			}
		}
		return answer(e, c)
	}
	ticks(t, e, now, 70)
	s := state(t, e)
	if len(cut) != 1 || cut[0] != dead || len(s.Links) != 11 {
		t.Fatal(cut, len(s.Links))
	}
	for k, l := range s.Links {
		if !fresh(l, l, *now) {
			t.Fatal(k, l)
		}
	}
}

// State left by an earlier version, or by a manager that died during a call,
// is released without a second person and without trusting the direction.
func TestOldEdgeOperationsAreReleased(t *testing.T) {
	e, now := quad(t)
	if err := e.update(func(s *State) error {
		l := s.Links["gamma.1>delta.1"]
		c := edgeCall(&Operation{Plan: Plan{Request: Request{ID: "old"}}}, "revoke", l)
		s.Operations["old"] = &Operation{Plan: Plan{Request: Request{ID: "old", Action: "mesh-expire", Name: "mesh"}, Steps: []string{"mesh-expire"}},
			Stage: "mesh-expire", Status: "uncertain", Reason: "manual_reconciliation_required", Pending: &c}
		s.Operations["held"] = &Operation{Plan: Plan{Request: Request{ID: "held", Action: "mesh-reconcile", Name: "mesh"}, Steps: []string{"mesh-reconcile"}},
			Stage: "mesh-reconcile", Status: "blocked", Reason: "cancellation_unconfirmed"}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	ticks(t, e, now, 20)
	s := state(t, e)
	if s.Operations["old"].Status != "failed" || s.Operations["held"].Status != "failed" {
		t.Fatal(s.Operations["old"], s.Operations["held"])
	}
	// The interrupted cut was finished before the direction came back.
	if l, ok := s.Links["gamma.1>delta.1"]; ok && l.CancellationPending || len(s.Links) < 11 {
		t.Fatal(l, len(s.Links))
	}
}

func TestVerifyCoversTheWholeMatrix(t *testing.T) {
	e, _ := quad(t)
	seen := map[string]bool{}
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Source != nil {
			k := edgeKey(*c.Source, *c.Destination)
			seen[k] = true
			if k == "alpha.1>beta.1" {
				return problem("failed", "capability_denied")
			}
		}
		return answer(e, c)
	}
	o := submit(t, e, Request{ID: "prove", Action: "mesh-verify", Name: "mesh"}, "failed")
	if len(seen) != 12 || len(o.Warnings) != 1 || o.Warnings[0] != "capability_denied:alpha.1>beta.1" || o.Reason != "direction_failed" {
		t.Fatal(len(seen), o.Warnings, o.Reason)
	}
	if s := state(t, e); s.Links["alpha.1>beta.1"].Verified || !s.Links["beta.1>alpha.1"].Verified {
		t.Fatal(s.Links)
	}
}

// A direction waiting for its cut was not proven, so the matrix is not whole.
func TestVerifyReportsAPendingCut(t *testing.T) {
	for _, age := range []time.Duration{0, meshRetry} {
		e, now := quad(t)
		if err := e.update(func(s *State) error {
			l := s.Links["alpha.1>beta.1"]
			l.CancellationPending, l.Verified, l.Checked = true, false, now.Add(-age)
			s.Links["alpha.1>beta.1"] = l
			return nil
		}); err != nil {
			t.Fatal(err)
		}
		o := submit(t, e, Request{ID: "prove", Action: "mesh-verify", Name: "mesh"}, "failed")
		if o.Reason != "cancellation_unconfirmed" || len(o.Checked) != 11 {
			t.Fatal(age, o.Reason, len(o.Checked))
		}
	}
}

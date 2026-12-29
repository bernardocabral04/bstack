package control

import (
	"context"
	"testing"
	"time"
)

// RC27: the adapter caps each T3 session well inside one long grant
// (sessionSeconds). The coordinator alone must keep all twelve directions alive
// across several session lifetimes, without a new link, a revocation or a
// policy change, and then cut only the six directions of a retired machine.
func TestAutonomousRenewalWithinOneGrant(t *testing.T) {
	e := lab(t)
	names := []string{"alpha", "beta", "gamma", "delta"}
	providers := []string{"anthropic", "openai", "anthropic", "openai"}
	for i, n := range names {
		r := create(n)
		r.Provider = providers[i]
		submit(t, e, r, "completed")
	}
	const session = 12 * time.Minute
	now := e.now()
	e.Now = func() time.Time { return now }
	calls := map[string]int{}
	renewed := map[string]int{}
	cut := map[string]bool{}
	grantEnd := now.Add(75 * time.Minute)
	e.Invoke = func(_ context.Context, c Call) Reply {
		r := e.simulate(c)
		if c.Source == nil {
			return r
		}
		calls[c.Action]++
		key := edgeKey(*c.Source, *c.Destination)
		switch c.Action {
		case "renew":
			renewed[key]++
			fallthrough
		case "link", "verify":
			r.Expires = now.Add(session)
			if grantEnd.Before(r.Expires) {
				r.Expires = grantEnd
			}
		case "revoke":
			cut[key] = true
		}
		return r
	}
	// The existing simulated links last one hour. Replace them through the
	// normal reconciliation with capped sessions, as a first link would be.
	submit(t, e, Request{ID: "mesh-verify", Action: "mesh-verify", Name: "mesh"}, "completed")
	s := state(t, e)
	if len(s.Links) != 12 || e.Mesh(s)["expected"] != 12 {
		t.Fatal(len(s.Links))
	}
	policy := e.Policy
	links := calls["link"]
	for step := 0; step < 50; step++ {
		now = now.Add(time.Minute)
		if err := e.Tick(ctx, "owner"); err != nil {
			t.Fatal(step, err)
		}
		for k, l := range state(t, e).Links {
			if !fresh(l, l, now) {
				t.Fatal("link lapsed", step, k)
			}
		}
	}
	if calls["link"] != links || calls["revoke"] != 0 || len(renewed) != 12 {
		t.Fatal(calls, len(renewed))
	}
	for k, n := range renewed {
		if n < 4 {
			t.Fatal("too few autonomous rotations", k, n)
		}
	}
	if e.Policy.Version != policy.Version || len(e.Policy.Profiles) != len(policy.Profiles) {
		t.Fatal("policy changed")
	}

	// The grant ends: rotation can no longer extend, and Fleet must cut instead
	// of linking again under the old authority.
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Source != nil {
			calls[c.Action]++
			switch c.Action {
			case "renew":
				return problem("blocked", "grant_limits_renewal")
			case "link":
				// The adapter is the authority: a revoked direction needs a newer grant.
				if !cut[edgeKey(*c.Source, *c.Destination)] {
					t.Fatal("relinked before the cut")
				}
				return problem("blocked", "direction_revoked")
			case "revoke":
				cut[edgeKey(*c.Source, *c.Destination)] = true
			}
		}
		return e.simulate(c)
	}
	for now.Before(grantEnd) {
		now = now.Add(time.Minute)
		if err := e.Tick(ctx, "owner"); err != nil {
			t.Fatal(err)
		}
	}
	if len(state(t, e).Links) != 0 || len(cut) != 12 {
		t.Fatal(len(state(t, e).Links), len(cut))
	}
}

// Retiring one of four machines cuts exactly its six directions. The six
// between the others keep their session: no revoke, no relink.
func TestRetirementCutsSixAndKeepsSix(t *testing.T) {
	e := lab(t)
	names := []string{"alpha", "beta", "gamma", "delta"}
	providers := []string{"anthropic", "openai", "anthropic", "openai"}
	for i, n := range names {
		r := create(n)
		r.Provider = providers[i]
		submit(t, e, r, "completed")
	}
	before := state(t, e).Links
	if len(before) != 12 {
		t.Fatal(len(before))
	}
	touched := map[string]string{}
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Source != nil {
			touched[edgeKey(*c.Source, *c.Destination)] = c.Action
		}
		return e.simulate(c)
	}
	submit(t, e, Request{ID: "retire-delta", Action: "destroy", Name: "delta", Generation: 1}, "completed")
	after := state(t, e).Links
	if len(after) != 6 || len(touched) != 6 {
		t.Fatal(len(after), touched)
	}
	for k, action := range touched {
		l := before[k]
		if action != "revoke" || l.Source.Name != "delta" && l.Destination.Name != "delta" {
			t.Fatal("unexpected edge effect", k, action)
		}
	}
	for k, l := range after {
		if related(l, "delta") || l != before[k] {
			t.Fatal("survivor changed", k)
		}
	}
	if s := state(t, e); e.Mesh(s)["expected"] != 6 || len(e.Mesh(s)["missing"].([]string)) != 0 {
		t.Fatal(e.Mesh(s))
	}
}

func TestLateVerificationBeforeRenewal(t *testing.T) {
	e := lab(t)
	now := e.now()
	l := Link{Checked: now, Verified: true, Expires: now.Add(100 * time.Second)}
	if !e.renewSoon(l, now) || e.renewSoon(l, now.Add(40*time.Second)) {
		t.Fatal("late verification must allow renewal before the cutoff only")
	}
	l.RenewalLimited = true
	if e.renewSoon(l, now) {
		t.Fatal("grant limit ignored")
	}
}

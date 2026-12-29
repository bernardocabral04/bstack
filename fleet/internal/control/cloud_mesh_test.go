package control

import (
	"context"
	"slices"
	"testing"
	"time"
)

func TestReadyRequiresOneFullMesh(t *testing.T) {
	e := readyLab(t)
	if err := e.update(func(s *State) error {
		s.Machines["delta"].Profile.Peers = "isolated"
		for k, l := range s.Links {
			if related(l, "delta") {
				delete(s.Links, k)
			}
		}
		l := s.Links["alpha.1>beta.1"]
		l.Scope = "auto"
		s.Links["alpha.1>beta.1"] = l
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	r := ready(t, e, 4)
	if r.Ready || r.Expected != 12 || r.Verified != 5 || !slices.Contains(r.Reasons, "peer_group_mismatch") || !slices.Contains(r.Reasons, "unsupported_scope") {
		t.Fatal(r)
	}
}

func TestCloudUncertainDoesNotExtendMeshGrant(t *testing.T) {
	e := readyLab(t)
	if err := e.update(func(s *State) error {
		s.Operations["waiting"] = &Operation{Plan: Plan{Request: Request{ID: "waiting", Action: "create", Name: "other"}}, Status: "uncertain", Pending: &Call{Action: "create"}}
		l := s.Links["alpha.1>beta.1"]
		l.Expires = e.now().Add(time.Second)
		s.Links["alpha.1>beta.1"] = l
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	calls := 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		calls++
		if c.Action != "revoke" || c.Source.Name != "alpha" || c.Destination.Name != "beta" {
			t.Fatal(c)
		}
		return e.simulate(c)
	}
	if err := e.meshPass(ctx); err != nil {
		t.Fatal(err)
	}
	s := state(t, e)
	if len(s.Links) != 11 || calls != 1 || s.Operations["waiting"].Pending == nil {
		t.Fatal(calls, s.Operations)
	}
}

// A failed cut is still outstanding. It must not be retried in a tight loop
// or delay the next renewal between two other machines.
func TestCloudMeshPendingCutDoesNotStarveRenewal(t *testing.T) {
	e := readyLab(t)
	now := e.now()
	e.Now = func() time.Time { return now }
	const cut = "alpha.1>beta.1"
	const renew = "gamma.1>delta.1"
	if err := e.update(func(s *State) error {
		l := s.Links[cut]
		l.Expires = now
		s.Links[cut] = l
		l = s.Links[renew]
		l.Expires = now.Add(100 * time.Second)
		s.Links[renew] = l
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	var calls []string
	e.Invoke = func(_ context.Context, c Call) Reply {
		k := edgeKey(*c.Source, *c.Destination)
		calls = append(calls, c.Action+":"+k)
		if k == cut {
			return problem("uncertain", "cut_timeout")
		}
		return Reply{Version: 1, Status: "ok", Verified: true, Expires: now.Add(time.Hour)}
	}
	for range 3 {
		if err := e.meshPass(ctx); err != nil {
			t.Fatal(err)
		}
	}
	s := state(t, e)
	if !slices.Equal(calls, []string{"revoke:" + cut, "renew:" + renew}) || !s.Links[cut].CancellationPending || !s.Links[renew].Expires.Equal(now.Add(time.Hour)) {
		t.Fatal(calls, s.Links)
	}
	now = now.Add(meshRetry)
	if err := e.meshPass(ctx); err != nil {
		t.Fatal(err)
	}
	if len(calls) != 3 || calls[2] != "revoke:"+cut {
		t.Fatal(calls)
	}
}

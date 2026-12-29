package control

import (
	"context"
	"slices"
	"testing"
	"time"

	"fleet/internal/profile"
)

// readyLab writes four admitted machines with a CPA grant each, twelve proven
// directions and a live coordinator. The adapter answers from memory.
func readyLab(t *testing.T) *Engine {
	t.Helper()
	e := lab(t)
	e.Policy.Mesh.Supports = []string{"renew", "preflight", cpaRevoke}
	now := e.now()
	r := renewals{Path: cpaPath(e, "cpa-renewal.json")}
	grants := renewalStatus{Version: 1, Machines: map[string]renewalRecord{}}
	if err := e.update(func(s *State) error {
		s.Owner, s.Heartbeat = "owner", now
		for i, n := range []string{"alpha", "beta", "gamma", "delta"} {
			s.Generations[n] = 1
			s.Machines[n] = &Machine{Endpoint: Endpoint{Name: n, Generation: 1, Provider: "anthropic", ExternalID: "ext-" + n, EnvironmentID: "env-" + n, Port: 19000 + i},
				BootID: "boot-" + n, Phase: "ready", Observed: now, Managed: true, Profile: profile.Profile{Name: "default", Peers: "fleet", Scope: "full-access", CPA: "work"}}
			grants.Machines[n] = renewalRecord{Generation: 1, EnvironmentID: "env-" + n, Status: "ok", Reason: "cpa_grant_current", Expires: now.Add(6 * time.Hour), Checked: now, Next: now.Add(15 * time.Minute)}
		}
		for k, l := range e.desired(s) {
			l.Verified, l.Checked, l.Expires = true, now, now.Add(time.Hour)
			s.Links[k] = l
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if err := r.save(grants); err != nil {
		t.Fatal(err)
	}
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action != "preflight" && c.Action != cpaPreflight {
			t.Error("readiness must not cause effects", c.Action)
		}
		return Reply{Version: 1, Status: "ok", Reason: "preflight_ready"}
	}
	return e
}

func ready(t *testing.T, e *Engine, want int) MeshReadiness {
	t.Helper()
	r, err := e.MeshReady(ctx, want)
	if err != nil {
		t.Fatal(err)
	}
	return r
}

func TestReadyNeedsTwelveDirections(t *testing.T) {
	e := readyLab(t)
	r := ready(t, e, 4)
	if !r.Ready || r.Expected != 12 || r.Verified != 12 || len(r.Reasons) != 0 || !r.ValidUntil.Equal(e.now().Add(time.Hour)) {
		t.Fatal(r)
	}
	for k, d := range r.Directions {
		if d.State != "ready" || !d.Independent {
			t.Fatal(k, d)
		}
	}
	if r := ready(t, e, 5); r.Ready || !slices.Contains(r.Reasons, "participants_missing") {
		t.Fatal("a missing fifth machine must show", r.Reasons)
	}
}

// Mesh drops a degraded machine from what it expects and calls the remaining
// six complete. Readiness keeps counting twelve.
func TestReadyNeverShrinksTheMesh(t *testing.T) {
	for _, phase := range []string{"degraded", "blocked", "quarantined", "linking"} {
		e := readyLab(t)
		if err := e.update(func(s *State) error { s.Machines["delta"].Phase = phase; return nil }); err != nil {
			t.Fatal(err)
		}
		r := ready(t, e, 0)
		if r.Ready || r.Expected != 12 || r.Verified != 6 || !slices.Contains(r.Reasons, "machine_"+phase) {
			t.Fatal(phase, r.Expected, r.Verified, r.Reasons)
		}
	}
}

func TestReadyExplainsEachDirection(t *testing.T) {
	const key = "alpha.1>beta.1"
	for want, edit := range map[string]func(*Link, time.Time){
		"not_linked":               nil,
		"unverified_link":          func(l *Link, _ time.Time) { l.Verified = false },
		"link_expired":             func(l *Link, n time.Time) { l.Expires = n },
		"renewal_overdue":          func(l *Link, n time.Time) { l.Expires = n.Add(90 * time.Second) },
		"grant_limits_renewal":     func(l *Link, _ time.Time) { l.RenewalLimited = true },
		"stale_identity":           func(l *Link, _ time.Time) { l.Source.EnvironmentID = "env-old" },
		"cancellation_unconfirmed": func(l *Link, _ time.Time) { l.CancellationPending, l.Verified = true, false },
	} {
		e := readyLab(t)
		if err := e.update(func(s *State) error {
			l := s.Links[key]
			if edit == nil {
				delete(s.Links, key)
				return nil
			}
			edit(&l, e.now())
			s.Links[key] = l
			return nil
		}); err != nil {
			t.Fatal(err)
		}
		r := ready(t, e, 4)
		if r.Ready || r.Verified != 11 || r.Directions[key].Reason != want || !slices.Contains(r.Reasons, want) {
			t.Fatal(want, r.Verified, r.Directions[key], r.Reasons)
		}
	}
}

// The control path to beta crosses alpha, so alpha could stop its own cut.
func TestReadyRefusesACutThatNeedsItsSource(t *testing.T) {
	e := readyLab(t)
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "preflight" && c.Source.Name == "alpha" && c.Destination.Name == "beta" {
			return problem("blocked", "control_path_through_source")
		}
		if c.Action == cpaPreflight && c.Name == "gamma" {
			return problem("blocked", "control_path_through_source")
		}
		return Reply{Version: 1, Status: "ok", Reason: "preflight_ready"}
	}
	r := ready(t, e, 4)
	if d := r.Directions["alpha.1>beta.1"]; r.Ready || d.Independent || d.Reason != "control_path_through_source" || r.Verified != 11 {
		t.Fatal(d, r.Verified)
	}
	if !slices.Contains(r.Machines["gamma"].Reasons, "cpa_control_path_through_source") || len(r.Machines["alpha"].Reasons) != 0 {
		t.Fatal(r.Machines)
	}
	// Without a declared capability nothing is assumed.
	e.Policy.Mesh.Supports = []string{"renew"}
	if got := e.cutReady(ctx, Endpoint{}, Endpoint{}); got != "independence_unproven" {
		t.Fatal(got)
	}
	if got := e.cpaCutReady(ctx, &Machine{}); got != "cpa_revocation_unsupported" {
		t.Fatal(got)
	}
}

func TestReadyFollowsTheCPAGrant(t *testing.T) {
	for want, edit := range map[string]func(*renewalRecord, time.Time){
		"cpa_renewal_unmanaged": func(r *renewalRecord, _ time.Time) { r.Generation = 9 },
		"cpa_grant_revoked":     func(r *renewalRecord, _ time.Time) { r.Stopped, r.Reason = true, "cpa_grant_revoked" },
		"cpa_expiring":          func(r *renewalRecord, n time.Time) { r.Expires = n.Add(5 * time.Minute) },
		"cpa_renewal_unsettled": func(r *renewalRecord, _ time.Time) { r.Status = "uncertain" },
		"cpa_renewal_overdue":   func(r *renewalRecord, n time.Time) { r.Next = n.Add(-time.Hour) },
	} {
		e := readyLab(t)
		r := renewals{Path: cpaPath(e, "cpa-renewal.json")}
		st, err := r.load()
		if err != nil {
			t.Fatal(err)
		}
		rec := st.Machines["beta"]
		edit(&rec, e.now())
		st.Machines["beta"] = rec
		if err := r.save(st); err != nil {
			t.Fatal(err)
		}
		// The grant of one machine never changes what the twelve T3 links prove.
		got := ready(t, e, 4)
		if got.Ready || got.Verified != 12 || !slices.Equal(got.Machines["beta"].Reasons, []string{want}) || !slices.Equal(got.Reasons, []string{want}) {
			t.Fatal(want, got.Verified, got.Machines["beta"], got.Reasons)
		}
	}
}

func TestReadyWaitsForPendingCuts(t *testing.T) {
	e := readyLab(t)
	if err := e.update(func(s *State) error {
		delete(s.Machines, "delta")
		for k, l := range s.Links {
			if related(l, "delta") && k != "alpha.1>delta.1" {
				delete(s.Links, k)
			}
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if err := saveStatus(cpaPath(e, "cpa-revocation.json"), cpaCuts{Version: 1, Machines: map[string]cpaCut{
		"delta.1": {Name: "delta", Generation: 1, CPA: "work", Due: true, Reason: "cpa_issuer_unreachable"}}}); err != nil {
		t.Fatal(err)
	}
	r := ready(t, e, 3)
	if r.Ready || r.Expected != 6 || r.Verified != 6 || r.Cuts["t3:alpha.1>delta.1"] == "" || r.Cuts["cpa:delta.1"] != "cpa_issuer_unreachable" || !slices.Equal(r.Reasons, []string{"cuts_pending"}) {
		t.Fatal(r)
	}
	if err := e.update(func(s *State) error { delete(s.Links, "alpha.1>delta.1"); s.Owner = ""; return nil }); err != nil {
		t.Fatal(err)
	}
	if err := saveStatus(cpaPath(e, "cpa-revocation.json"), cpaCuts{Version: 1, Machines: map[string]cpaCut{}}); err != nil {
		t.Fatal(err)
	}
	if r := ready(t, e, 3); r.Ready || !slices.Equal(r.Reasons, []string{"coordinator_inactive"}) {
		t.Fatal("a mesh without a coordinator would lapse", r.Reasons)
	}
}

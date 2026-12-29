package control

import (
	"context"
	"errors"
	"os"
	"testing"
	"time"
)

// cutLab extends the renewal laboratory with an issuer the test controls.
func cutLab(t *testing.T) (*Engine, *renewals, *[]Call, *Reply, *time.Time) {
	t.Helper()
	e, renewed, reply := renewalLab(t)
	e.Policy.Mesh.Supports = []string{"renew", cpaRevoke}
	*reply = okReply(state(t, e).Machines["alpha"], "cpa_grant_current", e.now().Add(6*time.Hour))
	t.Setenv(RenewalEnv, "alpha")
	r, err := daemonRenewal(e)
	if err != nil {
		t.Fatal(err)
	}
	now := e.now()
	e.Now = func() time.Time { return now }
	cuts, answer := &[]Call{}, &Reply{}
	*answer = Reply{Version: 1, Status: "ok", Reason: "cpa_revoked", Verified: true}
	inner := e.Invoke
	e.Invoke = func(c context.Context, q Call) Reply {
		if q.Action != cpaRevoke {
			return inner(c, q)
		}
		*cuts = append(*cuts, q)
		return *answer
	}
	if err := pass(t, e, r, true); err != nil || len(*renewed) != 1 || len(*cuts) != 0 {
		t.Fatal(err, len(*renewed), len(*cuts))
	}
	return e, r, cuts, answer, &now
}

func leave(t *testing.T, e *Engine) {
	t.Helper()
	if err := e.update(func(s *State) error { delete(s.Machines, "alpha"); return nil }); err != nil {
		t.Fatal(err)
	}
}

func cutOf(t *testing.T, e *Engine, key string) cpaCut {
	t.Helper()
	st, err := loadCuts(cutsPath(e))
	if err != nil {
		t.Fatal(err)
	}
	return st.Machines[key]
}

func TestRetirementRevokesTheCPAGrantOnce(t *testing.T) {
	e, r, cuts, _, now := cutLab(t)
	leave(t, e)
	for i := 0; i < 3; i++ {
		if err := pass(t, e, r, true); err != nil {
			t.Fatal(err)
		}
		*now = now.Add(time.Hour)
	}
	if len(*cuts) != 1 {
		t.Fatal(len(*cuts))
	}
	c := (*cuts)[0]
	if c.Name != "alpha" || c.Generation != 1 || c.EnvironmentID == "" || c.Profile.CPA != "work" {
		t.Fatal(c)
	}
	if got := cutOf(t, e, "alpha.1"); !got.Done || got.Reason != "cpa_revoked" {
		t.Fatal(got)
	}
	info, err := os.Stat(cutsPath(e))
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatal(info, err)
	}
}

// Without the issuer the cut stays pending across managers and is retried
// until confirmed, even after the machine has left the inventory.
func TestUnconfirmedCPACutIsNeverForgotten(t *testing.T) {
	e, r, cuts, answer, now := cutLab(t)
	*answer = problem("blocked", "cpa_issuer_unreachable")
	leave(t, e)
	if err := pass(t, e, r, true); !errors.Is(err, ErrRenewalUncertain) {
		t.Fatal(err)
	}
	if err := pass(t, e, r, false); err != nil || len(*cuts) != 1 {
		t.Fatal("retried before its time", err, len(*cuts))
	}
	for _, bad := range []Reply{{Version: 1, Status: "ok", Reason: "cpa_revoked"}, {Version: 1, Status: "ok", Reason: "revoked", Verified: true},
		{Version: 3, Status: "ok", Reason: "cpa_revoked", Verified: true}, problem("uncertain", "cpa_revoke_raced")} {
		*answer = bad
		*now = now.Add(renewalRetry)
		if err := pass(t, e, r, false); err != nil || cutOf(t, e, "alpha.1").Done {
			t.Fatal(err, bad)
		}
	}
	// The operator may drop the name from the list. The tracked cut remains.
	other := &renewals{Names: []string{"beta"}, Path: r.Path}
	*answer = Reply{Version: 1, Status: "ok", Reason: "cpa_revoked", Verified: true}
	*now = now.Add(renewalRetry)
	if err := pass(t, e, other, true); err != nil || len(*cuts) != 6 || !cutOf(t, e, "alpha.1").Done {
		t.Fatal(err, len(*cuts))
	}
}

// Nothing issued yet is not a cut: the late grant is found on the next pass.
// Only an issuer that now refuses the generation, or revoked it, closes it.
func TestNeverIssuedStaysOpenUntilTheGenerationIsClosed(t *testing.T) {
	for _, final := range []string{"cpa_retired", "cpa_revoked", "cpa_superseded"} {
		e, r, cuts, answer, now := cutLab(t)
		*answer = Reply{Version: 1, Status: "ok", Reason: cpaNeverIssued, Verified: true}
		leave(t, e)
		for i := 1; i < 4; i++ {
			if err := pass(t, e, r, true); !errors.Is(err, ErrRenewalUncertain) || len(*cuts) != i {
				t.Fatal(err, len(*cuts))
			}
			if got := cutOf(t, e, "alpha.1"); got.Done || got.Reason != cpaNeverIssued {
				t.Fatal(got)
			}
			*now = now.Add(renewalRetry)
		}
		*answer = Reply{Version: 1, Status: "ok", Reason: final, Verified: true}
		for i := 0; i < 2; i++ {
			if err := pass(t, e, r, true); err != nil || len(*cuts) != 4 || !cutOf(t, e, "alpha.1").Done {
				t.Fatal(final, err, len(*cuts))
			}
			*now = now.Add(renewalRetry)
		}
	}
}

func TestCPACutTriggers(t *testing.T) {
	for name, tc := range map[string]struct {
		edit func(*Engine, *State)
		want int
	}{
		"plain drain": {func(_ *Engine, s *State) { s.Machines["alpha"].Phase = "draining" }, 0},
		"degraded":    {func(_ *Engine, s *State) { s.Machines["alpha"].Phase = "degraded" }, 0},
		"quarantined": {func(_ *Engine, s *State) { s.Machines["alpha"].Phase = "quarantined" }, 1},
		"archived":    {func(_ *Engine, s *State) { s.Machines["alpha"].Phase = "cleanup_pending" }, 1},
		"stuck remove": {func(_ *Engine, s *State) {
			s.Machines["alpha"].Phase = "draining"
			s.Operations["rm"] = &Operation{Plan: Plan{Request: Request{ID: "rm", Action: "destroy", Name: "alpha", Generation: 1}, Steps: []string{"drain", "revoke", "destroy"}}, Index: 1, Status: "blocked", Reason: "cancellation_unconfirmed"}
		}, 1},
		"new generation": {func(_ *Engine, s *State) { s.Machines["alpha"].Generation++; s.Generations["alpha"]++ }, 1},
	} {
		t.Run(name, func(t *testing.T) {
			e, r, cuts, _, _ := cutLab(t)
			if err := e.update(func(s *State) error { tc.edit(e, s); return nil }); err != nil {
				t.Fatal(err)
			}
			if err := pass(t, e, r, false); err != nil || len(*cuts) != tc.want {
				t.Fatal(err, len(*cuts))
			}
			for _, c := range *cuts {
				if c.Generation != 1 {
					t.Fatal("cut the wrong generation", c.Generation)
				}
			}
		})
	}
}

// A machine that came and went between two passes is still cut.
func TestCPACutWithoutAnEarlierPass(t *testing.T) {
	e, r, cuts, _, _ := cutLab(t)
	if err := os.Remove(cutsPath(e)); err != nil {
		t.Fatal(err)
	}
	if err := e.update(func(s *State) error {
		delete(s.Machines, "alpha")
		o := s.Operations["create-alpha"]
		o.Resolved.CPA = "work"
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if err := pass(t, e, r, true); err != nil || len(*cuts) != 1 || (*cuts)[0].Generation != 1 || (*cuts)[0].Profile.CPA != "work" {
		t.Fatal(err, *cuts)
	}
}

func TestCPACutNeedsDeclaredSupportAndARecord(t *testing.T) {
	e, r, cuts, _, _ := cutLab(t)
	leave(t, e)
	e.Policy.Mesh.Supports = []string{"renew"}
	if err := pass(t, e, r, true); err != nil || len(*cuts) != 0 {
		t.Fatal("not asked for", err, len(*cuts))
	}
	e.Policy.Mesh.Supports = []string{cpaRevoke}
	path := cutsPath(e)
	if err := os.WriteFile(path, []byte("{}"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := pass(t, e, r, false); !errors.Is(err, ErrRenewalBlocked) || len(*cuts) != 0 {
		t.Fatal(err, len(*cuts))
	}
	if _, err := daemonRenewal(e); !errors.Is(err, ErrPolicy) {
		t.Fatal(err)
	}
}

func TestApprovalWithdrawnCutsOnlyAnApprovedMachine(t *testing.T) {
	e := &Engine{Policy: Policy{Trusted: map[string]string{"alpha": "1:env-a"}}}
	s := &State{Machines: map[string]*Machine{"alpha": {Endpoint: Endpoint{Name: "alpha", Generation: 1, EnvironmentID: "env-a"}, Phase: "ready"}}}
	c := cpaCut{Name: "alpha", Generation: 1, EnvironmentID: "env-a", Trusted: true}
	if why := e.retired(s, c); why != "" {
		t.Fatal(why)
	}
	e.Policy.Trusted = nil
	if why := e.retired(s, c); why != "approval_withdrawn" {
		t.Fatal(why)
	}
	c.Trusted = false // still waiting for its first approval
	if why := e.retired(s, c); why != "" {
		t.Fatal(why)
	}
}

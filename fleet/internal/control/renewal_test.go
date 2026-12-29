package control

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// renewalLab: one ready machine with a CPA profile, then a local manager.
func renewalLab(t *testing.T) (*Engine, *[]Call, *Reply) {
	t.Helper()
	e := lab(t)
	submit(t, e, create("alpha"), "completed")
	if err := e.update(func(s *State) error {
		m := s.Machines["alpha"]
		m.Profile.CPA = "work"
		if m.BootID == "" {
			m.BootID = "boot-alpha"
		}
		m.Phase = "ready"
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	e.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3}
	calls := &[]Call{}
	reply := &Reply{}
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action != renewalAction {
			return e.simulate(c)
		}
		*calls = append(*calls, c)
		return *reply
	}
	return e, calls, reply
}

func okReply(m *Machine, why string, expires time.Time) Reply {
	return Reply{Version: 1, Status: "ok", Reason: why, Verified: true, ExternalID: m.ExternalID,
		EnvironmentID: m.EnvironmentID, BootID: m.BootID, Expires: expires}
}

func pass(t *testing.T, e *Engine, r *renewals, once bool) error {
	t.Helper()
	held := &confirmation{}
	held.mark()
	return e.renewalPass(ctx, r, 3*time.Second, held, once)
}

func status(t *testing.T, r *renewals) renewalRecord {
	t.Helper()
	st, err := r.load()
	if err != nil {
		t.Fatal(err)
	}
	return st.Machines["alpha"]
}

func TestRenewalOptIn(t *testing.T) {
	e, _, _ := renewalLab(t)
	if r, err := daemonRenewal(e); r != nil || err != nil {
		t.Fatal("unset must leave the daemon unchanged", r, err)
	}
	for _, bad := range []string{"", "Alpha", "alpha,alpha", "alpha,", " alpha", strings.Repeat("a,", 32) + "b"} {
		t.Setenv(RenewalEnv, bad)
		if _, err := daemonRenewal(e); !errors.Is(err, ErrPolicy) {
			t.Fatal(bad, err)
		}
	}
	t.Setenv(RenewalEnv, "alpha,beta")
	r, err := daemonRenewal(e)
	if err != nil || len(r.Names) != 2 || filepath.Dir(r.Path) != filepath.Dir(e.Path) {
		t.Fatal(r, err)
	}
	invoke := e.Invoke
	e.Invoke = nil
	if _, err := daemonRenewal(e); err == nil || !strings.Contains(err.Error(), "integrations_not_pinned") {
		t.Fatal(err)
	}
	e.Invoke = invoke
	remote := *e.Policy.Manager
	remote.Path, remote.SHA = "/usr/bin/true", strings.Repeat("0", 64)
	e.Policy.Manager = &remote
	if _, err := daemonRenewal(e); err == nil || !strings.Contains(err.Error(), "requires_local_manager") {
		t.Fatal(err)
	}
	e.Policy.Manager = nil
	if err := e.Daemon(ctx, true); err == nil || !strings.Contains(err.Error(), "requires_manager") {
		t.Fatal(err)
	}
	if err := protectedRenewal(); err == nil {
		t.Fatal("protected watcher must refuse")
	}
	e.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3}
	if err := os.WriteFile(r.Path, []byte(`{"version":1,"machines":{}}`), 0o600); err != nil || os.Chmod(r.Path, 0o644) != nil {
		t.Fatal(err)
	}
	if _, err := daemonRenewal(e); err == nil || !strings.Contains(err.Error(), "renewal_status_insecure") {
		t.Fatal(err)
	}
	if err := os.WriteFile(r.Path, []byte(`{"version":1,"machines":{},"extra":1}`), 0o600); err != nil || os.Chmod(r.Path, 0o600) != nil {
		t.Fatal(err)
	}
	if _, err := daemonRenewal(e); err == nil {
		t.Fatal("unknown keys must be refused")
	}
}

func TestRenewalPassRenewsAndWaits(t *testing.T) {
	e, calls, reply := renewalLab(t)
	t.Setenv(RenewalEnv, "alpha")
	r, err := daemonRenewal(e)
	if err != nil {
		t.Fatal(err)
	}
	m := state(t, e).Machines["alpha"]
	now := e.now()
	*reply = okReply(m, "cpa_grant_renewed", now.Add(12*time.Hour))
	if err := pass(t, e, r, true); err != nil {
		t.Fatal(err)
	}
	if len(*calls) != 1 {
		t.Fatal(*calls)
	}
	c := (*calls)[0]
	if c.Action != "cpa-renew" || c.Endpoint.Name != "alpha" || c.BootID != m.BootID || c.Profile == nil || c.Profile.CPA != "work" || !strings.HasPrefix(c.ID, "renew-") {
		t.Fatal(c)
	}
	// The verifier needs the whole profile, exactly as in the integrations stage.
	raw, _ := json.Marshal(c)
	if !strings.Contains(string(raw), `"cpa":"work"`) || !strings.Contains(string(raw), `"autoRecover"`) {
		t.Fatal(string(raw))
	}
	rec := status(t, r)
	if rec.Status != "ok" || !rec.Expires.Equal(now.Add(12*time.Hour)) || rec.Next.Sub(now) != 15*time.Minute || rec.Stopped {
		t.Fatal(rec)
	}
	info, _ := os.Stat(r.Path)
	if info.Mode().Perm() != 0o600 {
		t.Fatal(info.Mode())
	}
	// Not due yet: no call at all.
	if err := pass(t, e, r, true); err != nil || len(*calls) != 1 {
		t.Fatal(err, len(*calls))
	}
	later := now.Add(16 * time.Minute)
	e.Now = func() time.Time { return later }
	*reply = okReply(m, "cpa_grant_current", now.Add(12*time.Hour))
	if err := pass(t, e, r, true); err != nil || len(*calls) != 2 || status(t, r).Status != "ok" {
		t.Fatal(err, len(*calls))
	}
	// A renewal that does not extend the validity does not count.
	e.Now = func() time.Time { return later.Add(time.Hour) }
	*reply = okReply(m, "cpa_grant_renewed", now.Add(12*time.Hour))
	if err := pass(t, e, r, true); !errors.Is(err, ErrRenewalUncertain) || status(t, r).Reason != "renewal_validity_invalid" {
		t.Fatal(err, status(t, r))
	}
	if !status(t, r).Expires.Equal(now.Add(12 * time.Hour)) {
		t.Fatal("kept validity must stay")
	}
}

func TestRenewalSharedIssuer(t *testing.T) {
	e, calls, reply := renewalLab(t)
	t.Setenv(RenewalEnv, "alpha")
	r, _ := daemonRenewal(e)
	at := e.now()
	e.Now = func() time.Time { return at }
	*reply = problem("blocked", "cpa_grant_state_unavailable")
	if err := pass(t, e, r, true); err != nil || !status(t, r).Next.Equal(at.Add(5*time.Minute)) {
		t.Fatal(err, status(t, r))
	}
	at = at.Add(4 * time.Minute)
	if err := pass(t, e, r, true); err != nil || len(*calls) != 1 {
		t.Fatal(err, len(*calls))
	}
	at = at.Add(2 * time.Minute)
	*reply = problem("blocked", "cpa_grant_state_mismatch")
	if err := pass(t, e, r, true); err != nil || !status(t, r).Stopped {
		t.Fatal(err, status(t, r))
	}
	at = at.Add(time.Hour)
	if err := pass(t, e, r, true); err != nil || len(*calls) != 2 {
		t.Fatal(err, len(*calls))
	}
}

func TestRenewalStopsAfterRevocation(t *testing.T) {
	e, calls, reply := renewalLab(t)
	t.Setenv(RenewalEnv, "alpha")
	r, _ := daemonRenewal(e)
	*reply = problem("blocked", "cpa_grant_revoked")
	for i := 0; i < 3; i++ {
		if err := pass(t, e, r, true); err != nil {
			t.Fatal(err)
		}
		e.Now = func(n time.Time) func() time.Time { return func() time.Time { return n } }(e.now().Add(time.Hour))
	}
	if len(*calls) != 1 || !status(t, r).Stopped {
		t.Fatal(len(*calls), status(t, r))
	}
	// A new generation is a different grant and starts again.
	if err := e.update(func(s *State) error { s.Machines["alpha"].Generation++; s.Generations["alpha"]++; return nil }); err != nil {
		t.Fatal(err)
	}
	m := state(t, e).Machines["alpha"]
	*reply = okReply(m, "cpa_grant_current", e.now().Add(6*time.Hour))
	if err := pass(t, e, r, true); err != nil || len(*calls) != 2 || status(t, r).Stopped {
		t.Fatal(err, len(*calls), status(t, r))
	}
}

func TestRenewalRefusesForeignReplies(t *testing.T) {
	for _, tc := range []struct {
		name   string
		edit   func(*Reply, time.Time)
		reason string
		stop   bool
	}{
		{"boot", func(r *Reply, _ time.Time) { r.BootID = "other-boot" }, "reply_mismatch", true},
		{"env", func(r *Reply, _ time.Time) { r.EnvironmentID = "env-other" }, "reply_mismatch", true},
		{"unverified", func(r *Reply, _ time.Time) { r.Verified = false }, "reply_mismatch", true},
		{"too-long", func(r *Reply, n time.Time) { r.Expires = n.Add(48 * time.Hour) }, "renewal_validity_invalid", false},
		{"too-short", func(r *Reply, n time.Time) { r.Expires = n.Add(time.Minute) }, "renewal_validity_invalid", false},
		{"reason", func(r *Reply, _ time.Time) { r.Reason = "verified" }, "renewal_reason_unknown", false},
		{"invalid", func(r *Reply, _ time.Time) { r.Version = 2 }, "invalid_receipt", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			e, _, reply := renewalLab(t)
			t.Setenv(RenewalEnv, "alpha")
			r, _ := daemonRenewal(e)
			m := state(t, e).Machines["alpha"]
			*reply = okReply(m, "cpa_grant_renewed", e.now().Add(12*time.Hour))
			tc.edit(reply, e.now())
			pass(t, e, r, false)
			rec := status(t, r)
			if rec.Reason != tc.reason || rec.Stopped != tc.stop || rec.Status == "ok" || !rec.Expires.IsZero() {
				t.Fatal(rec)
			}
		})
	}
}

func TestRenewalUncertainWaitsAndSkips(t *testing.T) {
	e, calls, reply := renewalLab(t)
	t.Setenv(RenewalEnv, "alpha,ghost")
	r, _ := daemonRenewal(e)
	*reply = problem("uncertain", "cpa_renewal_unconfirmed")
	if err := pass(t, e, r, true); !errors.Is(err, ErrRenewalUncertain) {
		t.Fatal(err)
	}
	if err := pass(t, e, r, false); err != nil || len(*calls) != 1 {
		t.Fatal("an uncertain renewal waits for the next window", err, len(*calls))
	}
	st, _ := r.load()
	if st.Machines["ghost"].Reason != "machine_missing" || st.Machines["alpha"].Next.Sub(e.now()) != renewalRetry {
		t.Fatal(st)
	}
	// A pending operation on the machine, a stopped T3 or a stale manager grant never lead to a call.
	e.Now = func() time.Time { return time.Unix(1600000000, 0).Add(time.Hour) }
	if err := e.update(func(s *State) error { s.Machines["alpha"].Phase = "blocked"; return nil }); err != nil {
		t.Fatal(err)
	}
	if err := pass(t, e, r, false); err != nil || len(*calls) != 1 || status(t, r).Reason != "machine_not_ready" {
		t.Fatal(err, status(t, r))
	}
	if err := e.update(func(s *State) error {
		s.Machines["alpha"].Phase = "ready"
		s.Operations["busy"] = &Operation{Plan: Plan{Request: Request{ID: "busy", Action: "health", Name: "alpha"}}, Status: "queued"}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	e.Now = func() time.Time { return time.Unix(1600000000, 0).Add(2 * time.Hour) }
	if err := pass(t, e, r, false); err != nil || len(*calls) != 1 || status(t, r).Reason != "machine_busy" {
		t.Fatal(err, status(t, r))
	}
	if err := e.update(func(s *State) error { delete(s.Operations, "busy"); return nil }); err != nil {
		t.Fatal(err)
	}
	e.Now = func() time.Time { return time.Unix(1600000000, 0).Add(3 * time.Hour) }
	stale := &confirmation{}
	if err := e.renewalPass(ctx, r, 3*time.Second, stale, false); err != nil || len(*calls) != 1 {
		t.Fatal(err, len(*calls))
	}
}

func TestRenewalStatusMustBeKept(t *testing.T) {
	e, calls, _ := renewalLab(t)
	t.Setenv(RenewalEnv, "alpha")
	r, _ := daemonRenewal(e)
	if err := os.Mkdir(r.Path, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := pass(t, e, r, false); !errors.Is(err, ErrRenewalBlocked) || len(*calls) != 0 {
		t.Fatal(err, len(*calls))
	}
}

func TestRenewalRunsInTheManagerCycle(t *testing.T) {
	e, calls, reply := renewalLab(t)
	t.Setenv(RenewalEnv, "alpha")
	m := state(t, e).Machines["alpha"]
	*reply = okReply(m, "cpa_grant_current", e.now().Add(6*time.Hour))
	if err := e.Daemon(ctx, true); err != nil {
		t.Fatal(err)
	}
	if len(*calls) != 1 {
		t.Fatal(len(*calls))
	}
	*reply = problem("uncertain", "cpa_renewal_unconfirmed")
	e.Now = func() time.Time { return time.Unix(1600000000, 0).Add(time.Hour) }
	if err := e.Daemon(ctx, true); !errors.Is(err, ErrRenewalUncertain) || len(*calls) != 2 {
		t.Fatal(err, len(*calls))
	}
	if s := state(t, e); s.Owner != "" {
		t.Fatal("a renewal stop must release the grant", s.Owner)
	}
}

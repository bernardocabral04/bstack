package control

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func archivedRequest(t *testing.T, e *Engine, provider, name string) {
	t.Helper()
	r := create(name)
	r.Provider = provider
	e.Invoke = nil
	submit(t, e, r, "completed")
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action != "destroy" {
			t.Fatal(c)
		}
		return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
	}
	submit(t, e, Request{ID: "archive-" + name, Action: "destroy", Name: name, Generation: 1}, "blocked")
	e.Invoke = func(_ context.Context, c Call) Reply { t.Fatal(c); return Reply{} }
}

func enableProof(e *Engine, provider string) {
	d := e.Policy.Providers[provider]
	d.Supports = []string{releaseProof}
	e.Policy.Providers[provider] = d
}

func TestReleaseReviewBothProviders(t *testing.T) {
	for _, provider := range []string{"anthropic", "openai"} {
		t.Run(provider, func(t *testing.T) {
			e := lab(t)
			archivedRequest(t, e, provider, "confidential-name")
			before := state(t, e)
			report, err := e.Releases()
			if err != nil || report.Pending != 1 || report.Cases[0].Generation != 1 || report.Cases[0].Blocker != "release_proof_missing" || !report.Cases[0].Archived || report.Cases[0].Billed != nil {
				t.Fatal(report, err)
			}
			raw, _ := json.Marshal(report)
			m := before.Machines["confidential-name"]
			for _, secret := range []string{m.Name, m.ExternalID, m.EnvironmentID, m.BootID} {
				if secret != "" && strings.Contains(string(raw), secret) {
					t.Fatal("report exposes provider identifiers")
				}
			}
			if !strings.Contains(string(raw), `"billedCents":null`) {
				t.Fatal("missing explicit unknown billing")
			}
			ref := report.Cases[0].Ref
			if c, err := e.ReconcileRelease(ctx, ref); err != nil || c.Blocker != "release_proof_missing" || hash(before) != hash(state(t, e)) {
				t.Fatal(c, err)
			}
			enableProof(e, provider)
			report, err = e.Releases()
			if err != nil || report.Cases[0].Blocker != "" || report.Cases[0].State != "cleanup_pending" || report.CleanupActive != 1 || report.ArchivedUnverified != 0 {
				t.Fatal(report, err)
			}
			ref = report.Cases[0].Ref
			reads := 0
			e.Invoke = func(_ context.Context, c Call) Reply {
				reads++
				if c.Action != "check_release" || *c.Endpoint != m.Endpoint {
					t.Fatal(c)
				}
				return gone(c)
			}
			c, err := e.ReconcileRelease(ctx, ref)
			if err != nil || !c.Released || c.State != "released" || c.Billed != nil || reads != 1 {
				t.Fatal(c, err)
			}
			if _, err := e.ReconcileRelease(ctx, ref); !errors.Is(err, ErrConflict) || reads != 1 {
				t.Fatal(err)
			}
			after := state(t, e)
			if len(after.Machines) != 0 || after.Operations["archive-"+m.Name].Reason != "provider_confirmed_release" {
				t.Fatal(after)
			}
			final, err := e.Releases()
			if err != nil || len(final.Settled) != 1 || final.Settled[0].RetirementRef != c.RetirementRef ||
				final.Settled[0].Reason != "provider_confirmed_release" || final.Settled[0].Billed != nil ||
				final.Settled[0].RecordedAt.IsZero() || final.Pending != 0 || reads != 1 {
				t.Fatal(final, err)
			}
		})
	}
}

func TestReleaseReviewOperatorSettlement(t *testing.T) {
	e := lab(t)
	archivedRequest(t, e, "anthropic", "private-archive")
	s := state(t, e)
	m := s.Machines["private-archive"]
	initial, err := e.Releases()
	if err != nil || len(initial.Settled) != 0 || initial.Pending != 1 {
		t.Fatal(initial, err)
	}
	key := initial.Cases[0].RetirementRef
	if len(key) != 64 || key == initial.Cases[0].Ref || key == initial.Cases[0].JournalRef {
		t.Fatal("invalid correlation key")
	}
	if _, err := e.ReconcileRelease(ctx, key); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	confirmed, err := e.ConfirmRelease("archive-"+m.Name, m.ExternalID, m.Generation)
	if err != nil {
		t.Fatal(err)
	}
	// Re-using the same name must not carry a settlement into a new generation.
	s = state(t, e)
	next := *m
	next.Generation++
	next.Phase = "ready"
	s.Machines[m.Name] = &next
	report, err := e.releaseReport(s)
	if err != nil || len(report.Settled) != 1 || report.Pending != 0 {
		t.Fatal(report, err)
	}
	record := report.Settled[0]
	if record.RetirementRef != key || record.Provider != m.Provider || record.Generation != m.Generation || record.Reason != "operator_confirmed_release" ||
		record.Billed != nil || !record.RecordedAt.Equal(lastEvent(confirmed)) {
		t.Fatal(record)
	}
	raw, _ := json.Marshal(report)
	if strings.Contains(string(raw), m.Name) || strings.Contains(string(raw), m.ExternalID) ||
		!strings.Contains(string(raw), `"billedCents":null`) {
		t.Fatal("settlement exposed a private identifier or implied a bill")
	}
	next.Generation--
	if _, err := e.releaseReport(s); !errors.Is(err, ErrState) {
		t.Fatal("inconsistent live generation")
	}
	delete(s.Machines, m.Name)
	s.Operations[confirmed.ID].Events = nil
	if _, err := e.releaseReport(s); !errors.Is(err, ErrState) {
		t.Fatal("missing confirmation event")
	}
}

func TestReleaseReviewRefusesMissingIdentityAndStaleProof(t *testing.T) {
	e := lab(t)
	archivedRequest(t, e, "openai", "test")
	enableProof(e, "openai")
	r, err := e.Releases()
	if err != nil {
		t.Fatal(err)
	}
	ref := r.Cases[0].Ref
	e.Invoke = func(_ context.Context, c Call) Reply {
		if err := e.update(func(s *State) error { m := s.Machines["test"]; m.BootID = "other"; return nil }); err != nil {
			t.Fatal(err)
		}
		return gone(c)
	}
	if _, err = e.ReconcileRelease(ctx, ref); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	e.Invoke = func(_ context.Context, c Call) Reply { t.Fatal(c); return Reply{} }
	if _, err = e.ReconcileRelease(ctx, ref); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	if err = e.update(func(s *State) error { s.Machines["test"].EnvironmentID = ""; return nil }); err != nil {
		t.Fatal(err)
	}
	r, err = e.Releases()
	if err != nil || r.Pending != 1 || r.Cases[0].Blocker != "identity_incomplete" {
		t.Fatal(r, err)
	}
	if c, err := e.ReconcileRelease(ctx, r.Cases[0].Ref); err != nil || c.Released || c.Blocker != "identity_incomplete" {
		t.Fatal(c, err)
	}
}

func TestReleaseReviewRejectsAmbiguousAndLinked(t *testing.T) {
	e := lab(t)
	archivedRequest(t, e, "anthropic", "test")
	enableProof(e, "anthropic")
	if err := e.update(func(s *State) error { s.Links["edge"] = Link{Source: s.Machines["test"].Endpoint}; return nil }); err != nil {
		t.Fatal(err)
	}
	r, err := e.Releases()
	if err != nil || r.Cases[0].Blocker != "links_pending" {
		t.Fatal(r, err)
	}
	if err := e.update(func(s *State) error {
		delete(s.Links, "edge")
		twin := *s.Operations["archive-test"]
		twin.ID = "twin"
		s.Operations[twin.ID] = &twin
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if _, err = e.Releases(); !errors.Is(err, ErrState) {
		t.Fatal(err)
	}
	if _, err = e.ReconcileRelease(ctx, r.Cases[0].Ref); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
}

func TestReleaseReviewManualIdentity(t *testing.T) {
	for _, invalid := range []string{"environment", "resource", "operation"} {
		t.Run(invalid, func(t *testing.T) {
			e := lab(t)
			archivedRequest(t, e, "openai", "test")
			if err := e.update(func(s *State) error {
				m := s.Machines["test"]
				switch invalid {
				case "environment":
					m.EnvironmentID = ""
				case "resource":
					twin := *m
					twin.Name, twin.Phase = "other", "ready"
					s.Machines[twin.Name], s.Generations[twin.Name] = &twin, twin.Generation
				case "operation":
					twin := *s.Operations["archive-test"]
					twin.ID = "other"
					s.Operations[twin.ID] = &twin
				}
				return nil
			}); err != nil {
				t.Fatal(err)
			}
			before := state(t, e)
			m := before.Machines["test"]
			if _, err := e.ConfirmRelease("archive-test", m.ExternalID, m.Generation); !errors.Is(err, ErrConflict) || hash(before) != hash(state(t, e)) {
				t.Fatal("incomplete or ambiguous identity released", err)
			}
		})
	}
}

func TestReleaseReviewPreviouslySettledResource(t *testing.T) {
	e, _, _ := evidenceFixture(t, "openai")
	if _, err := e.ConfirmRelease("archive-trial", sampleTask, 1); err != nil {
		t.Fatal(err)
	}
	archivedRequest(t, e, "openai", "other")
	if err := e.update(func(s *State) error {
		s.Machines["other"].ExternalID = sampleTask
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	enableProof(e, "openai")
	report, err := e.Releases()
	if err != nil || len(report.Settled) != 1 || report.Pending != 1 || report.Cases[0].Blocker != "identity_ambiguous" {
		t.Fatal(report, err)
	}
	if c, err := e.ReconcileRelease(ctx, report.Cases[0].Ref); err != nil || c.Released || c.Blocker != "identity_ambiguous" {
		t.Fatal(c, err)
	}
	if _, err := e.ConfirmRelease("archive-other", sampleTask, 1); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
}

func TestReleasePassBoundedAndOptIn(t *testing.T) {
	e := lab(t)
	archivedRequest(t, e, "openai", "first")
	archivedRequest(t, e, "anthropic", "second")
	enableProof(e, "openai")
	enableProof(e, "anthropic")
	if err := e.Tick(ctx, "daemon"); err != nil {
		t.Fatal(err)
	}
	e.Policy.ReconcileReleases = true
	reads := 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action != "check_release" {
			t.Fatal("unexpected effect", c.Action)
		}
		reads++
		if reads == 1 {
			r := gone(c)
			r.Reason = "archived"
			return r
		}
		return gone(c)
	}
	for i, expect := range []int{2, 1, 1, 0} {
		if i == 3 {
			now := e.now().Add(5 * time.Minute)
			e.Now = func() time.Time { return now }
		}
		if err := e.Tick(ctx, "daemon"); err != nil {
			t.Fatal(err)
		}
		r, err := e.Releases()
		if err != nil || r.Pending != expect || reads != []int{1, 2, 2, 3}[i] {
			t.Fatal(i, r, reads, err)
		}
		if i == 2 && r.Cases[0].Blocker != "check_not_due" {
			t.Fatal(r)
		}
	}
}

func TestReleasePassLeaderOnly(t *testing.T) {
	e := lab(t)
	archivedRequest(t, e, "openai", "test")
	enableProof(e, "openai")
	e.Policy.ReconcileReleases = true
	e.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3}
	primary := elected(t, e, nil)
	r, err := e.Releases()
	if err != nil || r.Cases[0].Blocker != "scheduler_required" {
		t.Fatal(r, err)
	}
	if c, err := e.ReconcileRelease(ctx, r.Cases[0].Ref); err != nil || c.Released || c.Blocker != "scheduler_required" {
		t.Fatal(c, err)
	}
	primary.Invoke = func(_ context.Context, c Call) Reply { elected(t, e, state(t, e)); return gone(c) }
	if err := primary.releasePass(ctx); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	if state(t, e).Machines["test"] == nil {
		t.Fatal("stale leader settled retirement")
	}
}

// One pinned local adapter process, as in a real manager. Only two of the
// thirteen synthetic retirements have a verified, exact release receipt.
func TestReleaseReviewThirteen(t *testing.T) {
	e := lab(t)
	e.Simulated = false
	driver := filepath.Join(filepath.Dir(filepath.Dir(e.Path)), "adapter")
	const program = `#!/bin/sh
set -eu
read -r request || :
case "$request" in
  *'"action":"check_release"'*) ;;
  *) exit 1 ;;
esac
case "$request" in
  *'"externalId":"session-0"'*) external=session-0; env=env-0 ;;
  *'"externalId":"session-4"'*) external=session-4; env=env-4 ;;
  *) printf '{"version":1,"status":"blocked","reason":"release_unavailable"}'; exit 0 ;;
esac
printf '{"version":1,"status":"ok","verified":true,"reason":"released","externalId":"%s","environmentId":"%s"}' "$external" "$env"
`
	if err := os.WriteFile(driver, []byte(program), 0700); err != nil {
		t.Fatal(err)
	}
	digest, err := AdapterDigest(driver)
	if err != nil {
		t.Fatal(err)
	}
	for _, k := range []string{"anthropic", "openai"} {
		e.Policy.Providers[k] = Driver{Path: driver, SHA: digest, Mode: "automatic", Supports: []string{releaseProof}}
	}
	if err = e.update(func(s *State) error {
		for i := 0; i < 13; i++ {
			provider := "anthropic"
			if i >= 4 {
				provider = "openai"
			}
			name := fmt.Sprintf("trial-%d", i)
			m := &Machine{Managed: true, Phase: "cleanup_pending", Endpoint: Endpoint{Provider: provider, Name: name, Generation: 1, ExternalID: fmt.Sprintf("session-%d", i)}}
			if i < 11 {
				m.EnvironmentID = fmt.Sprintf("env-%d", i)
				m.BootID = fmt.Sprintf("boot-%d", i)
			}
			s.Machines[name], s.Generations[name] = m, 1
			o := &Operation{Plan: Plan{Request: Request{ID: "archive-" + name, Provider: provider, Name: name, Generation: 1, Action: "destroy"}}, Stage: "cleanup_pending"}
			o.set("blocked", "archived", e.now())
			s.Operations[o.ID] = o
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	report, err := e.Releases()
	if err != nil || report.Pending != 13 {
		t.Fatal(report, err)
	}
	counts := map[string]int{}
	for _, item := range report.Cases {
		c, err := e.ReconcileRelease(ctx, item.Ref)
		if err != nil || c.Billed != nil {
			t.Fatal(c, err)
		}
		if c.Released {
			counts[c.Provider]++
		} else {
			counts[c.Blocker]++
		}
	}
	left, err := e.Releases()
	if err != nil || counts["anthropic"] != 1 || counts["openai"] != 1 || counts["identity_incomplete"] != 2 ||
		counts["release_unconfirmed"] != 9 || left.Pending != 11 {
		t.Fatal(left, counts, err)
	}
	if err = os.WriteFile(driver, []byte(program+"\n"), 0700); err != nil {
		t.Fatal(err)
	}
	changed, err := e.Releases()
	if err != nil {
		t.Fatal(err)
	}
	for _, item := range changed.Cases {
		if item.HasEnvironment && item.Blocker != "adapter_not_approved" {
			t.Fatal(item)
		}
	}
}

// Same fixture as the RC78 private journal cross-check.
func TestReleaseReviewJournalRef(t *testing.T) {
	m := &Machine{Endpoint: Endpoint{Name: "test-openai", Provider: "openai", Generation: 7,
		EnvironmentID: "env-123456", ExternalID: "12345678-1234-1234-1234-123456789abc", Port: 4400},
		Target: "isolated", BootID: strings.Repeat("b", 64)}
	op := &Operation{Plan: Plan{Request: Request{ID: "retire-test-openai"}}}
	ref := releaseJournalRef(m, op)
	if ref != "d648cfbd22be7548a85278455d69a69b3cf95559f1bedaba1645ee83672a95f6" {
		t.Fatal("journal format drift")
	}
	op.ID += "-other"
	if releaseJournalRef(m, op) == ref {
		t.Fatal("different retirements must not share a journal reference")
	}
}

func TestArchivedUnverifiedRequiresUnambiguousIdleRetirement(t *testing.T) {
	e := lab(t)
	archivedRequest(t, e, "openai", "test")
	archivedRequest(t, e, "anthropic", "other")
	enableProof(e, "anthropic")
	for _, tc := range []struct {
		name   string
		modify func(*State, *Machine)
	}{
		{"incomplete", nil},
		{"busy", func(s *State, m *Machine) {
			j := Job{}
			j.Name, j.Status = m.Name, "running"
			s.Jobs = map[string]Job{"running": j}
		}},
		{"linked", func(s *State, m *Machine) {
			s.Links = map[string]Link{"edge": {Source: m.Endpoint}}
		}},
		{"ambiguous", func(s *State, m *Machine) {
			copy := *m
			copy.Phase = "ready"
			copy.Name = "conflict"
			s.Machines[copy.Name] = &copy
		}},
		{"manual", func(s *State, m *Machine) {
			s.Operations["archive-test"].Reason = "archive_manual"
			m.Reason = "archive_manual"
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s := state(t, e)
			m := s.Machines["test"]
			m.EnvironmentID = ""
			if tc.modify != nil {
				tc.modify(s, m)
			}
			before := hash(s)
			report, err := e.releaseReport(s)
			view := e.MachineView(s, m)
			if err != nil || report.Pending != 2 || report.CleanupActive+report.ArchivedUnverified != 2 || len(report.Settled) != 0 || hash(s) != before {
				t.Fatal(report, err)
			}
			if tc.name == "incomplete" {
				if view.ReleaseState != "archived_unverified" || view.ReleaseBlocker != "identity_incomplete" || report.ArchivedUnverified != 1 {
					t.Fatal(view, report)
				}
			} else if view.ReleaseState != "cleanup_pending" || report.CleanupActive != 2 {
				t.Fatal(view, report)
			}
		})
	}
}

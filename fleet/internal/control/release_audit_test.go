package control

import (
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"
)

const auditName = "private-name"

// auditFixture has one archive in a real manager, written directly because no
// provider may be called, and both documents that its provider could issue.
func auditFixture(t *testing.T, provider string) (*Engine, evidenceInput, evidenceInput) {
	t.Helper()
	e := lab(t)
	e.Simulated = false
	native, external := sampleTask, sampleTask
	if provider == "anthropic" {
		native = sampleSession
		external = fmt.Sprintf("ant-%x", sha256.Sum256([]byte(native)))[:36]
	}
	auditArchive(t, e, provider, auditName, external)
	report, err := e.Releases()
	if err != nil || len(report.Cases) != 1 {
		t.Fatal(report, err)
	}
	amount, now := 0, e.now()
	bill := evidenceInput{Version: 1, Provider: provider, Generation: 1, RetirementRef: report.Cases[0].RetirementRef,
		JournalRef: report.Cases[0].JournalRef, Kind: "final_bill", Currency: "EUR", Billed: &amount, Statement: native + " final EUR 0.00"}
	release := bill
	release.Kind, release.Currency, release.Billed, release.ReleasedAt = "released", "", nil, &now
	release.Statement = native + " resources released"
	return e, bill, release
}

func auditArchive(t *testing.T, e *Engine, provider, name, external string) {
	t.Helper()
	if err := e.update(func(s *State) error {
		s.Machines[name] = &Machine{Managed: true, Phase: "cleanup_pending", Reason: "archived", BootID: "private-boot",
			Endpoint: Endpoint{Provider: provider, Name: name, Generation: 1, ExternalID: external, EnvironmentID: "private-env"}}
		s.Generations[name] = 1
		o := &Operation{Plan: Plan{Request: Request{ID: "archive-" + name, Provider: provider, Name: name, Generation: 1, Action: "destroy"}},
			Stage: "cleanup_pending", Created: e.now()}
		o.set("blocked", "archived", e.now())
		s.Operations[o.ID] = o
		return nil
	}); err != nil {
		t.Fatal(err)
	}
}

func auditOf(t *testing.T, e *Engine) ReleaseAudit {
	t.Helper()
	before := hash(state(t, e))
	audit, err := e.ReleaseAudit()
	if err != nil {
		t.Fatal(err)
	}
	if hash(state(t, e)) != before {
		t.Fatal("audit changed the state")
	}
	return audit
}

// only returns the single case, after checking why it is incomplete.
func only(t *testing.T, a ReleaseAudit, reasons ...string) AuditedRelease {
	t.Helper()
	complete := len(reasons) == 0
	if len(a.Cases) != 1 || a.Complete != complete || (a.Unresolved == 0) != complete ||
		a.Cases[0].Complete != complete || !slices.Equal(a.Cases[0].Reasons, reasons) || !slices.Equal(a.Reasons, reasons) {
		t.Fatalf("want %v, got %+v", reasons, a)
	}
	return a.Cases[0]
}

// settleAs ends the archive as an earlier answer of that origin did.
func settleAs(t *testing.T, e *Engine, reason string) {
	t.Helper()
	if err := e.update(func(s *State) error {
		settleRetirement(s, s.Operations["archive-"+auditName], s.Machines[auditName], reason, e.now())
		return nil
	}); err != nil {
		t.Fatal(err)
	}
}

func TestReleaseAuditComplete(t *testing.T) {
	for _, provider := range []string{"anthropic", "openai"} {
		t.Run(provider, func(t *testing.T) {
			e, bill, release := auditFixture(t, provider)
			c := only(t, auditOf(t, e), "billing_missing", "release_pending")
			if c.State != "archived_unverified" || c.ReleaseOrigin != "pending" || c.Billed != nil || c.ReleaseRecordedAt != nil ||
				c.RetirementRef != bill.RetirementRef || c.JournalRef != bill.JournalRef {
				t.Fatal(c)
			}
			resource := c.ResourceRef
			if resource != statementResource(provider, bill.Statement) {
				t.Fatal("not the resource named by the document")
			}
			// A bill of zero is no release, and an archive is no bill.
			billed := verifiedEvidence(t, e, bill)
			c = only(t, auditOf(t, e), "release_pending")
			if c.Billed == nil || *c.Billed != 0 || c.ReleaseOrigin != "pending" || c.ResourceRef != resource {
				t.Fatal(c)
			}
			freed := verifiedEvidence(t, e, release)
			audit := auditOf(t, e)
			c = only(t, audit)
			if audit.Simulated || audit.Basis != "recorded_evidence" || c.State != "settled" || c.ReleaseOrigin != "operator_document" ||
				c.RetirementRef != bill.RetirementRef || c.JournalRef != bill.JournalRef || c.ResourceRef != resource ||
				c.Provider != provider || c.Generation != 1 || c.ReleaseEvidenceRef != freed.Confirmation || c.BillingRef != billed.Confirmation ||
				*c.Billed != 0 || c.Currency != "EUR" || !c.ReleasedAt.Equal(*release.ReleasedAt) ||
				!c.ReleaseRecordedAt.Equal(*freed.RecordedAt) || !c.BillRecordedAt.Equal(*billed.RecordedAt) {
				t.Fatalf("%+v", audit)
			}
			raw, _ := json.Marshal(audit)
			for _, private := range []string{auditName, "archive-", "private-", sampleTask, sampleSession, "ant-", "final EUR", "resources released", freed.StatementSHA256} {
				if strings.Contains(string(raw), private) {
					t.Fatal("audit exposes private data")
				}
			}
		})
	}
}

func TestReleaseAuditOrigins(t *testing.T) {
	for reason, want := range map[string]struct {
		origin  string
		reasons []string
	}{
		"provider_confirmed_release": {"provider_receipt", nil},
		"operator_confirmed_release": {"operator_statement", []string{"release_undocumented"}},
	} {
		t.Run(want.origin, func(t *testing.T) {
			e, bill, _ := auditFixture(t, "openai")
			settleAs(t, e, reason)
			c := only(t, auditOf(t, e), append([]string{"billing_missing"}, want.reasons...)...)
			raw, _ := json.Marshal(c)
			if !strings.Contains(string(raw), `"billedCents":null`) {
				t.Fatal("missing bill not explicit")
			}
			verifiedEvidence(t, e, bill)
			c = only(t, auditOf(t, e), want.reasons...)
			if c.ReleaseOrigin != want.origin || c.ReleaseEvidenceRef != "" || c.ReleasedAt != nil || c.ReleaseRecordedAt == nil {
				t.Fatal(c)
			}
		})
	}
}

func TestReleaseAuditNegatives(t *testing.T) {
	settled := func(t *testing.T) *Engine {
		e, bill, release := auditFixture(t, "openai")
		verifiedEvidence(t, e, bill)
		verifiedEvidence(t, e, release)
		return e
	}
	t.Run("nothing recorded", func(t *testing.T) {
		e := lab(t)
		e.Simulated = false
		if a := auditOf(t, e); a.Complete || !slices.Equal(a.Reasons, []string{"no_cases"}) || a.Cases == nil {
			t.Fatal(a)
		}
	})
	t.Run("legacy", func(t *testing.T) {
		e, _, _ := auditFixture(t, "openai")
		settleAs(t, e, "provider_confirmed_release")
		s := state(t, e)
		s.Operations["archive-"+auditName].Retirement = nil
		a, err := e.releaseAudit(s)
		if err != nil {
			t.Fatal(err)
		}
		if c := only(t, a, "billing_missing", "binding_missing"); c.ResourceRef != "" || c.JournalRef != "" || c.ReleaseOrigin != "provider_receipt" {
			t.Fatal(c)
		}
	})
	t.Run("same document", func(t *testing.T) {
		e, bill, release := auditFixture(t, "openai")
		release.Statement = bill.Statement
		verifiedEvidence(t, e, bill)
		verifiedEvidence(t, e, release)
		only(t, auditOf(t, e), "document_repeated")
	})
	t.Run("resource in use", func(t *testing.T) {
		e := settled(t)
		s := state(t, e)
		s.Machines["other"] = &Machine{Phase: "ready", Endpoint: Endpoint{Provider: "openai", Name: "other", Generation: 1, ExternalID: sampleTask}}
		a, err := e.releaseAudit(s)
		if err != nil {
			t.Fatal(err)
		}
		only(t, a, "identity_ambiguous")
	})
	t.Run("resource archived twice", func(t *testing.T) {
		e := settled(t)
		auditArchive(t, e, "openai", "other", sampleTask)
		a := auditOf(t, e)
		if len(a.Cases) != 2 || a.Complete || a.Unresolved != 2 {
			t.Fatal(a)
		}
		for _, c := range a.Cases {
			if !slices.Contains(c.Reasons, "identity_ambiguous") {
				t.Fatal(c)
			}
		}
	})
	t.Run("identity", func(t *testing.T) {
		e, _, _ := auditFixture(t, "openai")
		if err := e.update(func(s *State) error { s.Machines[auditName].EnvironmentID = ""; return nil }); err != nil {
			t.Fatal(err)
		}
		only(t, auditOf(t, e), "billing_missing", "identity_incomplete", "release_pending")
	})
	t.Run("name reused", func(t *testing.T) {
		e := settled(t)
		if err := e.update(func(s *State) error {
			s.Machines[auditName] = &Machine{Phase: "ready", Endpoint: Endpoint{Provider: "openai", Name: auditName, Generation: 2, ExternalID: otherTask}}
			s.Generations[auditName] = 2
			return nil
		}); err != nil {
			t.Fatal(err)
		}
		if c := only(t, auditOf(t, e)); c.Generation != 1 {
			t.Fatal(c)
		}
	})
	t.Run("reserve copy", func(t *testing.T) {
		e := settled(t)
		s := state(t, e)
		s.Mirror = &mirror{Site: "reserve"}
		if a, err := e.releaseAudit(s); err != nil || a.Complete || a.Unresolved != 0 || !slices.Equal(a.Reasons, []string{"replica_copy"}) {
			t.Fatal(a, err)
		}
		s.Mirror.Promoted = true
		if a, err := e.releaseAudit(s); err != nil || !a.Complete {
			t.Fatal(a, err)
		}
	})
	t.Run("contradictory state", func(t *testing.T) {
		e := settled(t)
		s := state(t, e)
		s.Operations["archive-"+auditName].Events = nil
		if a, err := e.releaseAudit(s); !errors.Is(err, ErrState) || a.Complete {
			t.Fatal(a, err)
		}
	})
	t.Run("recorded after the audit clock", func(t *testing.T) {
		e := settled(t)
		at := e.now().Add(-1 * time.Second)
		e.Now = func() time.Time { return at }
		only(t, auditOf(t, e), "record_time_invalid")
	})
	t.Run("same generation settled twice for different resources", func(t *testing.T) {
		e := settled(t)
		s := state(t, e)
		op := *s.Operations["archive-"+auditName]
		op.ID, op.Retirement = "different", nil // older settlement without a resource binding
		s.Operations[op.ID] = &op
		a, err := e.releaseAudit(s)
		if err != nil || len(a.Cases) != 2 || a.Complete || a.Unresolved != 2 {
			t.Fatal(a, err)
		}
		for _, c := range a.Cases {
			if !slices.Contains(c.Reasons, "generation_ambiguous") {
				t.Fatal(c)
			}
		}
	})
}

// The release report lists neither of these, so it cannot tell them apart from
// a manager without pending work.
func TestReleaseAuditUnlistedRetirement(t *testing.T) {
	for status, reason := range map[string]string{
		"uncertain": "retirement_unfinished", "failed": "retirement_unfinished", "completed": "release_unrecorded", "cancelled": "",
	} {
		t.Run(status, func(t *testing.T) {
			e, _, _ := auditFixture(t, "openai")
			s := state(t, e)
			o := s.Operations["archive-"+auditName]
			s.Machines[auditName].Phase, o.Stage = "blocked", "destroy"
			if status == "completed" {
				delete(s.Machines, auditName)
				o.Stage = "done"
			}
			o.set(status, "", e.now())
			if report, err := e.releaseReport(s); err != nil || report.Pending+len(report.Settled) != 0 {
				t.Fatal(report, err)
			}
			a, err := e.releaseAudit(s)
			if err != nil {
				t.Fatal(err)
			}
			switch status {
			case "cancelled":
				if len(a.Cases) != 0 || a.Complete {
					t.Fatal(a)
				}
			case "completed":
				only(t, a, "billing_missing", "binding_missing", reason)
			default:
				if c := only(t, a, "billing_missing", reason); c.State != "unconfirmed" || c.ReleaseOrigin != "pending" || c.ResourceRef == "" {
					t.Fatal(c)
				}
			}
		})
	}
}

func TestReleaseAuditSimulation(t *testing.T) {
	e, bill, release := evidenceFixture(t, "openai")
	verifiedEvidence(t, e, bill)
	verifiedEvidence(t, e, release)
	a := auditOf(t, e)
	c := only(t, a, "simulation")
	if !a.Simulated || c.ReleaseOrigin != "operator_document" || c.Billed == nil {
		t.Fatal(a)
	}
}

// The audit is a separate reading. The release report keeps its answer when a
// bill is missing, and its fields.
func TestReleaseAuditKeepsReleaseReport(t *testing.T) {
	e, _, release := auditFixture(t, "openai")
	verifiedEvidence(t, e, release)
	e.Now = func() time.Time { return time.Unix(1600000600, 0) }
	before, err := e.Releases()
	if err != nil || before.Pending != 0 || len(before.Settled) != 1 || before.Settled[0].Billed != nil {
		t.Fatal(before, err)
	}
	only(t, auditOf(t, e), "billing_missing")
	after, err := e.Releases()
	if err != nil || hash(after) != hash(before) {
		t.Fatal(after, err)
	}
	raw, _ := json.Marshal(after)
	for _, field := range []string{"resourceRef", "releaseOrigin", "complete", "simulated"} {
		if strings.Contains(string(raw), `"`+field+`"`) {
			t.Fatal("release report changed", field)
		}
	}
}

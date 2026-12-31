package control

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"
)

const sampleTask = "12345678-1234-1234-1234-123456789abc"
const sampleSession = "cse_abcdefghijklmnopqrstuvwx"

func evidenceFixture(t *testing.T, provider string) (*Engine, evidenceInput, evidenceInput) {
	t.Helper()
	e := lab(t)
	archivedRequest(t, e, provider, "trial")
	native, external := sampleTask, sampleTask
	if provider == "anthropic" {
		native = sampleSession
		h := sha256.Sum256([]byte(native))
		external = fmt.Sprintf("ant-%x", h[:16])
	}
	if err := e.update(func(s *State) error { s.Machines["trial"].ExternalID = external; return nil }); err != nil {
		t.Fatal(err)
	}
	report, err := e.Releases()
	if err != nil {
		t.Fatal(err)
	}
	item := report.Cases[0]
	amount := 0
	bill := evidenceInput{Version: 1, Provider: provider, Generation: 1, RetirementRef: item.RetirementRef, JournalRef: item.JournalRef,
		Kind: "final_bill", Currency: "EUR", Billed: &amount, Statement: native + " Final charge €0.00"}
	release := bill
	now := e.now()
	release.Kind, release.Currency, release.Billed, release.ReleasedAt = "released", "", nil, &now
	release.Statement = strings.Replace(native, "cse_", "session_", 1) + " resources released"
	return e, bill, release
}

func reviewEvidence(e *Engine, q evidenceInput, confirm string) (EvidenceReview, error) {
	raw, _ := json.Marshal(q)
	return e.RecordEvidence(bytes.NewReader(raw), confirm)
}

func verifiedEvidence(t *testing.T, e *Engine, q evidenceInput) EvidenceReview {
	t.Helper()
	before := hash(state(t, e))
	preview, err := reviewEvidence(e, q, "")
	if err != nil || preview.RecordedAt != nil || preview.Confirmation == "" || hash(state(t, e)) != before {
		t.Fatal(preview, err)
	}
	out, err := reviewEvidence(e, q, preview.Confirmation)
	if err != nil || out.RecordedAt == nil || out.Confirmation != preview.Confirmation {
		t.Fatal(out, err)
	}
	after := state(t, e)
	retry, err := reviewEvidence(e, q, out.Confirmation)
	if err != nil || hash(after) != hash(state(t, e)) || hash(retry) != hash(out) || after.Version != 14 {
		t.Fatal(retry, err)
	}
	return out
}

func TestReleaseEvidenceIndependent(t *testing.T) {
	for _, provider := range []string{"anthropic", "openai"} {
		for _, first := range []string{"bill", "release"} {
			t.Run(provider+"-"+first, func(t *testing.T) {
				e, bill, release := evidenceFixture(t, provider)
				var amount, freed EvidenceReview
				if first == "bill" {
					amount = verifiedEvidence(t, e, bill)
					report, err := e.Releases()
					if err != nil || report.Pending != 1 || len(report.Settled) != 0 || report.Cases[0].Released || *report.Cases[0].Billed != 0 || report.Cases[0].Currency != "EUR" || report.Cases[0].BillingRef != amount.Confirmation {
						t.Fatal(report, err)
					}
					freed = verifiedEvidence(t, e, release)
				} else {
					freed = verifiedEvidence(t, e, release)
					report, err := e.Releases()
					if err != nil || report.Pending != 0 || len(report.Settled) != 1 || report.Settled[0].Billed != nil {
						t.Fatal(report, err)
					}
					amount = verifiedEvidence(t, e, bill)
				}
				report, err := e.Releases()
				if err != nil || report.Pending != 0 || len(report.Settled) != 1 {
					t.Fatal(report, err)
				}
				c := report.Settled[0]
				if c.Reason != "operator_confirmed_release" || c.BillingRef != amount.Confirmation || c.ReleaseEvidenceRef != freed.Confirmation ||
					c.RetirementRef != bill.RetirementRef || c.JournalRef != bill.JournalRef || *c.Billed != 0 || c.Currency != "EUR" || !c.ReleasedAt.Equal(*release.ReleasedAt) {
					t.Fatal(c)
				}
				raw, _ := json.Marshal(state(t, e).Operations["archive-trial"])
				for _, x := range []string{sampleTask, sampleSession, "session_", "Final charge", "resources released"} {
					if bytes.Contains(raw, []byte(x)) {
						t.Fatal("statement retained")
					}
				}
				if _, err := reviewEvidence(e, release, freed.Confirmation); err != nil {
					t.Fatal(err)
				}
			})
		}
	}
}

func TestReleaseEvidenceAfterExistingSettlement(t *testing.T) {
	for _, via := range []string{"provider", "operator"} {
		t.Run(via, func(t *testing.T) {
			e, bill, _ := evidenceFixture(t, "openai")
			if via == "provider" {
				enableProof(e, "openai")
				e.Invoke = func(_ context.Context, c Call) Reply { return gone(c) }
				report, _ := e.Releases()
				if c, err := e.ReconcileRelease(ctx, report.Cases[0].Ref); err != nil || !c.Released {
					t.Fatal(c, err)
				}
			} else if _, err := e.ConfirmRelease("archive-trial", sampleTask, 1); err != nil {
				t.Fatal(err)
			}
			if err := e.update(func(s *State) error {
				s.Machines["trial"] = &Machine{Endpoint: Endpoint{Provider: "openai", Name: "trial", Generation: 2, ExternalID: "another"}, Phase: "ready"}
				s.Generations["trial"] = 2
				return nil
			}); err != nil {
				t.Fatal(err)
			}
			bill.Statement = sampleTask + " Final USD 0.19"
			*bill.Billed, bill.Currency = 19, "USD"
			verifiedEvidence(t, e, bill)
			report, err := e.Releases()
			if err != nil || report.Settled[0].Reason != via+"_confirmed_release" || *report.Settled[0].Billed != 19 || state(t, e).Machines["trial"].Generation != 2 {
				t.Fatal(report, err)
			}
			*bill.Billed = 27
			if _, err = reviewEvidence(e, bill, ""); !errors.Is(err, ErrConflict) {
				t.Fatal(err)
			}
		})
	}
}

func TestReleaseEvidenceRejectsAmbiguousClaims(t *testing.T) {
	e, bill, release := evidenceFixture(t, "openai")
	initial := hash(state(t, e))
	for _, raw := range []string{strings.Repeat(" ", 17000), "{}", `{"version":1,"Version":1}`, `{"x":true}`, `{}{}`} {
		if _, err := e.RecordEvidence(strings.NewReader(raw), ""); !errors.Is(err, ErrInput) {
			t.Fatal(err)
		}
	}
	for i, mutate := range []func(*evidenceInput){
		func(q *evidenceInput) { q.Statement = "Aggregate balance" },
		func(q *evidenceInput) { q.Statement = sampleTask },
		func(q *evidenceInput) { q.Statement = sampleTask + " " + sampleSession },
		func(q *evidenceInput) { q.Statement = "prefix" + sampleTask },
		func(q *evidenceInput) { q.Statement = sampleTask + "x" },
		func(q *evidenceInput) { q.Statement = "abcdef00" + sampleTask[8:] },
		func(q *evidenceInput) { q.Kind = "estimated" },
		func(q *evidenceInput) { q.JournalRef = q.RetirementRef },
		func(q *evidenceInput) { q.RetirementRef = q.JournalRef },
		func(q *evidenceInput) { q.Generation++ },
		func(q *evidenceInput) { q.Provider = "anthropic" },
		func(q *evidenceInput) { q.Billed = nil },
		func(q *evidenceInput) { v := -1; q.Billed = &v },
		func(q *evidenceInput) { q.Currency = "" },
		func(q *evidenceInput) { q.Currency = "JPY" },
		func(q *evidenceInput) { q.ReleasedAt = release.ReleasedAt },
		func(q *evidenceInput) { *q = release; v := e.now().Add(time.Hour); q.ReleasedAt = &v },
		func(q *evidenceInput) { *q = release; v := e.now().Add(-time.Hour); q.ReleasedAt = &v },
	} {
		q := bill
		mutate(&q)
		if _, err := reviewEvidence(e, q, ""); err == nil {
			t.Fatalf("accepted %d", i)
		}
	}
	preview, err := reviewEvidence(e, bill, "")
	if err != nil {
		t.Fatal(err)
	}
	for _, change := range []func(*evidenceInput){
		func(q *evidenceInput) { q.Statement += " extra" },
		func(q *evidenceInput) { v := 10; q.Billed = &v },
		func(q *evidenceInput) { q.Currency = "USD" },
		func(q *evidenceInput) { *q = release },
	} {
		q := bill
		change(&q)
		if _, err = reviewEvidence(e, q, preview.Confirmation); !errors.Is(err, ErrConflict) {
			t.Fatal(err)
		}
	}
	if initial != hash(state(t, e)) {
		t.Fatal("changed on refusal")
	}
}

func TestReleaseEvidenceStaleOrIncomplete(t *testing.T) {
	e, bill, release := evidenceFixture(t, "openai")
	preview, err := reviewEvidence(e, release, "")
	if err != nil {
		t.Fatal(err)
	}
	if err = e.update(func(s *State) error { s.Machines["trial"].EnvironmentID = ""; return nil }); err != nil {
		t.Fatal(err)
	}
	if _, err = reviewEvidence(e, release, preview.Confirmation); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	r, _ := e.Releases()
	release.JournalRef = r.Cases[0].JournalRef
	if _, err = reviewEvidence(e, release, ""); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	bill.JournalRef = r.Cases[0].JournalRef
	if _, err = reviewEvidence(e, bill, ""); !errors.Is(err, ErrIdentity) {
		t.Fatal(err)
	}
	earlierBill(t, e, "trial", bill)
	if s := state(t, e); len(s.Machines) != 1 {
		t.Fatal("bill released a machine")
	}
	s := state(t, e)
	*s.Operations["archive-trial"].Retirement.Bill.Billed = 100
	raw, _ := json.Marshal(s)
	if _, err = e.decode(raw); !errors.Is(err, ErrState) {
		t.Fatal(err)
	}
}

func TestReleaseEvidenceNoAmbiguousSettlement(t *testing.T) {
	e, bill, release := evidenceFixture(t, "openai")
	preview, err := reviewEvidence(e, release, "")
	if err != nil {
		t.Fatal(err)
	}
	if err = e.update(func(s *State) error {
		m := s.Machines["trial"]
		s.Links["pending"] = Link{Source: m.Endpoint}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if _, err = reviewEvidence(e, release, preview.Confirmation); !errors.Is(err, ErrBusy) {
		t.Fatal(err)
	}
	if err = e.update(func(s *State) error { delete(s.Links, "pending"); return nil }); err != nil {
		t.Fatal(err)
	}
	verifiedEvidence(t, e, release)
	if err = e.update(func(s *State) error {
		s.Machines["new"] = &Machine{Endpoint: Endpoint{Provider: "openai", Name: "new", ExternalID: sampleTask, Generation: 1}}
		s.Generations["new"] = 1
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if _, err = reviewEvidence(e, bill, ""); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
}

func TestReleaseEvidenceDifferentPreviewsCannotOverwrite(t *testing.T) {
	e, a, _ := evidenceFixture(t, "openai")
	b := a
	b.Currency = "USD"
	ch := make(chan error, 2)
	var previews []EvidenceReview
	claims := []evidenceInput{a, b}
	for _, q := range claims {
		p, err := reviewEvidence(e, q, "")
		if err != nil {
			t.Fatal(err)
		}
		previews = append(previews, p)
	}
	for i, q := range claims {
		go func() { _, err := reviewEvidence(e, q, previews[i].Confirmation); ch <- err }()
	}
	x, y := <-ch, <-ch
	if (x == nil) == (y == nil) {
		t.Fatal(x, y)
	}
	for _, err := range []error{x, y} {
		if err != nil && !errors.Is(err, ErrConflict) {
			t.Fatal(err)
		}
	}
	r, err := e.Releases()
	if err != nil || r.Pending != 1 || r.Cases[0].Billed == nil {
		t.Fatal(r, err)
	}
}

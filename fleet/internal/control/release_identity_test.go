package control

import (
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"
)

const otherTask = "87654321-4321-4321-4321-cba987654321"

// Two archives whose environment the manager never learned.
func unidentified(t *testing.T) (*Engine, map[string]evidenceInput) {
	t.Helper()
	e := lab(t)
	natives := map[string]string{"first": sampleTask, "second": otherTask}
	for name := range natives {
		archivedRequest(t, e, "openai", name)
	}
	if err := e.update(func(s *State) error {
		for name, id := range natives {
			s.Machines[name].ExternalID, s.Machines[name].EnvironmentID, s.Machines[name].BootID = id, "", ""
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	s, now, out := state(t, e), e.now(), map[string]evidenceInput{}
	for name, id := range natives {
		o := s.Operations["archive-"+name]
		out[name] = evidenceInput{Version: 1, Provider: "openai", Generation: 1, RetirementRef: retirementRef(o),
			JournalRef: releaseJournalRef(s.Machines[name], o), Kind: "released", ReleasedAt: &now, Statement: id + " resources released"}
	}
	return e, out
}

func TestReleaseIdentityTellsSwapFromMissing(t *testing.T) {
	e, claims := unidentified(t)
	before := hash(state(t, e))
	for name, q := range claims {
		if _, err := reviewEvidence(e, q, ""); !errors.Is(err, ErrIdentity) || !errors.Is(err, ErrConflict) {
			t.Fatal(name, err)
		}
		// Stating the exact digest is not a way around the missing identity.
		r := EvidenceReview{Provider: q.Provider, Generation: q.Generation, RetirementRef: q.RetirementRef, JournalRef: q.JournalRef,
			StatementSHA256: textHash(q.Statement), Kind: q.Kind, ReleasedAt: q.ReleasedAt}
		confirm := r.digest(e.Simulated, statementResource(q.Provider, q.Statement))
		if _, err := reviewEvidence(e, q, confirm); !errors.Is(err, ErrIdentity) {
			t.Fatal(name, err)
		}
	}
	a, b := claims["first"], claims["second"]
	late := e.now().Add(time.Hour)
	for name, change := range map[string]func(*evidenceInput){
		"statement":  func(q *evidenceInput) { q.Statement = b.Statement },
		"retirement": func(q *evidenceInput) { q.RetirementRef = b.RetirementRef },
		"journal":    func(q *evidenceInput) { q.JournalRef = b.JournalRef },
		"references": func(q *evidenceInput) { q.RetirementRef, q.JournalRef = b.RetirementRef, b.JournalRef },
		"generation": func(q *evidenceInput) { q.Generation = 2 },
		"time":       func(q *evidenceInput) { q.ReleasedAt = &late },
	} {
		q := a
		change(&q)
		if _, err := reviewEvidence(e, q, ""); !errors.Is(err, ErrConflict) || errors.Is(err, ErrIdentity) {
			t.Fatal(name, err)
		}
	}
	// A second machine with the same resource makes the document ambiguous.
	s := state(t, e)
	s.Machines["second"].ExternalID = sampleTask
	if _, err := e.evidence(s, EvidenceReview{Provider: "openai", Generation: 1, RetirementRef: a.RetirementRef, JournalRef: a.JournalRef,
		Kind: "released", ReleasedAt: a.ReleasedAt}, resourceRef("openai", sampleTask), false); !errors.Is(err, ErrConflict) || errors.Is(err, ErrIdentity) {
		t.Fatal(err)
	}
	if before != hash(state(t, e)) {
		t.Fatal("changed on refusal")
	}
}

func TestReleaseIdentityRequestRef(t *testing.T) {
	e, claims := unidentified(t)
	s := state(t, e)
	report, err := e.Releases()
	if err != nil || len(report.Cases) != 2 {
		t.Fatal(report, err)
	}
	seen := map[string]bool{}
	for _, c := range report.Cases {
		for name, q := range claims {
			if q.RetirementRef == c.RetirementRef && c.RequestRef == stepID(s.Operations["create-"+name], "create") {
				seen[name] = true
			}
		}
	}
	if len(seen) != 2 {
		t.Fatal(report.Cases)
	}
	m, o := s.Machines["first"], *s.Operations["create-first"]
	o.ID = "create-again"
	s.Operations[o.ID] = &o
	if requestRef(s, m) != "" {
		t.Fatal("chose between two creations")
	}
	// A creation that never got past its own step produced no resource.
	o.Index = 0
	if requestRef(s, m) != stepID(s.Operations["create-first"], "create") {
		t.Fatal("refused creation counted")
	}
	delete(s.Operations, "create-first")
	if requestRef(s, m) != "" {
		t.Fatal("invented a creation")
	}
}

// The reference of an archive includes its environment. Completing it later
// under a recorded bill leaves a state that no manager can read. Only earlier
// managers recorded such a bill.
func TestReleaseIdentityCannotBeFilledInUnderABill(t *testing.T) {
	e, claims := unidentified(t)
	bill, amount := claims["first"], 0
	bill.Kind, bill.ReleasedAt, bill.Billed, bill.Currency = "final_bill", nil, &amount, "EUR"
	bill.Statement = strings.Replace(bill.Statement, "resources released", "final EUR 0.00", 1)
	fill := func() error {
		s := state(t, e)
		s.Machines["first"].EnvironmentID = "environment"
		raw, err := json.Marshal(s)
		if err != nil {
			t.Fatal(err)
		}
		_, err = e.decode(raw)
		return err
	}
	if err := fill(); err != nil {
		t.Fatal(err)
	}
	if _, err := reviewEvidence(e, bill, ""); !errors.Is(err, ErrIdentity) {
		t.Fatal(err)
	}
	earlierBill(t, e, "first", bill)
	if err := fill(); !errors.Is(err, ErrState) {
		t.Fatal(err)
	}
}

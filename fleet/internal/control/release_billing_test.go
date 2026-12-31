package control

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func billFor(q evidenceInput) evidenceInput {
	amount := 0
	q.Kind, q.ReleasedAt, q.Billed, q.Currency = "final_bill", nil, &amount, "EUR"
	q.Statement = strings.Replace(q.Statement, "resources released", "final EUR 0.00", 1)
	return q
}

// earlierBill stores a bill the way managers did before they required the
// environment. The record is the same, only the refusal is new.
func earlierBill(t *testing.T, e *Engine, name string, q evidenceInput) EvidenceReview {
	t.Helper()
	r := EvidenceReview{Provider: q.Provider, Generation: q.Generation, RetirementRef: q.RetirementRef, JournalRef: q.JournalRef,
		StatementSHA256: textHash(q.Statement), Kind: q.Kind, Billed: q.Billed, Currency: q.Currency}
	r.Confirmation = r.digest(e.Simulated, statementResource(q.Provider, q.Statement))
	now := e.now()
	r.RecordedAt = &now
	if err := e.update(func(s *State) error {
		o := s.Operations["archive-"+name]
		o.Retirement = retirementIdentity(o, s.Machines[name])
		o.Retirement.Bill = &r
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if v := state(t, e).Version; v != 14 {
		t.Fatal(v)
	}
	return r
}

func prepared(external, environment string) *turnRecord {
	r := &turnRecord{External: external}
	raw, _ := json.Marshal(map[string]any{"prep": map[string]any{"environmentId": environment, "bootId": strings.Repeat("b", 64)}})
	if err := json.Unmarshal(raw, r); err != nil {
		panic(err)
	}
	return r
}

func identify(t *testing.T, e *Engine, name string, r *turnRecord) {
	t.Helper()
	if err := e.update(func(s *State) error { r.identify(s, s.Machines[name]); return nil }); err != nil {
		t.Fatal(err)
	}
}

func currentRef(t *testing.T, e *Engine, q evidenceInput) evidenceInput {
	t.Helper()
	report, err := e.Releases()
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range report.Cases {
		if c.RetirementRef == q.RetirementRef {
			q.JournalRef = c.JournalRef
			return q
		}
	}
	t.Fatal("archive not pending")
	return q
}

func TestReleaseBillWaitsForIdentity(t *testing.T) {
	e, claims := unidentified(t)
	before := hash(state(t, e))
	first, second := billFor(claims["first"]), billFor(claims["second"])
	for _, q := range []evidenceInput{first, second} {
		r := EvidenceReview{Provider: q.Provider, Generation: q.Generation, RetirementRef: q.RetirementRef, JournalRef: q.JournalRef,
			StatementSHA256: textHash(q.Statement), Kind: q.Kind, Billed: q.Billed, Currency: q.Currency}
		// The exact digest, as confirmed after a preview by an earlier CLI.
		for _, confirm := range []string{"", r.digest(e.Simulated, statementResource(q.Provider, q.Statement))} {
			_, err := reviewEvidence(e, q, confirm)
			if !errors.Is(err, ErrIdentity) {
				t.Fatal(err)
			}
			for _, private := range []string{sampleTask, otherTask, "first", "second", "EUR"} {
				if strings.Contains(err.Error(), private) {
					t.Fatal("refusal exposes private data")
				}
			}
		}
	}
	for name, change := range map[string]func(*evidenceInput){
		"statement":  func(q *evidenceInput) { q.Statement = second.Statement },
		"retirement": func(q *evidenceInput) { q.RetirementRef = second.RetirementRef },
		"journal":    func(q *evidenceInput) { q.JournalRef = second.JournalRef },
		"references": func(q *evidenceInput) { q.RetirementRef, q.JournalRef = second.RetirementRef, second.JournalRef },
		"generation": func(q *evidenceInput) { q.Generation = 2 },
	} {
		q := first
		change(&q)
		if _, err := reviewEvidence(e, q, ""); !errors.Is(err, ErrConflict) || errors.Is(err, ErrIdentity) {
			t.Fatal(name, err)
		}
	}
	if before != hash(state(t, e)) {
		t.Fatal("changed on refusal")
	}

	// The record of another task proves nothing about this one.
	identify(t, e, "first", prepared(otherTask, "env-first"))
	if before != hash(state(t, e)) {
		t.Fatal("identity taken from another task")
	}
	identify(t, e, "first", prepared(sampleTask, "env-first"))
	identify(t, e, "second", prepared(otherTask, "env-first"))
	if s := state(t, e); s.Machines["first"].EnvironmentID != "env-first" || s.Machines["second"].EnvironmentID != "" {
		t.Fatal("identity shared or missing")
	}
	// The document stays the same. Only the reference has to be read again.
	if _, err := reviewEvidence(e, first, ""); !errors.Is(err, ErrConflict) || errors.Is(err, ErrIdentity) {
		t.Fatal(err)
	}
	first = currentRef(t, e, first)
	bill := verifiedEvidence(t, e, first)
	report, err := e.Releases()
	if err != nil || report.Pending != 2 || len(report.Settled) != 0 || len(state(t, e).Machines) != 2 {
		t.Fatal("a bill freed a slot", report, err)
	}
	raw, _ := json.Marshal(report)
	op, _ := json.Marshal(state(t, e).Operations["archive-first"].Retirement)
	for _, private := range []string{sampleTask, otherTask, "env-first", "final EUR"} {
		if strings.Contains(string(raw)+string(op), private) {
			t.Fatal("private data retained")
		}
	}
	freed := claims["first"]
	freed.JournalRef = first.JournalRef
	verifiedEvidence(t, e, freed)
	report, err = e.Releases()
	if err != nil || report.Pending != 1 || len(report.Settled) != 1 || report.Settled[0].BillingRef != bill.Confirmation ||
		state(t, e).Machines["second"] == nil {
		t.Fatal(report, err)
	}
	if _, err = reviewEvidence(e, second, ""); !errors.Is(err, ErrIdentity) {
		t.Fatal(err)
	}
}

func TestReleaseEarlierBillWithoutEnvironment(t *testing.T) {
	e, claims := unidentified(t)
	bill := billFor(claims["first"])
	old := earlierBill(t, e, "first", bill)
	before := hash(state(t, e))
	for _, confirm := range []string{"", old.Confirmation} {
		if r, err := reviewEvidence(e, bill, confirm); err != nil || hash(r) != hash(old) {
			t.Fatal(r, err)
		}
	}
	other, amount := bill, 19
	other.Billed = &amount
	if _, err := reviewEvidence(e, other, ""); !errors.Is(err, ErrConflict) || errors.Is(err, ErrIdentity) {
		t.Fatal(err)
	}
	if _, err := reviewEvidence(e, claims["first"], ""); !errors.Is(err, ErrIdentity) {
		t.Fatal(err)
	}
	if _, err := e.ConfirmRelease("archive-first", sampleTask, 1); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	identify(t, e, "first", prepared(sampleTask, "env-first"))
	if before != hash(state(t, e)) {
		t.Fatal("history changed")
	}
	report, err := e.Releases()
	if err != nil || report.Pending != 2 || len(report.Settled) != 0 {
		t.Fatal(report, err)
	}
	for _, c := range report.Cases {
		if billed := c.RetirementRef == bill.RetirementRef; (c.Billed != nil) != billed || billed && c.BillingRef != old.Confirmation || c.Released {
			t.Fatal(c)
		}
	}
	// The other archive is not held back by this one.
	identify(t, e, "second", prepared(otherTask, "env-second"))
	verifiedEvidence(t, e, currentRef(t, e, billFor(claims["second"])))
	if hash(state(t, e).Operations["archive-first"].Retirement.Bill) != hash(old) {
		t.Fatal("earlier bill rewritten")
	}
}

// The end of a turn can be recorded after its machine was archived, and that
// is where a missing identity is completed from the adapter's own journal.
func TestReleaseLateTurnAndBill(t *testing.T) {
	for _, billed := range []bool{false, true} {
		name := "unbilled"
		if billed {
			name = "billed"
		}
		t.Run(name, func(t *testing.T) {
			e, home := turnLab(t)
			adapter := *e
			e.Invoke = func(ctx context.Context, c Call) Reply {
				switch c.Action {
				case "destroy":
					return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
				case "bootstrap":
					return problem("blocked", "turn_running")
				}
				return adapter.call(ctx, c)
			}
			if _, err := turnRun(e, 0); err != nil {
				t.Fatal(err)
			}
			id := provisionID("proof")
			if err := e.update(func(s *State) error {
				o := s.Operations[id]
				o.Pending = nil
				o.set("failed", "turn_cancelled", e.now())
				s.Machines[o.Name].Phase = "blocked"
				return nil
			}); err != nil {
				t.Fatal(err)
			}
			turn := state(t, e).Operations[id]
			archive := submit(t, e, Request{ID: "archive-" + turn.Name, Action: "destroy", Name: turn.Name, Generation: turn.Generation}, "blocked")
			s := state(t, e)
			m := s.Machines[turn.Name]
			if m.Phase != "cleanup_pending" || m.EnvironmentID != "" || len(s.Jobs) != 0 {
				t.Fatal(m, s.Jobs)
			}
			amount := 0
			bill := evidenceInput{Version: 1, Provider: "openai", Generation: turn.Generation, RetirementRef: retirementRef(archive),
				JournalRef: releaseJournalRef(m, archive), Kind: "final_bill", Billed: &amount, Currency: "EUR", Statement: m.ExternalID + " final EUR 0.00"}
			var old EvidenceReview
			if billed {
				old = earlierBill(t, e, turn.Name, bill)
			}

			path := filepath.Join(home, ".local", "state", "fleet", "openai", "requests", stepID(turn, "create")+".json")
			raw, err := os.ReadFile(path)
			var journal map[string]any
			if err != nil || json.Unmarshal(raw, &journal) != nil {
				t.Fatal(err)
			}
			journal["prep"] = map[string]any{"environmentId": "env-late", "bootId": strings.Repeat("b", 64)}
			raw, _ = json.Marshal(journal)
			if err = os.WriteFile(path, raw, 0600); err != nil {
				t.Fatal(err)
			}
			if changed, err := e.reconcileTurns(ctx, state(t, e)); err != nil || !changed {
				t.Fatal(changed, err)
			}
			s = state(t, e)
			if s.Jobs["proof"].Status != "failed" || s.Machines[turn.Name] == nil {
				t.Fatal(s.Jobs)
			}
			if billed {
				if s.Machines[turn.Name].EnvironmentID != "" || hash(s.Operations[archive.ID].Retirement.Bill) != hash(old) {
					t.Fatal("identity completed under a bill")
				}
				return
			}
			if s.Machines[turn.Name].EnvironmentID != "env-late" {
				t.Fatal("identity not completed")
			}
			verifiedEvidence(t, e, currentRef(t, e, bill))
			if len(state(t, e).Machines) != 1 {
				t.Fatal("bill released a machine")
			}
		})
	}
}

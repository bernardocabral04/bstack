package control

import (
	"errors"
	"strings"
	"testing"
	"time"
)

func TestReleaseBeforeRetirement(t *testing.T) {
	for _, provider := range []string{"anthropic", "openai"} {
		t.Run(provider, func(t *testing.T) {
			e, bill, release := evidenceFixture(t, provider)
			created := state(t, e).Operations["archive-trial"].Created
			now := created.Add(time.Hour)
			e.Now = func() time.Time { return now }
			early, future := created.Add(-time.Nanosecond), now.Add(time.Nanosecond)
			atRetirement := release
			atRetirement.ReleasedAt = &created
			release.ReleasedAt = &early

			resource := statementResource(provider, release.Statement)
			review := func(q evidenceInput) EvidenceReview {
				r := EvidenceReview{Provider: q.Provider, Generation: q.Generation, RetirementRef: q.RetirementRef, JournalRef: q.JournalRef,
					StatementSHA256: textHash(q.Statement), Kind: q.Kind, ReleasedAt: q.ReleasedAt}
				r.Confirmation = r.digest(e.Simulated, resource)
				return r
			}
			// Neither the preview nor the exact digest may record an early release.
			refuse := func(name string, q evidenceInput, confirm string, isEarly bool) {
				t.Helper()
				before := hash(state(t, e))
				out, err := reviewEvidence(e, q, confirm)
				if !errors.Is(err, ErrConflict) || errors.Is(err, ErrEarlyRelease) != isEarly || errors.Is(err, ErrIdentity) {
					t.Fatal(name, err)
				}
				if hash(out) != hash(EvidenceReview{}) || hash(state(t, e)) != before {
					t.Fatal(name, "changed on refusal")
				}
			}
			refuseAll := func() {
				t.Helper()
				refuse("preview", release, "", true)
				refuse("exact digest", release, review(release).Confirmation, true)
				refuse("another digest", release, strings.Repeat("0", 64), false)
				for name, change := range map[string]func(*evidenceInput){
					"future": func(q *evidenceInput) { q.ReleasedAt = &future },
					"statement": func(q *evidenceInput) {
						q.Statement = strings.NewReplacer("12345678-", "87654321-", "_abcdef", "_fedcba").Replace(q.Statement)
					},
					"journal":    func(q *evidenceInput) { q.JournalRef = q.RetirementRef },
					"retirement": func(q *evidenceInput) { q.RetirementRef = q.JournalRef },
					"generation": func(q *evidenceInput) { q.Generation++ },
				} {
					q := release
					change(&q)
					refuse(name, q, "", false)
				}
			}
			refuseAll()

			// The same early document, with one other requirement unmet at a time.
			// The commit path must leave the state in memory untouched as well.
			for name, c := range map[string]struct {
				change func(*State, *Machine)
				early  bool
			}{
				"nothing else":        {func(*State, *Machine) {}, true},
				"environment missing": {func(_ *State, m *Machine) { m.EnvironmentID = "" }, false},
				"environment invalid": {func(_ *State, m *Machine) { m.EnvironmentID = "not an id" }, false},
				"duplicate resource": {func(s *State, m *Machine) {
					other := *m
					other.Name = "other"
					s.Machines["other"] = &other
				}, false},
				"link pending": {func(s *State, m *Machine) { s.Links["pending"] = Link{Source: m.Endpoint} }, false},
				"job running": {func(s *State, m *Machine) {
					var j Job
					j.Name, j.Status = m.Name, "running"
					s.Jobs = map[string]Job{"active": j}
				}, false},
			} {
				s := state(t, e)
				m, o := s.Machines["trial"], s.Operations["archive-trial"]
				c.change(s, m)
				q := release
				q.JournalRef = releaseJournalRef(m, o)
				before := hash(s)
				for _, commit := range []bool{false, true} {
					out, err := e.evidence(s, review(q), resource, commit)
					if !errors.Is(err, ErrConflict) || errors.Is(err, ErrEarlyRelease) != c.early || errors.Is(err, ErrIdentity) {
						t.Fatal(name, commit, err)
					}
					if hash(out) != hash(EvidenceReview{}) || hash(s) != before {
						t.Fatal(name, commit, "changed on refusal")
					}
				}
			}
			now = created.Add(-time.Second)
			refuse("clock before the retirement", release, "", false)
			now = created.Add(time.Hour)

			// A recorded bill changes neither answer and never frees the slot.
			verifiedEvidence(t, e, bill)
			refuseAll()
			report, err := e.Releases()
			if err != nil || report.Pending != 1 || len(report.Settled) != 0 || report.Cases[0].Released {
				t.Fatal(report, err)
			}

			// The instant of the retirement itself is still accepted. After that the
			// early document conflicts with the record.
			verifiedEvidence(t, e, atRetirement)
			refuse("already recorded", release, "", false)
		})
	}
}

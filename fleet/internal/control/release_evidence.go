package control

import (
	"crypto/sha256"
	"fmt"
	"io"
	"regexp"
	"strings"
	"time"
)

// These are operator observations, never release-v1 adapter replies. The
// operator verifies provenance, scope and meaning. Fleet checks attribution.
type evidenceInput struct {
	Version       int        `json:"version"`
	Provider      string     `json:"provider"`
	Generation    int        `json:"generation"`
	RetirementRef string     `json:"retirementRef"`
	JournalRef    string     `json:"journalRef"`
	Statement     string     `json:"statement"`
	Kind          string     `json:"kind"`
	ReleasedAt    *time.Time `json:"releasedAt,omitempty"`
	Billed        *int       `json:"billedCents,omitempty"`
	Currency      string     `json:"currency,omitempty"`
}

// Only the statement digest and the reviewed facts survive the command.
type EvidenceReview struct {
	Provider        string     `json:"provider"`
	Generation      int        `json:"generation"`
	RetirementRef   string     `json:"retirementRef"`
	JournalRef      string     `json:"journalRef"`
	StatementSHA256 string     `json:"statementSha256"`
	Kind            string     `json:"kind"`
	ReleasedAt      *time.Time `json:"releasedAt,omitempty"`
	Billed          *int       `json:"billedCents,omitempty"`
	Currency        string     `json:"currency,omitempty"`
	Confirmation    string     `json:"confirmation"`
	RecordedAt      *time.Time `json:"recordedAt,omitempty"`
}

type retirementRecord struct {
	JournalRef  string          `json:"journalRef"`
	ResourceRef string          `json:"resourceRef"`
	Bill        *EvidenceReview `json:"bill,omitempty"`
	Release     *EvidenceReview `json:"release,omitempty"`
}

func resourceRef(provider, external string) string {
	return hash([]string{"release-resource-v1", provider, external})
}

// Preserve the binding for a final bill arriving after settlement, including
// after reuse of the machine name. Older settlements have no such binding.
func retirementIdentity(o *Operation, m *Machine) *retirementRecord {
	return &retirementRecord{JournalRef: releaseJournalRef(m, o), ResourceRef: resourceRef(m.Provider, m.ExternalID)}
}

func settleRetirement(s *State, o *Operation, m *Machine, reason string, now time.Time) {
	if o.Retirement == nil {
		o.Retirement = retirementIdentity(o, m)
	}
	delete(s.Machines, m.Name)
	o.Index = len(o.Steps)
	o.Stage = "done"
	o.set("completed", reason, now)
}

var providerLocator = regexp.MustCompile(`(?:session_|cse_)[a-zA-Z0-9]{24}|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}`)

func locatorChar(b byte) bool {
	return b == '_' || b == '-' || '0' <= b && b <= '9' || 'a' <= b && b <= 'z' || 'A' <= b && b <= 'Z'
}

// Require one native locator in the individual excerpt. A Fleet digest,
// aggregate statement, ambiguous row or prefix is not an identifier.
func statementResource(provider, text string) string {
	found := providerLocator.FindAllStringIndex(text, 2)
	if len(found) != 1 || strings.IndexByte(text, 0) >= 0 {
		return ""
	}
	a, b := found[0][0], found[0][1]
	if a > 0 && locatorChar(text[a-1]) || b < len(text) && locatorChar(text[b]) || strings.TrimSpace(text[:a]+text[b:]) == "" {
		return ""
	}
	native := text[a:b]
	switch {
	case provider == "openai" && len(native) == 36:
		return resourceRef(provider, native)
	case provider == "anthropic" && len(native) != 36:
		canonical := "cse_" + native[strings.IndexByte(native, '_')+1:]
		return resourceRef(provider, "ant-"+fmt.Sprintf("%x", sha256.Sum256([]byte(canonical)))[:32])
	}
	return ""
}

func (r EvidenceReview) digest(simulated bool, resource string) string {
	r.Confirmation, r.RecordedAt = "", nil
	return hash([]any{"operator-evidence-v1", simulated, resource, r})
}

func (r EvidenceReview) valid() bool {
	if r.Generation < 1 || !journalHash.MatchString(r.RetirementRef) || !journalHash.MatchString(r.JournalRef) ||
		!journalHash.MatchString(r.StatementSHA256) || (r.Provider != "anthropic" && r.Provider != "openai") {
		return false
	}
	switch r.Kind {
	case "final_bill":
		return r.Billed != nil && *r.Billed >= 0 && int64(*r.Billed) <= (1<<53)-1 && (r.Currency == "EUR" || r.Currency == "USD") && r.ReleasedAt == nil
	case "released":
		if r.ReleasedAt == nil || r.ReleasedAt.IsZero() || r.Billed != nil || r.Currency != "" {
			return false
		}
		_, offset := r.ReleasedAt.Zone()
		return offset == 0
	}
	return false
}

func (rec *retirementRecord) valid(s *State, o *Operation) bool {
	if o.Action != "destroy" || !journalHash.MatchString(rec.JournalRef) || !journalHash.MatchString(rec.ResourceRef) {
		return false
	}
	if o.Stage == "cleanup_pending" {
		m := s.Machines[o.Name]
		if m == nil || m.Generation != o.Generation || m.Phase != "cleanup_pending" || retirement(s, m) != o ||
			rec.JournalRef != releaseJournalRef(m, o) || rec.ResourceRef != resourceRef(m.Provider, m.ExternalID) || rec.Release != nil {
			return false
		}
	} else if o.Stage != "done" || o.Status != "completed" || (o.Reason != "operator_confirmed_release" && o.Reason != "provider_confirmed_release") {
		return false
	}
	for kind, r := range map[string]*EvidenceReview{"final_bill": rec.Bill, "released": rec.Release} {
		if r == nil {
			continue
		}
		if !r.valid() || r.Kind != kind || r.Provider != o.Provider || r.Generation != o.Generation || r.RetirementRef != retirementRef(o) ||
			r.JournalRef != rec.JournalRef || r.Confirmation != r.digest(s.Simulated, rec.ResourceRef) || r.RecordedAt == nil || r.RecordedAt.Before(o.Created) {
			return false
		}
		if kind == "released" && (o.Reason != "operator_confirmed_release" || r.ReleasedAt.Before(o.Created) || r.ReleasedAt.After(*r.RecordedAt) ||
			len(o.Events) == 0 || !lastEvent(o).Equal(*r.RecordedAt)) {
			return false
		}
	}
	return true
}

// RecordEvidence previews the exact statement by default. A confirmed call
// rechecks the same generation under the state lock. No provider is contacted.
func (e *Engine) RecordEvidence(in io.Reader, confirm string) (EvidenceReview, error) {
	const limit = 16 << 10
	raw, err := io.ReadAll(io.LimitReader(in, limit+1))
	var q evidenceInput
	if err != nil || len(raw) > limit || strict(raw, &q) != nil || q.Version != 1 || confirm != "" && !journalHash.MatchString(confirm) {
		return EvidenceReview{}, ErrInput
	}
	resource := statementResource(q.Provider, q.Statement)
	r := EvidenceReview{Provider: q.Provider, Generation: q.Generation, RetirementRef: q.RetirementRef, JournalRef: q.JournalRef,
		StatementSHA256: fmt.Sprintf("%x", sha256.Sum256([]byte(q.Statement))), Kind: q.Kind, ReleasedAt: q.ReleasedAt, Billed: q.Billed, Currency: q.Currency}
	if resource == "" || !r.valid() {
		return EvidenceReview{}, ErrInput
	}
	r.Confirmation = r.digest(e.Simulated, resource)
	if confirm != "" && confirm != r.Confirmation {
		return EvidenceReview{}, ErrConflict
	}
	s, err := e.Read()
	if err != nil {
		return EvidenceReview{}, err
	}
	out, err := e.evidence(s, r, resource, false)
	if err != nil || confirm == "" || out.RecordedAt != nil {
		return out, err
	}
	err = e.update(func(s *State) error {
		out, err = e.evidence(s, r, resource, true)
		return err
	})
	return out, err
}

func (e *Engine) evidence(s *State, r EvidenceReview, resource string, commit bool) (EvidenceReview, error) {
	var o *Operation
	for _, op := range s.Operations {
		if op.Action != "destroy" {
			continue
		}
		if retirementRef(op) == r.RetirementRef {
			o = op
			continue
		}
		if op.Retirement != nil && op.Retirement.ResourceRef == resource {
			return EvidenceReview{}, ErrConflict
		}
	}
	if o == nil || o.Provider != r.Provider || o.Generation != r.Generation {
		return EvidenceReview{}, ErrConflict
	}
	m := s.Machines[o.Name]
	rec := o.Retirement
	if o.Stage == "cleanup_pending" {
		if m == nil || m.Generation != r.Generation || !m.Managed || m.Phase != "cleanup_pending" || retirement(s, m) != o ||
			duplicateResource(s, m) || !idRE.MatchString(m.ExternalID) {
			return EvidenceReview{}, ErrConflict
		}
		if rec == nil {
			rec = retirementIdentity(o, m)
		}
	} else {
		if m != nil && m.Generation == o.Generation || len(o.Events) == 0 || o.Pending != nil {
			return EvidenceReview{}, ErrState
		}
		last := o.Events[len(o.Events)-1]
		if last.At.IsZero() || last.Status != o.Status || last.Reason != o.Reason || last.Stage != o.Stage {
			return EvidenceReview{}, ErrState
		}
		for _, active := range s.Machines {
			if active.Provider == r.Provider && resourceRef(active.Provider, active.ExternalID) == resource {
				return EvidenceReview{}, ErrConflict
			}
		}
	}
	if rec == nil || rec.JournalRef != r.JournalRef || rec.ResourceRef != resource {
		return EvidenceReview{}, ErrConflict
	}
	prior := rec.Bill
	if r.Kind == "released" {
		prior = rec.Release
	}
	if prior != nil {
		if prior.Confirmation != r.Confirmation {
			return EvidenceReview{}, ErrConflict
		}
		return *prior, nil
	}
	now := e.now()
	if now.Before(o.Created) {
		return EvidenceReview{}, ErrConflict
	}
	if r.Kind == "released" && (o.Stage != "cleanup_pending" || r.ReleasedAt.After(now)) {
		return EvidenceReview{}, ErrConflict
	}
	if r.Kind == "released" && r.ReleasedAt.Before(o.Created) {
		// Name the time only when nothing else stands in the way. Any other
		// obstacle keeps the general conflict. Neither answer records anything.
		if !idRE.MatchString(m.EnvironmentID) || s.busy(m.Name) || hasRelatedLink(s, m.Name) {
			return EvidenceReview{}, ErrConflict
		}
		return EvidenceReview{}, ErrEarlyRelease
	}
	// The statement names this exact resource, so this is not a swapped
	// document. It still cannot release anything without the environment. A
	// bill would bind the archive to a reference that lacks it, and the identity
	// could then never be completed. Bills recorded earlier returned above.
	if o.Stage == "cleanup_pending" && !idRE.MatchString(m.EnvironmentID) {
		return EvidenceReview{}, ErrIdentity
	}
	if r.Kind == "released" && (s.busy(m.Name) || hasRelatedLink(s, m.Name)) {
		return EvidenceReview{}, ErrBusy
	}
	if !commit {
		return r, nil
	}
	r.RecordedAt = &now
	o.Retirement = rec
	if r.Kind == "final_bill" {
		rec.Bill = &r
	} else {
		rec.Release = &r
		settleRetirement(s, o, m, "operator_confirmed_release", now)
	}
	return r, nil
}

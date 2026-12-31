package control

import (
	"slices"
	"strings"
	"time"
)

// ReleaseAudit tells whether the release and the bill of every retired cloud
// generation are both on record. It reads what the manager stored, never the
// provider. A complete audit authorises nothing.
type ReleaseAudit struct {
	Basis      string           `json:"basis"` // always "recorded_evidence"
	Simulated  bool             `json:"simulated"`
	Complete   bool             `json:"complete"`
	Unresolved int              `json:"unresolved"`
	Reasons    []string         `json:"reasons"` // every distinct reason below, and those of the whole reading
	Cases      []AuditedRelease `json:"cases"`
}

// AuditedRelease has references only: no name, locator, operation ID or text
// of a document. An absent field is unknown to the manager, never zero.
type AuditedRelease struct {
	RetirementRef string `json:"retirementRef"`
	JournalRef    string `json:"journalRef,omitempty"`
	ResourceRef   string `json:"resourceRef,omitempty"`
	Provider      string `json:"provider"`
	Generation    int    `json:"generation"`
	// cleanup_pending and archived_unverified as in ReleaseCase, settled, or
	// unconfirmed for a retirement that the release report does not list.
	State string `json:"state"`
	// pending, provider_receipt, operator_document or operator_statement.
	ReleaseOrigin string `json:"releaseOrigin"`
	// Only an operator's document leaves a reference and the time of the
	// release. A provider receipt leaves the time when it was recorded.
	ReleaseEvidenceRef string     `json:"releaseEvidenceRef,omitempty"`
	ReleasedAt         *time.Time `json:"releasedAt,omitempty"`
	ReleaseRecordedAt  *time.Time `json:"releaseRecordedAt,omitempty"`
	BillingRef         string     `json:"billingRef,omitempty"`
	Billed             *int       `json:"billedCents"`
	Currency           string     `json:"currency,omitempty"`
	BillRecordedAt     *time.Time `json:"billRecordedAt,omitempty"`
	Complete           bool       `json:"complete"`
	Reasons            []string   `json:"reasons"`
}

// ReleaseAudit reads one manager snapshot. It never invokes a provider.
func (e *Engine) ReleaseAudit() (ReleaseAudit, error) {
	s, err := e.Read()
	if err != nil {
		return ReleaseAudit{}, err
	}
	return e.releaseAudit(s)
}

func (e *Engine) releaseAudit(s *State) (ReleaseAudit, error) {
	report, err := e.releaseReport(s)
	if err != nil {
		return ReleaseAudit{}, err
	}
	// Count each resource once per generation and each document once per proof,
	// including those of machines that are still in use.
	ops, resources, documents := map[string]*Operation{}, map[string]int{}, map[string]int{}
	for _, m := range s.Machines {
		if cloud(m.Provider) && m.ExternalID != "" {
			resources[resourceRef(m.Provider, m.ExternalID)]++
		}
	}
	for _, o := range s.Operations {
		if o.Action != "destroy" {
			continue
		}
		ops[retirementRef(o)] = o
		if rec := o.Retirement; rec != nil {
			if o.Stage == "done" {
				resources[rec.ResourceRef]++
			}
			for _, proof := range []*EvidenceReview{rec.Bill, rec.Release} {
				if proof != nil {
					documents[proof.StatementSHA256]++
				}
			}
		}
	}

	audit := ReleaseAudit{Basis: "recorded_evidence", Simulated: s.Simulated, Reasons: []string{}, Cases: []AuditedRelease{}}
	now := e.now()
	type generation struct {
		name   string
		number int
	}
	listed := map[generation]bool{}
	settled := map[generation]int{}
	for _, done := range report.Settled {
		o := ops[done.RetirementRef]
		settled[generation{o.Name, o.Generation}]++
	}
	add := func(o *Operation, c AuditedRelease, reasons ...string) {
		key := generation{o.Name, o.Generation}
		listed[key] = true
		if settled[key] > 1 {
			reasons = append(reasons, "generation_ambiguous")
		}
		c.RetirementRef, c.Provider, c.Generation = retirementRef(o), o.Provider, o.Generation
		if m := s.Machines[o.Name]; m != nil && m.Generation == o.Generation && idRE.MatchString(m.ExternalID) {
			c.JournalRef, c.ResourceRef = releaseJournalRef(m, o), resourceRef(m.Provider, m.ExternalID)
		}
		if rec := o.Retirement; rec != nil {
			c.JournalRef, c.ResourceRef = rec.JournalRef, rec.ResourceRef
			if bill := rec.Bill; bill != nil {
				c.BillingRef, c.Billed, c.Currency, c.BillRecordedAt = bill.Confirmation, bill.Billed, bill.Currency, bill.RecordedAt
			}
			for _, proof := range []*EvidenceReview{rec.Bill, rec.Release} {
				if proof != nil && documents[proof.StatementSHA256] > 1 {
					reasons = append(reasons, "document_repeated")
				}
			}
		}
		if c.ResourceRef == "" {
			reasons = append(reasons, "binding_missing")
		} else if resources[c.ResourceRef] > 1 {
			reasons = append(reasons, "identity_ambiguous")
		}
		if c.Billed == nil {
			reasons = append(reasons, "billing_missing")
		}
		for _, at := range []*time.Time{c.BillRecordedAt, c.ReleaseRecordedAt, c.ReleasedAt} {
			if at != nil && (at.Before(o.Created) || at.After(now)) {
				reasons = append(reasons, "record_time_invalid")
			}
		}
		if s.Simulated {
			reasons = append(reasons, "simulation")
		}
		slices.Sort(reasons)
		c.Reasons = append([]string{}, slices.Compact(reasons)...)
		c.Complete = len(c.Reasons) == 0
		if !c.Complete {
			audit.Unresolved++
		}
		audit.Reasons = append(audit.Reasons, c.Reasons...)
		audit.Cases = append(audit.Cases, c)
	}

	for _, pending := range report.Cases {
		reasons := []string{"release_pending"}
		if pending.Blocker == "identity_incomplete" {
			reasons = append(reasons, pending.Blocker)
		}
		add(ops[pending.RetirementRef], AuditedRelease{State: pending.State, ReleaseOrigin: "pending"}, reasons...)
	}
	for _, done := range report.Settled {
		c := AuditedRelease{State: "settled", ReleaseOrigin: "provider_receipt", ReleaseRecordedAt: &done.RecordedAt,
			ReleaseEvidenceRef: done.ReleaseEvidenceRef, ReleasedAt: done.ReleasedAt}
		var reasons []string
		if done.Reason == "operator_confirmed_release" {
			c.ReleaseOrigin = "operator_document"
			if c.ReleaseEvidenceRef == "" {
				c.ReleaseOrigin = "operator_statement"
				reasons = append(reasons, "release_undocumented")
			}
		}
		add(ops[done.RetirementRef], c, reasons...)
	}
	// The report lists archives and confirmed releases only. A retirement that
	// is under way, or that ended without either, is not a release.
	var unlisted []*Operation
	for _, o := range ops {
		if cloud(o.Provider) && o.Status != "cancelled" && !listed[generation{o.Name, o.Generation}] {
			unlisted = append(unlisted, o)
		}
	}
	for _, o := range unlisted {
		reason := "retirement_unfinished"
		if o.Status == "completed" {
			reason = "release_unrecorded"
		}
		add(o, AuditedRelease{State: "unconfirmed", ReleaseOrigin: "pending"}, reason)
	}

	if len(audit.Cases) == 0 {
		audit.Reasons = append(audit.Reasons, "no_cases") // nothing was confirmed
	}
	if s.Simulated {
		audit.Reasons = append(audit.Reasons, "simulation")
	}
	if s.Mirror != nil && s.Mirror.Site == "reserve" && !s.Mirror.Promoted {
		audit.Reasons = append(audit.Reasons, "replica_copy") // may be behind its source
	}
	slices.Sort(audit.Reasons)
	audit.Reasons = slices.Compact(audit.Reasons)
	audit.Complete = len(audit.Reasons) == 0
	slices.SortFunc(audit.Cases, func(a, b AuditedRelease) int { return strings.Compare(a.RetirementRef, b.RetirementRef) })
	return audit, nil
}

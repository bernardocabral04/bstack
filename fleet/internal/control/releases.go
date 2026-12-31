package control

import (
	"context"
	"encoding/hex"
	"errors"
	"slices"
	"strings"
	"time"
)

// ReleaseCase deliberately omits machine names, operation IDs and provider
// locators. A reference identifies a review, never proof of release or cost.
type ReleaseCase struct {
	State          string    `json:"state"`
	Generation     int       `json:"generation"`
	Currency       string    `json:"currency,omitempty"`
	BillingRef     string    `json:"billingRef,omitempty"`
	Ref            string    `json:"ref"`
	JournalRef     string    `json:"journalRef"`
	RetirementRef  string    `json:"retirementRef"`
	RequestRef     string    `json:"requestRef,omitempty"`
	Provider       string    `json:"provider"`
	Archived       bool      `json:"archived"`
	HasEnvironment bool      `json:"hasEnvironment"`
	HasBoot        bool      `json:"hasBoot"`
	Declared       int       `json:"declaredCents"`
	Billed         *int      `json:"billedCents"`
	Released       bool      `json:"released"`
	Blocker        string    `json:"blocker,omitempty"`
	NextCheck      time.Time `json:"nextCheckAt"`
}

type ReleaseReport struct {
	ArchivedUnverified int           `json:"archivedUnverified"`
	CleanupActive      int           `json:"cleanupActive"`
	Pending            int           `json:"cleanupPending"`
	Cases              []ReleaseCase `json:"cases"`
	Settled            []Settlement  `json:"settled"`
}

// Settlement identifies the event that removed a reservation. The event time
// is local to the manager, not the time the provider stopped its VM.
type Settlement struct {
	Generation         int        `json:"generation"`
	JournalRef         string     `json:"journalRef,omitempty"`
	Currency           string     `json:"currency,omitempty"`
	BillingRef         string     `json:"billingRef,omitempty"`
	ReleaseEvidenceRef string     `json:"releaseEvidenceRef,omitempty"`
	ReleasedAt         *time.Time `json:"releasedAt,omitempty"`
	RetirementRef      string     `json:"retirementRef"`
	Provider           string     `json:"provider"`
	Reason             string     `json:"reason"`
	RecordedAt         time.Time  `json:"recordedAt"`
	Billed             *int       `json:"billedCents"`
}

// Only the operation survives removal, policy rotation and reuse of the name.
// This correlation key must never be accepted as a reconciliation selector.
func retirementRef(o *Operation) string {
	return hash([]any{"retirement-v1", o.Provider, o.Name, o.Generation, o.ID, o.Fingerprint})
}

func releaseRef(m *Machine, o *Operation, d Driver) string {
	return hash([]any{"release-review-v1", m.Endpoint, m.Target, m.BootID, o.ID, o.Fingerprint, d.Path, d.SHA})
}

// releaseJournalRef lets a private journal reader match an archive without
// knowing the current adapter or exposing the provider locator. It must remain
// distinct from the policy-dependent selector accepted by ReconcileRelease.
func releaseJournalRef(m *Machine, o *Operation) string {
	return hash([]any{"release-journal-v1", m.Provider, m.Name, m.Generation, m.Target,
		m.ExternalID, m.EnvironmentID, m.Port, m.BootID, o.ID})
}

// requestRef names the adapter's private record of the creation that produced
// m. Terminal operations are not listed anywhere, so a reader cannot derive it
// and would have to search by the resource ID that it wants to verify. Like
// the other references it selects nothing. Two candidates give no reference.
func requestRef(s *State, m *Machine) string {
	ref := ""
	for _, o := range s.Operations {
		if o.Action != "create" || o.Provider != m.Provider || o.Name != m.Name || o.Generation != m.Generation ||
			o.Index < 0 || o.Index > len(o.Steps) || !slices.Contains(o.Steps[:o.Index], "create") {
			continue
		}
		if ref != "" {
			return ""
		}
		ref = stepID(o, "create")
	}
	return ref
}

// An ambiguous retirement must not depend on map traversal order.
func retirement(s *State, m *Machine) *Operation {
	var result *Operation
	for _, o := range s.Operations {
		if o.Name != m.Name || o.Generation != m.Generation || o.Action != "destroy" || terminal(o) {
			continue
		}
		if result != nil || o.Stage != "cleanup_pending" || o.Status != "blocked" || o.Pending != nil ||
			o.Provider != m.Provider || o.Target != m.Target || len(o.Events) == 0 ||
			(o.Reason != "archived" && o.Reason != "archive_manual") {
			return nil
		}
		result = o
	}
	return result
}

func (e *Engine) releaseCase(s *State, m *Machine, o *Operation) ReleaseCase {
	d := e.Policy.Providers[m.Provider]
	c := ReleaseCase{Provider: m.Provider, Generation: m.Generation, Archived: o.Reason == "archived",
		JournalRef: releaseJournalRef(m, o), RetirementRef: retirementRef(o),
		RequestRef: requestRef(s, m), Ref: releaseRef(m, o, d), HasEnvironment: m.EnvironmentID != "", HasBoot: m.BootID != "",
		Declared: m.Cost, NextCheck: warmCheckDue(o)}
	if o.Retirement != nil && o.Retirement.Bill != nil {
		bill := o.Retirement.Bill
		c.Billed, c.Currency, c.BillingRef = bill.Billed, bill.Currency, bill.Confirmation
	}
	switch {
	case !m.Managed || !idRE.MatchString(m.ExternalID) || !idRE.MatchString(m.EnvironmentID):
		c.Blocker = "identity_incomplete"
	case duplicateResource(s, m):
		c.Blocker = "identity_ambiguous"
	case s.busy(m.Name):
		c.Blocker = "machine_busy"
	case hasRelatedLink(s, m.Name):
		c.Blocker = "links_pending"
	case !slices.Contains(d.Supports, releaseProof):
		c.Blocker = "release_proof_missing"
	case !e.Simulated && !pinned(d):
		c.Blocker = "adapter_not_approved"
	case e.Policy.Manager != nil && e.leader == nil:
		c.Blocker = "scheduler_required"
	case e.now().Before(c.NextCheck):
		c.Blocker = "check_not_due"
	}
	// Keep the original blocker and reservation. Incomplete identity is checked
	// first above, so it can also mask work, a live link or a duplicate resource.
	c.State = "cleanup_pending"
	if c.Archived && m.Managed && m.Reason == "archived" &&
		(c.Blocker == "release_proof_missing" || c.Blocker == "identity_incomplete" &&
			!s.busy(m.Name) && !hasRelatedLink(s, m.Name) && !duplicateResource(s, m)) {
		c.State = "archived_unverified"
	}
	return c
}

// MachineView adds release information to read responses only. Machine and
// Operation keep their original phases for accounting, replay and reconciliation.
type MachineView struct {
	*Machine
	ReleaseState   string `json:"releaseState,omitempty"`
	ReleaseBlocker string `json:"releaseBlocker,omitempty"`
}

func (e *Engine) MachineView(s *State, m *Machine) MachineView {
	view := MachineView{Machine: m}
	if m.Phase == "cleanup_pending" && (m.Provider == "anthropic" || m.Provider == "openai") {
		if o := retirement(s, m); o != nil {
			c := e.releaseCase(s, m, o)
			view.ReleaseState, view.ReleaseBlocker = c.State, c.Blocker
		}
	}
	return view
}

func (e *Engine) MachineViews(s *State) map[string]MachineView {
	views := make(map[string]MachineView, len(s.Machines))
	for name, m := range s.Machines {
		views[name] = e.MachineView(s, m)
	}
	return views
}

func duplicateResource(s *State, m *Machine) bool {
	for _, other := range s.Machines {
		if other != m && other.Provider == m.Provider && other.ExternalID == m.ExternalID {
			return true
		}
	}
	// A settled generation no longer appears in Machines. Its immutable
	// resource binding still prevents accepting the same release twice.
	ref := resourceRef(m.Provider, m.ExternalID)
	for _, o := range s.Operations {
		if o.Retirement != nil && o.Stage == "done" && o.Retirement.ResourceRef == ref {
			return true
		}
	}
	return false
}

func hasRelatedLink(s *State, name string) bool {
	for _, l := range s.Links {
		if related(l, name) {
			return true
		}
	}
	return false
}

// Releases reads one manager snapshot. It never invokes a provider.
func (e *Engine) Releases() (ReleaseReport, error) {
	s, err := e.Read()
	if err != nil {
		return ReleaseReport{}, err
	}
	return e.releaseReport(s)
}

func (e *Engine) releaseReport(s *State) (ReleaseReport, error) {
	r := ReleaseReport{Cases: []ReleaseCase{}, Settled: []Settlement{}}
	for _, o := range s.Operations {
		if o.Action != "destroy" || o.Status != "completed" || o.Stage != "done" ||
			(o.Provider != "anthropic" && o.Provider != "openai") ||
			(o.Reason != "operator_confirmed_release" && o.Reason != "provider_confirmed_release") {
			continue
		}
		if len(o.Events) == 0 || o.Pending != nil {
			return ReleaseReport{}, ErrState
		}
		last := o.Events[len(o.Events)-1]
		if last.At.IsZero() || last.Reason != o.Reason || last.Stage != o.Stage || last.Status != o.Status {
			return ReleaseReport{}, ErrState
		}
		if m := s.Machines[o.Name]; m != nil && m.Generation == o.Generation {
			return ReleaseReport{}, ErrState
		}
		entry := Settlement{RetirementRef: retirementRef(o), Provider: o.Provider, Generation: o.Generation, Reason: o.Reason, RecordedAt: last.At}
		if rec := o.Retirement; rec != nil {
			entry.JournalRef = rec.JournalRef
			if bill := rec.Bill; bill != nil {
				entry.Billed, entry.Currency, entry.BillingRef = bill.Billed, bill.Currency, bill.Confirmation
			}
			if release := rec.Release; release != nil {
				entry.ReleasedAt, entry.ReleaseEvidenceRef = release.ReleasedAt, release.Confirmation
			}
		}
		r.Settled = append(r.Settled, entry)
	}
	slices.SortFunc(r.Settled, func(a, b Settlement) int {
		if cmp := b.RecordedAt.Compare(a.RecordedAt); cmp != 0 {
			return cmp
		}
		return strings.Compare(a.RetirementRef, b.RetirementRef)
	})
	for _, m := range s.Machines {
		if m.Phase != "cleanup_pending" {
			continue
		}
		o := retirement(s, m)
		if o == nil || m.Provider != "anthropic" && m.Provider != "openai" {
			return ReleaseReport{}, ErrState
		}
		c := e.releaseCase(s, m, o)
		if c.State == "archived_unverified" {
			r.ArchivedUnverified++
		}
		r.Cases = append(r.Cases, c)
	}
	slices.SortFunc(r.Cases, func(a, b ReleaseCase) int {
		if cmp := a.NextCheck.Compare(b.NextCheck); cmp != 0 {
			return cmp
		}
		return strings.Compare(a.Ref, b.Ref)
	})
	r.Pending = len(r.Cases)
	r.CleanupActive = r.Pending - r.ArchivedUnverified
	return r, nil
}

// ReconcileRelease asks for one provider receipt. An operator cannot supply a
// fabricated answer here. Confirmation only selects the exact reviewed case.
func (e *Engine) ReconcileRelease(ctx context.Context, ref string) (ReleaseCase, error) {
	if len(ref) != 64 {
		return ReleaseCase{}, ErrInput
	}
	if _, err := hex.DecodeString(ref); err != nil {
		return ReleaseCase{}, ErrInput
	}
	s, err := e.Read()
	if err != nil {
		return ReleaseCase{}, err
	}
	if e.leader != nil && !e.leader.matches(s) {
		return ReleaseCase{}, ErrConflict
	}
	for _, m := range s.Machines {
		if m.Phase != "cleanup_pending" || m.Provider != "anthropic" && m.Provider != "openai" {
			continue
		}
		o := retirement(s, m)
		if o == nil || releaseRef(m, o, e.Policy.Providers[m.Provider]) != ref {
			continue
		}
		c := e.releaseCase(s, m, o)
		if c.Blocker != "" {
			return c, nil
		}
		done, err := e.checkRelease(ctx, o.ID, ref)
		if err != nil {
			return ReleaseCase{}, err
		}
		c.Released = done.Status == "completed" && done.Reason == "provider_confirmed_release"
		if c.Released {
			c.State = "released"
		} else {
			c.Blocker = "release_unconfirmed"
			c.NextCheck = warmCheckDue(done)
		}
		return c, nil
	}
	return ReleaseCase{}, ErrConflict
}

// Explicit opt-in for on-demand machines. The warm scheduler continues to own
// its own retirements. One due case per tick bounds provider reads and latency.
func (e *Engine) releasePass(ctx context.Context) error {
	if !e.Policy.ReconcileReleases || ctx.Err() != nil {
		return nil
	}
	if e.livePolicy {
		current, err := Home(false)
		if err != nil || current.Path != e.Path || current.remoteManager() || !sameReplicaConfig(e, current) {
			return ErrPolicy
		}
		if !current.Policy.ReconcileReleases {
			return nil
		}
		fresh := *e
		fresh.Policy = current.Policy
		e = &fresh
	}
	s, err := e.Read()
	if err != nil {
		return err
	}
	var next *ReleaseCase
	warm := map[string]bool{}
	if e.Policy.Warm != nil {
		for _, o := range s.Operations {
			if isWarmCreation(o) && warmOwned(s, o) != nil {
				warm[o.Name] = true
			}
		}
	}
	for _, m := range s.Machines {
		if m.Phase != "cleanup_pending" || warm[m.Name] || m.Provider != "anthropic" && m.Provider != "openai" {
			continue
		}
		o := retirement(s, m)
		if o == nil {
			continue
		}
		c := e.releaseCase(s, m, o)
		if c.Blocker == "" && (next == nil || c.NextCheck.Before(next.NextCheck) ||
			c.NextCheck.Equal(next.NextCheck) && c.Ref < next.Ref) {
			next = &c
		}
	}
	if next == nil {
		return nil
	}
	_, err = e.ReconcileRelease(ctx, next.Ref)
	if errors.Is(err, ErrBusy) || errors.Is(err, ErrConflict) && e.leader == nil {
		return nil // A competing settlement won. Re-read on the next tick.
	}
	return err
}

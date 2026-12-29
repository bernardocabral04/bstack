package transport

import (
	"encoding/json"
	"errors"
	"path/filepath"
	"time"
)

// MaxRecoveryRequests bounds recovery.json so one pass stays short.
const MaxRecoveryRequests = 256

type recoveryFile struct {
	Version  int      `json:"version"`
	Requests []string `json:"requests"`
}

// RecoveryItem summarises one listed request after a pass.
type RecoveryItem struct {
	RequestID string `json:"requestId"`
	Status    string `json:"status"`
	Reason    string `json:"reason"`
	Authority string `json:"authority,omitempty"`
	State     string `json:"state,omitempty"`
	Remote    string `json:"remote,omitempty"`
	Cancel    string `json:"cancel,omitempty"`
}

// RecoveryReport is the outcome of one pass. Status is ok only when every
// listed request is accounted for without ambiguity.
type RecoveryReport struct {
	Version  int            `json:"version"`
	At       time.Time      `json:"at"`
	Status   string         `json:"status"`
	Reason   string         `json:"reason,omitempty"`
	Requests []RecoveryItem `json:"requests"`
}

// Check validates the home folder without taking the writer lock.
func (h Home) Check() error { return h.check() }

// RecoveryRequests reads the operator's private recovery.json. The list is
// independent of policy.json: a grant there never implies a send.
func (h Home) RecoveryRequests() ([]string, string) {
	if err := h.check(); err != nil {
		return nil, reasonFor(err, "home")
	}
	raw, err := readPrivate(filepath.Join(h.Dir, "recovery.json"))
	if err != nil {
		return nil, reasonFor(err, "recovery")
	}
	var f recoveryFile
	if strict(raw, &f) != nil || f.Version != 1 || f.Requests == nil || len(f.Requests) > MaxRecoveryRequests {
		return nil, "recovery_invalid"
	}
	seen := map[string]bool{}
	for _, id := range f.Requests {
		if !ValidID(id) || seen[id] {
			return nil, "recovery_invalid"
		}
		seen[id] = true
	}
	return f.Requests, ""
}

// Preflight checks the list, the policy and the endpoints. It never calls a
// queue, so a daemon can refuse a bad configuration before any election.
func (h Home) Preflight() ([]string, []Grant, string) {
	ids, why := h.RecoveryRequests()
	if why != "" {
		return nil, nil, why
	}
	grants, err := h.loadPolicy()
	if err != nil {
		return nil, nil, reasonFor(err, "policy")
	}
	if _, err := h.loadEndpoints(); err != nil {
		return nil, nil, reasonFor(err, "endpoints")
	}
	if _, err := h.loadSpares(); err != nil && !errors.Is(err, ErrMissing) {
		return nil, nil, reasonFor(err, "replenish")
	}
	if why := h.checkSuccessions(); why != "" {
		return nil, nil, why
	}
	return ids, grants, ""
}

func item(id string, r Result) RecoveryItem {
	it := RecoveryItem{RequestID: id, Status: r.Status, Reason: r.Reason}
	if r.Record != nil {
		it.Authority, it.State, it.Remote, it.Cancel = r.Record.Authority, r.Record.State, r.Record.Remote, r.Record.Cancel
	}
	return it
}

// divergent reports a grant for this request that names another grant,
// destination or body than the surviving journal.
func divergent(grants []Grant, r *Record) bool {
	for _, g := range grants {
		if g.RequestID == r.RequestID {
			return g.ID != r.Grant || g.Destination != r.Destination || (g.PayloadSHA256 != "" && g.PayloadSHA256 != r.Digest)
		}
	}
	return false
}

// RecoverListed reconciles exactly the requests named in recovery.json.
// A missing journal goes through Restore, a lookup on the reserve. An
// existing journal is only read, or settled by Recover when it is ambiguous,
// still bound to the primary or holds a revocation the queue never confirmed.
// It never sends, takes or creates a grant. proceed is checked before each
// request; an error stops the pass so a lost coordinator does no more work.
func (h Home) RecoverListed(proceed func() error) (RecoveryReport, error) {
	rep := RecoveryReport{Version: 1, At: h.now(), Status: "ok", Requests: []RecoveryItem{}}
	ids, grants, why := h.Preflight()
	if why != "" {
		rep.Status, rep.Reason = "blocked", why
		return rep, nil
	}
	spares, err := h.loadSpares()
	if err != nil && !errors.Is(err, ErrMissing) {
		rep.Status, rep.Reason = "blocked", reasonFor(err, "replenish")
		return rep, nil
	}
	worst := map[string]int{"ok": 0, "uncertain": 1, "failed": 2, "blocked": 3}
	// An authorised succession is fenced once per pass, before any request.
	if err := proceed(); err != nil {
		return rep, err
	}
	plans, waits := h.successionPlans()
	for _, id := range ids {
		if err := proceed(); err != nil {
			return rep, err
		}
		res := h.recoverOne(id, grants, spares, plans, waits)
		rep.Requests = append(rep.Requests, item(id, res))
		st := res.Status
		if _, known := worst[st]; !known {
			st = "failed"
		}
		if worst[st] > worst[rep.Status] {
			rep.Status = st
		}
	}
	if rep.Status != "ok" {
		rep.Reason = "recovery_incomplete"
	}
	return rep, nil
}

// recoverOne settles one request, then keeps a second copy of it on the
// destination's spare once the reserve is its authority. With a spare, the
// reserve is read by Replenish only, so each pass reads it once.
func (h Home) recoverOne(id string, grants []Grant, spares map[string]spareEntry, plans map[Identity]plan, waits map[Identity]Result) Result {
	res := h.settleOne(id, grants, spares)
	r := res.Record
	if r == nil || res.Status == "blocked" {
		return res
	}
	if res = h.succeedOne(res, plans, waits); res.Status != "ok" || res.Record == nil {
		return res
	}
	r = res.Record
	if (r.Authority != "reserve" && r.Authority != "successor") || r.State != StateSent || frozen(r) {
		return res
	}
	if e, ok := spares[r.Destination.Name]; !ok || e.Identity != r.Destination {
		return res
	}
	if terminal(r.Remote) && r.Replica != nil && r.Replica.Phase == r.Remote && r.Cancel != CancelPending {
		return res // both copies hold the end: the journal is enough
	}
	out, err := h.Replenish(id)
	if err != nil {
		return fail("failed", "invalid_request")
	}
	return out
}

// succeedOne hands a request of a fenced executor to its successor. A record
// left on a fenced executor without a usable plan is never reported ok.
func (h Home) succeedOne(res Result, plans map[Identity]plan, waits map[Identity]Result) Result {
	r := res.Record
	if quarantined(r.State) || frozen(r) || (terminal(r.Remote) && !ambiguous(r.State) && r.Cancel != CancelPending) {
		return res
	}
	at := r.executing()
	if p, ok := plans[at]; ok {
		return h.HandOver(r.RequestID, p)
	}
	if w, ok := waits[at]; ok {
		out := describe(r)
		out.Status, out.Reason, out.Next = w.Status, w.Reason, w.Next
		if out.Status == "ok" {
			out.Status = "uncertain"
		}
		return out
	}
	if fenced, err := h.fencedFor(at); err != nil || fenced {
		out := describe(r)
		out.Status, out.Reason, out.Next = "uncertain", "succession_unauthorised", "authorise the succession in policy.json"
		return out
	}
	return res
}

func (h Home) settleOne(id string, grants []Grant, spares map[string]spareEntry) Result {
	res, err := h.Status(id, false)
	if err != nil {
		return fail("failed", "invalid_request")
	}
	if res.Reason == "not_found" && res.Record == nil {
		res, err = h.Restore(id)
		if err != nil {
			return fail("failed", "invalid_request")
		}
		if res.Reason != "already_claimed" {
			return res
		}
	}
	r := res.Record
	if r == nil {
		return res
	}
	switch {
	case divergent(grants, r):
		return Result{Status: "blocked", Reason: "policy_divergent", Record: r}
	case quarantined(r.State):
		return describe(r)
	case terminal(r.Remote) && !ambiguous(r.State) && r.Cancel != CancelPending:
		return describe(r)
	case (r.Authority == "reserve" || r.Authority == "successor") && r.State == StateSent && r.Cancel != CancelPending:
		if e, ok := spares[r.Destination.Name]; ok && e.Identity == r.Destination {
			return describe(r) // Replenish reads the reserve next
		}
		res, err = h.Status(id, true)
	default:
		res, err = h.Recover(id)
	}
	if err != nil {
		return fail("failed", "invalid_request")
	}
	return res
}

// SaveRecoveryReport writes recovery-status.json privately and atomically.
func (h Home) SaveRecoveryReport(rep RecoveryReport) error {
	if err := h.check(); err != nil {
		return err
	}
	b, err := json.MarshalIndent(rep, "", "  ")
	if err != nil {
		return err
	}
	if err := writeAtomic(filepath.Join(h.Dir, "recovery-status.json"), append(b, '\n'), false); err != nil {
		return errors.Join(ErrUnsafe, err)
	}
	return nil
}

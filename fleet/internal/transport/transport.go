package transport

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// Local states of a request. Only "claimed" precedes the single submit call.
const (
	StateClaimed   = "claimed"   // claim durable, submit reply not yet recorded
	StateSent      = "sent"      // a queue confirmed the exact operation
	StateUncertain = "uncertain" // submit reply lost or ambiguous
	StateRejected  = "rejected"  // the primary explicitly refused it
	StateLost      = "lost"      // reserve proves absence after ambiguity: quarantine, never resend
	StateConflict  = "conflict"  // contradictory evidence: quarantine
)

// Cancellation progress after a revocation.
const (
	CancelPending   = "pending"   // tombstone written, no queue confirmation yet
	CancelRequested = "requested" // queue accepted, destination has not acknowledged
	CancelConfirmed = "confirmed" // queue reports cancelled
	CancelFinished  = "finished"  // work ended before the cancellation took effect
	CancelNotNeeded = "not_needed"
)

// Receipt is an append-only line of evidence in the record.
type Receipt struct {
	At     time.Time `json:"at"`
	Role   string    `json:"role"`
	Action string    `json:"action"`
	Result string    `json:"result"`
}

// Record is the persistent journal of one request.
type Record struct {
	Version     int        `json:"version"`
	RequestID   string     `json:"requestId"`
	Operation   string     `json:"operation"`
	Grant       string     `json:"grant"`
	Destination Identity   `json:"destination"`
	Digest      string     `json:"digest"`
	ClaimedAt   time.Time  `json:"claimedAt"`
	Authority   string     `json:"authority"`
	State       string     `json:"state"`
	Remote      string     `json:"remote,omitempty"`
	RevokedAt   *time.Time `json:"revokedAt,omitempty"`
	Cancel      string     `json:"cancel,omitempty"`
	Replica     *Replica   `json:"replica,omitempty"`
	Executor    *Handover  `json:"executor,omitempty"`
	Receipts    []Receipt  `json:"receipts"`
}

// Replica is the last phase a passive spare confirmed by read for this
// record, after the reserve became its authority.
type Replica struct {
	Phase string    `json:"phase"`
	At    time.Time `json:"at"`
}

// Result is what a command reports. Status is ok, blocked, uncertain or failed.
type Result struct {
	Status string  `json:"status"`
	Reason string  `json:"reason"`
	Record *Record `json:"record,omitempty"`
	Next   string  `json:"nextAction,omitempty"`
}

func fail(status, reason string) Result { return Result{Status: status, Reason: reason} }

func (h Home) recordPath(id string) string { return filepath.Join(h.Dir, "ops", id+".json") }

func (h Home) load(id string) (*Record, error) {
	raw, err := readPrivate(h.recordPath(id))
	if err != nil {
		if errors.Is(err, ErrMissing) {
			return nil, ErrNotFound
		}
		return nil, err
	}
	var r Record
	if strict(raw, &r) != nil || r.Version != 1 || r.RequestID != id || !opRe.MatchString(r.Operation) {
		return nil, ErrUnsafe
	}
	return &r, nil
}

func (h Home) save(r *Record, exclusive bool) error {
	b, err := json.MarshalIndent(r, "", "  ")
	if err != nil {
		return err
	}
	return writeAtomic(h.recordPath(r.RequestID), append(b, '\n'), exclusive)
}

func (h Home) note(r *Record, role, action, result string) {
	// A watcher can observe the same pending state for hours.
	if n := len(r.Receipts); n > 0 && action == "status" {
		last := r.Receipts[n-1]
		if last.Action == action && last.Role == role && last.Result == result {
			return
		}
	}
	r.Receipts = append(r.Receipts, Receipt{At: h.now(), Role: role, Action: action, Result: result})
}

// open validates the home and takes the single writer lock.
func (h Home) open() (func(), Result, bool) {
	if err := h.check(); err != nil {
		return nil, fail("blocked", reasonFor(err, "home")), false
	}
	unlock, err := lock(filepath.Join(h.Dir, "transport.lock"), 30*time.Second)
	if err != nil {
		if errors.Is(err, ErrBusy) {
			return nil, fail("failed", "busy"), false
		}
		return nil, fail("blocked", "home_insecure"), false
	}
	if _, err := h.ops(); err != nil {
		unlock()
		return nil, fail("blocked", "home_insecure"), false
	}
	return unlock, Result{}, true
}

func ambiguous(s string) bool { return s == StateClaimed || s == StateUncertain }

func quarantined(s string) bool { return s == StateLost || s == StateConflict || s == StateRejected }

// describe derives the reported status from the record alone.
func describe(r *Record) Result {
	res := Result{Status: "ok", Record: r}
	recover := "fleet transport recover --request-id " + r.RequestID
	switch {
	case r.State == StateRejected:
		res.Status, res.Reason = "failed", "rejected"
	case r.Executor != nil && r.Executor.State == HandoverQuarantined:
		// The previous executor may have run it before the fence: never repeat.
		res.Status, res.Reason, res.Next = "blocked", "effect_uncertain", "operator reconciliation; new grant and new request ID"
	case r.Executor != nil && r.Executor.State == HandoverWithheld:
		res.Reason = "withheld_revoked"
	case r.State == StateLost:
		res.Status, res.Reason, res.Next = "blocked", "lost_no_resend", "new grant and new request ID"
	case r.State == StateConflict:
		res.Status, res.Reason, res.Next = "blocked", "conflict_quarantined", "operator reconciliation"
	case ambiguous(r.State):
		res.Status, res.Reason, res.Next = "uncertain", "submit_unconfirmed", recover
	case r.Authority == "spare" && !terminal(r.Remote):
		// The executor and its queue are gone; the spare only keeps receipts.
		res.Status, res.Reason, res.Next = "blocked", "executor_lost", "operator reconciliation; new grant and new request ID"
	case r.RevokedAt != nil && r.Cancel == CancelPending:
		res.Status, res.Reason, res.Next = "uncertain", "cancel_pending", recover
	case r.RevokedAt != nil && r.Cancel == CancelRequested:
		res.Reason, res.Next = "cancel_requested", "fleet transport status --refresh --request-id "+r.RequestID
	case r.RevokedAt != nil && r.Cancel == CancelConfirmed:
		res.Reason = "cancelled"
	case r.RevokedAt != nil && r.Cancel == CancelFinished:
		res.Reason = "finished_before_revoke"
	default:
		res.Reason = r.Remote
	}
	return res
}

func because(r *Record, reason string) Result {
	res := describe(r)
	if reason != "" {
		res.Reason = reason
	}
	return res
}

// progress orders remote phases. Every terminal phase is final.
func progress(p string) int {
	switch {
	case p == PhaseSubmitted:
		return 1
	case p == PhaseActive:
		return 2
	case p == PhaseCancelling:
		return 3
	case terminal(p):
		return 4
	}
	return 0
}

// regresses reports whether phase contradicts what the record already holds:
// an earlier phase, or a different end once the request has ended.
func regresses(r *Record, phase string) bool {
	if r.Remote == "" || phase == PhaseAbsent {
		return false
	}
	return progress(phase) < progress(r.Remote) || (terminal(r.Remote) && phase != r.Remote)
}

// apply merges a confirmed queue reply into the record. A reply that would
// move the record backwards changes nothing and returns false.
func apply(r *Record, phase string) bool {
	if phase == PhaseAbsent {
		return true
	}
	if regresses(r, phase) {
		return false
	}
	r.Remote = phase
	if r.RevokedAt == nil {
		return true
	}
	switch phase {
	case PhaseCancelled:
		r.Cancel = CancelConfirmed
	case PhaseDone, PhaseFailed:
		r.Cancel = CancelFinished
	case PhaseCancelling:
		if r.Cancel == CancelPending {
			r.Cancel = CancelRequested
		}
	}
	return true
}

// diverge quarantines a record whose authority reported an earlier phase. The
// remote phase already recorded is kept.
func (h Home) diverge(r *Record, role, action, phase string) {
	r.State = StateConflict
	h.note(r, role, action, "regressed_"+phase)
}

func (r *Record) adapter(ep Endpoint) Adapter {
	if r.Authority == "reserve" {
		return ep.Reserve
	}
	return ep.Primary
}

// matches checks a reply concerns this record exactly, including the body digest.
func (r *Record) matches(resp Response, role string) bool {
	if !bound(resp, role, r.Destination, r.Operation) {
		return false
	}
	return resp.Phase == PhaseAbsent || (resp.Digest == r.Digest && resp.RequestID == r.RequestID)
}

// Send claims the request durably and submits it to the primary exactly once.
func (h Home) Send(grant, request string, dst Identity, raw []byte) (Result, error) {
	if !ValidID(grant) || !ValidID(request) || !dst.valid() {
		return Result{}, ErrInput
	}
	payload, digest, err := Canonical(raw)
	if err != nil {
		return Result{}, ErrInput
	}
	unlock, res, ok := h.open()
	if !ok {
		return res, nil
	}
	defer unlock()
	if r, err := h.load(request); err == nil {
		// A claimed request is never submitted again, whatever its state. The
		// same ID with another grant, destination or body is a conflict.
		if r.Grant != grant || r.Destination != dst || r.Digest != digest {
			return Result{Status: "blocked", Reason: "request_conflict", Record: r, Next: "new grant and new request ID"}, nil
		}
		return because(r, "already_claimed"), nil
	} else if !errors.Is(err, ErrNotFound) {
		return fail("blocked", "record_insecure"), nil
	}
	if _, err := os.Lstat(h.restorePath(request)); !errors.Is(err, os.ErrNotExist) {
		return Result{Status: "blocked", Reason: "restore_pending", Next: "fleet transport restore --request-id " + request}, nil
	}
	grants, err := h.loadPolicy()
	if err != nil {
		return fail("blocked", reasonFor(err, "policy")), nil
	}
	now := h.now()
	if why := authorise(grants, grant, request, dst, digest, now); why != "" {
		return fail("blocked", why), nil
	}
	ep, why := h.endpoint(dst)
	if why != "" {
		return fail("blocked", why), nil
	}
	if fenced, err := h.fencedFor(dst); err != nil || fenced {
		// A succession owns this generation: new work needs the successor's.
		return fail("blocked", "destination_fenced"), nil
	}
	op, err := newOperation()
	if err != nil {
		return fail("failed", "entropy_unavailable"), nil
	}
	r := &Record{Version: 1, RequestID: request, Operation: op, Grant: grant, Destination: dst, Digest: digest,
		ClaimedAt: now, Authority: "primary", State: StateClaimed, Receipts: []Receipt{}}
	h.note(r, "local", "claim", "recorded")
	if h.save(r, true) != nil {
		return fail("failed", "claim_failed"), nil
	}
	resp, err := call(ep.Primary, Request{Action: "submit", Role: "primary", Destination: dst, Operation: op,
		RequestID: request, Digest: digest, Payload: payload})
	switch {
	case err == nil && resp.Status == "rejected" && resp.Role == "primary" && resp.Destination != nil &&
		*resp.Destination == dst && resp.Operation == op:
		r.State = StateRejected
		h.note(r, "primary", "submit", "rejected")
	case err == nil && r.matches(resp, "primary") && resp.Phase != PhaseAbsent:
		r.State = StateSent
		apply(r, resp.Phase)
		h.note(r, "primary", "submit", resp.Phase)
	default:
		r.State = StateUncertain
		h.note(r, "primary", "submit", "unconfirmed")
	}
	if h.save(r, false) != nil {
		// The claim on disk still blocks a resend and reads as ambiguous.
		return Result{Status: "uncertain", Reason: "journal_write_failed",
			Next: "fleet transport recover --request-id " + request}, nil
	}
	return describe(r), nil
}

// Status reports the record and, with refresh, reads the current authority.
func (h Home) Status(request string, refresh bool) (Result, error) {
	if !ValidID(request) {
		return Result{}, ErrInput
	}
	unlock, res, ok := h.open()
	if !ok {
		return res, nil
	}
	defer unlock()
	r, err := h.load(request)
	if err != nil {
		return h.loadFailure(err), nil
	}
	if !refresh || r.State != StateSent || frozen(r) {
		return describe(r), nil // a promoted spare or a withheld record never changes
	}
	reason, why := h.refresh(r)
	if why != "" {
		return Result{Status: "blocked", Reason: why, Record: r}, nil
	}
	if h.save(r, false) != nil {
		return fail("failed", "journal_write_failed"), nil
	}
	out := because(r, reason)
	if reason != "" {
		out.Status, out.Next = "uncertain", "fleet transport recover --request-id "+request
	}
	return out, nil
}

// refresh reads r's current authority once and merges the reply.
func (h Home) refresh(r *Record) (string, string) {
	a, role, id, why := h.authority(r)
	if why != "" {
		return "", why
	}
	resp, err := call(a, Request{Action: "status", Role: role, Destination: id, Operation: r.Operation})
	switch {
	case err != nil || !r.matchesAt(resp, role, id):
		h.note(r, r.Authority, "status", "unconfirmed")
		return "authority_unreachable", ""
	case resp.Phase == PhaseAbsent:
		h.note(r, r.Authority, "status", PhaseAbsent)
		return "authority_lost_record", ""
	case !apply(r, resp.Phase):
		h.diverge(r, r.Authority, "status", resp.Phase)
	default:
		h.note(r, r.Authority, "status", resp.Phase)
	}
	return "", ""
}

// Revoke writes the tombstone first, then asks the current authority to cancel.
func (h Home) Revoke(request string) (Result, error) {
	if !ValidID(request) {
		return Result{}, ErrInput
	}
	unlock, res, ok := h.open()
	if !ok {
		return res, nil
	}
	defer unlock()
	r, err := h.load(request)
	if err != nil {
		return h.loadFailure(err), nil
	}
	if r.RevokedAt == nil {
		now := h.now()
		r.RevokedAt, r.Cancel = &now, CancelPending
		h.note(r, "local", "revoke", "recorded")
		if h.save(r, false) != nil {
			return fail("failed", "journal_write_failed"), nil
		}
	}
	if r.Executor != nil && r.Executor.State == HandoverWithheld {
		// already settled: withheld records were revoked before the handover
	} else if quarantined(r.State) {
		r.Cancel = CancelNotNeeded
	} else if terminal(r.Remote) {
		apply(r, r.Remote)
	} else if r.Cancel == CancelPending || r.Cancel == CancelRequested {
		h.cancel(r)
	}
	if h.save(r, false) != nil {
		return fail("failed", "journal_write_failed"), nil
	}
	return describe(r), nil
}

// cancel sends one idempotent cancel to the current authority. A reply from
// the primary also settles a previously ambiguous submit.
func (h Home) cancel(r *Record) {
	if frozen(r) {
		h.note(r, "local", "cancel", "executor_lost") // a spare executes nothing
		return
	}
	a, role, id, why := h.authority(r)
	if why != "" {
		h.note(r, "local", "cancel", why)
		return
	}
	resp, err := call(a, Request{Action: "cancel", Role: role, Destination: id, Operation: r.Operation})
	if err != nil || !r.matchesAt(resp, role, id) {
		h.note(r, r.Authority, "cancel", "unconfirmed")
		return
	}
	if resp.Phase == PhaseAbsent {
		h.note(r, r.Authority, "cancel", resp.Phase)
		return // absence on one queue never proves the request was not delivered
	}
	if !apply(r, resp.Phase) {
		h.diverge(r, r.Authority, "cancel", resp.Phase)
		return
	}
	h.note(r, r.Authority, "cancel", resp.Phase)
	if ambiguous(r.State) {
		r.State = StateSent
	}
	if r.Cancel == CancelPending && !terminal(resp.Phase) {
		r.Cancel = CancelRequested
	}
}

// Recover resolves loss or ambiguity through the reserve, never by resending.
// It promotes the reserve for this record; later calls only go there.
func (h Home) Recover(request string) (Result, error) {
	if !ValidID(request) {
		return Result{}, ErrInput
	}
	unlock, res, ok := h.open()
	if !ok {
		return res, nil
	}
	defer unlock()
	r, err := h.load(request)
	if err != nil {
		return h.loadFailure(err), nil
	}
	if quarantined(r.State) || frozen(r) {
		return describe(r), nil
	}
	if r.Authority == "successor" {
		// The successor is the only queue for this record: read it, then
		// finish a pending cancellation there. Nothing goes back to the old one.
		reason, why := h.refresh(r)
		if why != "" {
			return Result{Status: "blocked", Reason: why, Record: r}, nil
		}
		if reason == "" && r.RevokedAt != nil && !terminal(r.Remote) && !quarantined(r.State) {
			h.cancel(r)
		}
		if h.save(r, false) != nil {
			return fail("failed", "journal_write_failed"), nil
		}
		out := because(r, reason)
		if reason != "" {
			out.Status, out.Next = "uncertain", "fleet transport recover --request-id "+request
		}
		return out, nil
	}
	ep, why := h.endpoint(r.Destination)
	if why != "" {
		return Result{Status: "blocked", Reason: why, Record: r}, nil
	}
	if r.Authority == "primary" && !ambiguous(r.State) && r.Cancel != CancelPending {
		resp, err := call(ep.Primary, Request{Action: "status", Role: "primary", Destination: r.Destination, Operation: r.Operation})
		if err == nil && r.matches(resp, "primary") && resp.Phase != PhaseAbsent {
			reason := "recovery_not_needed"
			if !apply(r, resp.Phase) {
				h.diverge(r, "primary", "status", resp.Phase)
				reason = ""
			} else {
				h.note(r, "primary", "status", resp.Phase)
			}
			if h.save(r, false) != nil {
				return fail("failed", "journal_write_failed"), nil
			}
			return because(r, reason), nil
		}
		h.note(r, "primary", "status", "unconfirmed")
	}
	reason := h.fromReserve(r, ep)
	if h.save(r, false) != nil {
		return fail("failed", "journal_write_failed"), nil
	}
	out := because(r, reason)
	if reason == "reserve_unreachable" || reason == "reserve_identity_mismatch" {
		out.Status, out.Next = "uncertain", "fleet transport recover --request-id "+request
		if reason == "reserve_identity_mismatch" {
			out.Status = "blocked"
		}
	}
	return out, nil
}

func (h Home) fromReserve(r *Record, ep Endpoint) string {
	if r.Authority != "reserve" {
		hello, err := call(ep.Reserve, Request{Action: "hello", Role: "reserve", Destination: r.Destination})
		if err != nil {
			h.note(r, "reserve", "hello", "unconfirmed")
			return "reserve_unreachable"
		}
		if !bound(hello, "reserve", r.Destination, "") {
			h.note(r, "reserve", "hello", "identity_mismatch")
			return "reserve_identity_mismatch"
		}
	}
	resp, err := call(ep.Reserve, Request{Action: "status", Role: "reserve", Destination: r.Destination, Operation: r.Operation})
	if err != nil || !bound(resp, "reserve", r.Destination, r.Operation) {
		h.note(r, "reserve", "status", "unconfirmed")
		return "reserve_unreachable"
	}
	switch {
	case resp.Phase != PhaseAbsent && regresses(r, resp.Phase):
		h.diverge(r, "reserve", "status", resp.Phase)
		return ""
	}
	h.note(r, "reserve", "status", resp.Phase)
	switch {
	case resp.Phase == PhaseAbsent && ambiguous(r.State):
		r.State = StateLost
		return "" // quarantine: the reserve mirrors every acknowledged submit
	case resp.Phase == PhaseAbsent || resp.Digest != r.Digest || resp.RequestID != r.RequestID:
		r.State = StateConflict
		return ""
	}
	if r.Authority != "reserve" {
		r.Authority = "reserve"
		h.note(r, "reserve", "promote", "authority")
	}
	r.State = StateSent
	apply(r, resp.Phase)
	if r.RevokedAt != nil && !terminal(r.Remote) {
		h.cancel(r)
	}
	return "recovered"
}

func (h Home) loadFailure(err error) Result {
	if errors.Is(err, ErrNotFound) {
		return fail("failed", "not_found")
	}
	return fail("blocked", "record_insecure")
}

// List returns every record, oldest first.
func (h Home) List() ([]Result, Result) {
	unlock, res, ok := h.open()
	if !ok {
		return nil, res
	}
	defer unlock()
	ents, err := os.ReadDir(filepath.Join(h.Dir, "ops"))
	if err != nil {
		return nil, fail("blocked", "home_insecure")
	}
	out := []Result{}
	for _, e := range ents {
		id, ok := strings.CutSuffix(e.Name(), ".json")
		if !ok || !ValidID(id) {
			continue
		}
		r, err := h.load(id)
		if err != nil {
			out = append(out, Result{Status: "blocked", Reason: "record_insecure", Record: &Record{RequestID: id}})
			continue
		}
		out = append(out, describe(r))
	}
	sort.SliceStable(out, func(i, j int) bool { return out[i].Record.ClaimedAt.Before(out[j].Record.ClaimedAt) })
	return out, Result{Status: "ok"}
}

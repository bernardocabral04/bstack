package transport

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
)

// A spare is a passive second copy of the receipts of requests whose reserve
// became their authority. It is opt-in through the operator's private
// replenish.json. Fleet copies into it only phases it has just read from the
// reserve, then reads the spare back. A spare never hands out work, never
// accepts a submit or a cancellation and is never fed by a destination, so
// it cannot become a second executor. When the reserve answers that it no
// longer holds an operation, the spare becomes the record's authority for
// receipts only; unfinished work is then reported as executor_lost.

// ErrReplenish marks an invalid replenish.json.
var ErrReplenish = errors.New("replenish invalid")

type spareEntry struct {
	Identity
	Spare Adapter `json:"spare"`
}

type replenishFile struct {
	Version      int          `json:"version"`
	Destinations []spareEntry `json:"destinations"`
}

// loadSpares reads replenish.json. ErrMissing means the feature is off. Each
// spare must name a configured destination exactly and differ from both of
// its queues.
func (h Home) loadSpares() (map[string]spareEntry, error) {
	raw, err := readPrivate(filepath.Join(h.Dir, "replenish.json"))
	if err != nil {
		return nil, err
	}
	var f replenishFile
	if strict(raw, &f) != nil || f.Version != 1 || f.Destinations == nil {
		return nil, ErrReplenish
	}
	eps, err := h.loadEndpoints()
	if err != nil {
		return nil, ErrReplenish
	}
	out := map[string]spareEntry{}
	for _, d := range f.Destinations {
		if _, dup := out[d.Name]; dup || !d.valid() || !d.Spare.valid() {
			return nil, ErrReplenish
		}
		i := slices.IndexFunc(eps, func(e Endpoint) bool { return e.Identity == d.Identity })
		if i < 0 || slices.Equal(eps[i].Primary.Argv, d.Spare.Argv) || slices.Equal(eps[i].Reserve.Argv, d.Spare.Argv) {
			return nil, ErrReplenish
		}
		out[d.Name] = d
	}
	return out, nil
}

// spare returns the spare for id. ok is false when none is configured.
func (h Home) spare(id Identity) (Adapter, bool, string) {
	spares, err := h.loadSpares()
	if errors.Is(err, ErrMissing) {
		return Adapter{}, false, ""
	}
	if err != nil {
		return Adapter{}, false, reasonFor(err, "replenish")
	}
	e, ok := spares[id.Name]
	if !ok || e.Identity != id {
		return Adapter{}, false, ""
	}
	return e.Spare, true, ""
}

// Replenish keeps the spare level with the reserve for one request. It reads
// the reserve, copies the phase it confirmed and reads the spare back. If the
// reserve has lost the operation it promotes the spare instead. It never
// submits, cancels or takes, and repeating it changes nothing once both
// copies agree.
func (h Home) Replenish(id string) (Result, error) {
	if !ValidID(id) {
		return Result{}, ErrInput
	}
	unlock, res, ok := h.open()
	if !ok {
		return res, nil
	}
	defer unlock()
	r, err := h.load(id)
	if err != nil {
		return h.loadFailure(err), nil
	}
	spare, ok, why := h.spare(r.Destination)
	if why != "" {
		return Result{Status: "blocked", Reason: why, Record: r}, nil
	}
	if !ok {
		return Result{Status: "blocked", Reason: "replenish_not_configured", Record: r}, nil
	}
	if quarantined(r.State) || frozen(r) {
		return describe(r), nil
	}
	if (r.Authority != "reserve" && r.Authority != "successor") || r.State != StateSent {
		return Result{Status: "uncertain", Reason: "replenish_requires_reserve", Record: r,
			Next: "fleet transport recover --request-id " + id}, nil
	}
	// After a succession the successor is the executing reserve; the spare
	// keeps the record's original identity.
	a, role, at, why := h.authority(r)
	if why != "" {
		return Result{Status: "blocked", Reason: why, Record: r}, nil
	}
	resp, err := call(a, Request{Action: "status", Role: role, Destination: at, Operation: r.Operation})
	switch {
	case err != nil || !r.matchesAt(resp, role, at):
		h.note(r, r.Authority, "status", "unconfirmed")
		return h.settle(r, "uncertain", "reserve_unreachable", "fleet transport replenish --request-id "+id), nil
	case resp.Phase == PhaseAbsent:
		h.note(r, r.Authority, "status", PhaseAbsent)
		return h.promoteSpare(r, spare), nil
	case !apply(r, resp.Phase):
		h.diverge(r, r.Authority, "status", resp.Phase)
		return h.settle(r, "", "", ""), nil
	}
	h.note(r, r.Authority, "status", resp.Phase)
	reason := "replica_current"
	if r.Replica == nil || r.Replica.Phase != r.Remote {
		switch why := h.seed(r, spare); why {
		case "":
			reason = "replenished"
		case "spare_divergent":
			return h.settle(r, "blocked", why, "operator reconciliation"), nil
		default:
			return h.settle(r, "uncertain", why, "fleet transport replenish --request-id "+id), nil
		}
	}
	return h.settle(r, "ok", reason, ""), nil
}

// settle saves r and reports it. An empty status keeps describe's verdict;
// "ok" only renames the reason when describe also finds nothing pending.
func (h Home) settle(r *Record, status, reason, next string) Result {
	if h.save(r, false) != nil {
		return fail("failed", "journal_write_failed")
	}
	out := describe(r)
	switch {
	case status == "ok":
		if out.Status == "ok" {
			out.Reason = reason
		}
	case status != "":
		out.Status, out.Reason, out.Next = status, reason, next
	}
	return out
}

// seed copies r.Remote to the spare and accepts it only after reading it back.
// A lost reply is resolved by that read, never by assuming the write.
func (h Home) seed(r *Record, spare Adapter) string {
	resp, err := call(spare, Request{Action: "replicate", Role: "spare", Destination: r.Destination, Operation: r.Operation,
		RequestID: r.RequestID, Digest: r.Digest, Phase: r.Remote})
	if err == nil && resp.Status == "rejected" && resp.Role == "spare" && resp.Destination != nil && *resp.Destination == r.Destination {
		h.note(r, "spare", "replicate", "rejected")
		return "spare_divergent"
	}
	acked := err == nil && r.matches(resp, "spare") && resp.Phase == r.Remote
	st, err := call(spare, Request{Action: "status", Role: "spare", Destination: r.Destination, Operation: r.Operation})
	switch {
	case err != nil || !r.matches(st, "spare"):
		h.note(r, "spare", "status", "unconfirmed")
		return "spare_unconfirmed"
	case st.Phase == PhaseAbsent && !acked:
		h.note(r, "spare", "status", PhaseAbsent)
		return "spare_unconfirmed"
	case st.Phase != r.Remote:
		h.note(r, "spare", "status", "divergent_"+st.Phase)
		return "spare_divergent"
	}
	r.Replica = &Replica{Phase: r.Remote, At: h.now()}
	h.note(r, "spare", "replicate", r.Remote)
	return ""
}

// promoteSpare makes the spare the receipt authority after the reserve proved
// it lost the operation. The spare may trail the journal, or lead it after a
// crash between its write and the journal's, but it may never contradict
// either.
func (h Home) promoteSpare(r *Record, spare Adapter) Result {
	next := "fleet transport replenish --request-id " + r.RequestID
	st, err := call(spare, Request{Action: "status", Role: "spare", Destination: r.Destination, Operation: r.Operation})
	if err != nil || !r.matches(st, "spare") {
		h.note(r, "spare", "status", "unconfirmed")
		return h.settle(r, "uncertain", "spare_unreachable", next)
	}
	if st.Phase == PhaseAbsent {
		h.note(r, "spare", "status", PhaseAbsent)
		if r.Replica == nil {
			// Never copied: the same verdict as before replenishment existed.
			return h.settle(r, "uncertain", "authority_lost_record", "fleet transport recover --request-id "+r.RequestID)
		}
		r.State = StateConflict
		h.note(r, "spare", "promote", "lost")
		return h.settle(r, "blocked", "spare_lost", "operator reconciliation")
	}
	if (r.Replica != nil && regresses(&Record{Remote: r.Replica.Phase}, st.Phase)) ||
		(terminal(r.Remote) && terminal(st.Phase) && st.Phase != r.Remote) {
		h.note(r, "spare", "status", "divergent_"+st.Phase)
		return h.settle(r, "blocked", "spare_divergent", "operator reconciliation")
	}
	h.note(r, "spare", "status", st.Phase)
	if !regresses(r, st.Phase) {
		apply(r, st.Phase)
	}
	r.Replica = &Replica{Phase: st.Phase, At: h.now()}
	r.Authority = "spare"
	h.note(r, "spare", "promote", "authority")
	return h.settle(r, "ok", "spare_promoted", "")
}

// restoreFromSpare rebuilds a missing journal when the reserve answered that
// it no longer holds the request. Called by Restore under the writer lock,
// after the grant was fenced.
func (h Home) restoreFromSpare(g Grant, spare Adapter) Result {
	id := g.RequestID
	st, err := call(spare, Request{Action: "status", Role: "spare", Destination: g.Destination, RequestID: id, Digest: g.PayloadSHA256})
	if err != nil || !opRe.MatchString(st.Operation) || !bound(st, "spare", g.Destination, st.Operation) ||
		st.Phase == PhaseAbsent || st.RequestID != id || st.Digest != g.PayloadSHA256 || len(st.Payload) > 0 {
		return fail("uncertain", "restore_unconfirmed")
	}
	now := h.now()
	r := &Record{Version: 1, RequestID: id, Operation: st.Operation, Grant: g.ID, Destination: g.Destination, Digest: g.PayloadSHA256,
		ClaimedAt: now, Authority: "spare", State: StateSent, Replica: &Replica{Phase: st.Phase, At: now}}
	if st.Phase == PhaseCancelled || st.Phase == PhaseCancelling {
		r.RevokedAt = &now
		r.Cancel = CancelPending
	}
	apply(r, st.Phase)
	h.note(r, "reserve", "restore", PhaseAbsent)
	h.note(r, "spare", "restore", st.Phase)
	if h.save(r, true) != nil {
		return fail("failed", "journal_write_failed")
	}
	out := describe(r)
	if out.Status == "ok" {
		out.Reason = "restored_from_spare"
	}
	return out
}

// Spare queue: one file per operation, <op>.spare.json, so an executing
// spool that shares the folder by mistake never reads or hands it out.

type spareRecord struct {
	Operation   string       `json:"operation"`
	RequestID   string       `json:"requestId"`
	Digest      string       `json:"digest"`
	Destination Identity     `json:"destination"`
	Phase       string       `json:"phase"`
	Events      []spoolEvent `json:"events"`
}

const spareSuffix = ".spare.json"

func (s Spool) serveSpare(req Request) (Response, error) {
	bad := Response{Version: 1, Status: "failed", Reason: "invalid_request"}
	if len(req.Payload) > 0 || req.Result != "" {
		return bad, nil
	}
	switch req.Action {
	case "hello":
		return s.reply(""), nil
	case "status":
		if req.Operation == "" {
			if !ValidID(req.RequestID) || !digestRe.MatchString(req.Digest) {
				return bad, nil
			}
			rec, err := s.spareByRequest(req.RequestID)
			if err != nil {
				return Response{}, err
			}
			if rec == nil || rec.Digest != req.Digest {
				return s.reply(PhaseAbsent), nil
			}
			return s.answerSpare(rec, rec.Operation), nil
		}
		if !opRe.MatchString(req.Operation) {
			return bad, nil
		}
		rec, err := s.readSpare(req.Operation)
		if err != nil {
			return Response{}, err
		}
		return s.answerSpare(rec, req.Operation), nil
	case "replicate":
		if !opRe.MatchString(req.Operation) || !ValidID(req.RequestID) || !digestRe.MatchString(req.Digest) ||
			!phases[req.Phase] || req.Phase == PhaseAbsent {
			return bad, nil
		}
		return s.replicate(req)
	}
	// take, submit, cancel, finish, acknowledge: a spare executes nothing.
	return s.refuse("spare_passive"), nil
}

func (s Spool) replicate(req Request) (Response, error) {
	rec, err := s.readSpare(req.Operation)
	if err != nil {
		return Response{}, err
	}
	if rec == nil {
		other, err := s.spareByRequest(req.RequestID)
		if err != nil {
			return Response{}, err
		}
		if other != nil {
			return s.refuse("request_conflict"), nil
		}
		rec = &spareRecord{Operation: req.Operation, RequestID: req.RequestID, Digest: req.Digest, Destination: s.Identity,
			Phase: req.Phase, Events: []spoolEvent{{s.now(), req.Phase}}}
		return s.answerSpare(rec, req.Operation), s.writeSpare(rec)
	}
	if rec.RequestID != req.RequestID || rec.Digest != req.Digest {
		return s.refuse("operation_conflict"), nil
	}
	if rec.Phase == req.Phase {
		return s.answerSpare(rec, req.Operation), nil // a repeat changes nothing
	}
	if regresses(&Record{Remote: rec.Phase}, req.Phase) {
		return s.refuse("replica_diverged"), nil
	}
	rec.Phase = req.Phase
	rec.Events = append(rec.Events, spoolEvent{s.now(), req.Phase})
	return s.answerSpare(rec, req.Operation), s.writeSpare(rec)
}

func (s Spool) answerSpare(rec *spareRecord, op string) Response {
	r := s.reply(PhaseAbsent)
	r.Operation = op
	if rec != nil {
		r.Phase, r.RequestID, r.Digest = rec.Phase, rec.RequestID, rec.Digest
	}
	return r
}

func (s Spool) readSpare(op string) (*spareRecord, error) {
	raw, err := readPrivate(filepath.Join(s.Queue, op+spareSuffix))
	if errors.Is(err, ErrMissing) {
		return nil, nil
	}
	if err != nil {
		return nil, errSpool
	}
	var rec spareRecord
	if strict(raw, &rec) != nil || rec.Operation != op || rec.Destination != s.Identity || !ValidID(rec.RequestID) ||
		!digestRe.MatchString(rec.Digest) || !phases[rec.Phase] || rec.Phase == PhaseAbsent ||
		len(rec.Events) == 0 || rec.Events[len(rec.Events)-1].Phase != rec.Phase {
		return nil, errSpool
	}
	return &rec, nil
}

func (s Spool) writeSpare(rec *spareRecord) error {
	b, err := json.Marshal(rec)
	if err != nil || writeAtomic(filepath.Join(s.Queue, rec.Operation+spareSuffix), b, false) != nil {
		return errSpool
	}
	return nil
}

// spareByRequest refuses duplicate or unreadable copies rather than choosing.
func (s Spool) spareByRequest(id string) (*spareRecord, error) {
	ents, err := os.ReadDir(s.Queue)
	if err != nil {
		return nil, errSpool
	}
	var found *spareRecord
	for _, e := range ents {
		op, ok := strings.CutSuffix(e.Name(), spareSuffix)
		if !ok || !opRe.MatchString(op) {
			continue
		}
		rec, err := s.readSpare(op)
		if err != nil || rec == nil {
			return nil, errSpool
		}
		if rec.RequestID == id {
			if found != nil {
				return nil, errSpool
			}
			found = rec
		}
	}
	return found, nil
}

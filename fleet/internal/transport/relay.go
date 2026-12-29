package transport

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"path/filepath"
	"time"
)

// RelayMain is a primary that can never hand out work. The reserve is the
// sole writer of the execution queue, even before a coordinator fails.
// A separate local ledger retains the envelope and last confirmed phase.
// Never acquire transport.lock here: Send holds it across the adapter call.
func RelayMain(args []string, in io.Reader, out io.Writer) int {
	if len(args) != 2 || args[0] != "--home" {
		return 2
	}
	h := Home{Dir: args[1]}
	b, err := io.ReadAll(io.LimitReader(in, MaxPayload*2+1))
	var req Request
	if err != nil || len(b) > MaxPayload*2 || strict(b, &req) != nil || h.check() != nil {
		return 1
	}
	r, err := h.relay(req)
	if err != nil || json.NewEncoder(out).Encode(r) != nil {
		return 1
	}
	return 0
}

type relayEntry struct {
	Submission Request `json:"submission"`
	Phase      string  `json:"phase,omitempty"`
}

func (h Home) relay(req Request) (Response, error) {
	if req.Version != 1 || req.Role != "primary" || !allowed(req.Action, req.Role) || !req.Destination.valid() || req.Result != "" || req.Phase != "" {
		return Response{}, ErrInput
	}
	ep, why := h.endpoint(req.Destination)
	if why != "" {
		return Response{}, ErrUnsafe
	}
	if req.Action == "hello" {
		if req.Operation != "" || req.RequestID != "" || req.Digest != "" || len(req.Payload) > 0 {
			return Response{}, ErrInput
		}
		req.Role = "reserve"
		r, err := call(ep.Reserve, req)
		if err != nil || !bound(r, "reserve", req.Destination, "") {
			return Response{}, errUnconfirmed
		}
		r.Role = "primary"
		return r, nil
	}
	if !opRe.MatchString(req.Operation) {
		return Response{}, ErrInput
	}
	dir := filepath.Join(h.Dir, "relay")
	if privateDir(dir) != nil {
		return Response{}, ErrUnsafe
	}
	unlock, err := lock(filepath.Join(dir, ".lock"), 10*time.Second)
	if err != nil {
		return Response{}, err
	}
	defer unlock()
	path := filepath.Join(dir, req.Operation+".json")
	data, err := readPrivate(path)
	var entry relayEntry
	if req.Action == "submit" {
		if !errors.Is(err, ErrMissing) || !ValidID(req.RequestID) {
			return Response{}, ErrUnsafe
		}
		payload, digest, err := Canonical(req.Payload)
		if err != nil || digest != req.Digest {
			return Response{}, ErrInput
		}
		req.Payload = payload
		entry.Submission = req
		// A crash from here on must never cause another submit.
		b, err := json.Marshal(entry)
		if err != nil || writeAtomic(path, b, true) != nil {
			return Response{}, ErrUnsafe
		}
	} else {
		if err != nil || req.RequestID != "" || req.Digest != "" || len(req.Payload) > 0 || strict(data, &entry) != nil {
			return Response{}, ErrUnsafe
		}
		s := entry.Submission
		_, digest, err := Canonical(s.Payload)
		if err != nil || digest != s.Digest || s.Version != 1 || s.Role != "primary" || s.Action != "submit" ||
			s.Operation != req.Operation || s.Destination != req.Destination || !ValidID(s.RequestID) ||
			(entry.Phase != "" && (!phases[entry.Phase] || entry.Phase == PhaseAbsent)) {
			return Response{}, ErrUnsafe
		}
	}
	req.Role = "reserve"
	r, err := call(ep.Reserve, req)
	if err != nil || !bound(r, "reserve", req.Destination, req.Operation) || r.Phase == PhaseAbsent ||
		r.RequestID != entry.Submission.RequestID || r.Digest != entry.Submission.Digest || len(r.Payload) > 0 ||
		regresses(&Record{Remote: entry.Phase}, r.Phase) {
		return Response{}, errUnconfirmed
	}
	entry.Phase = r.Phase
	b, err := json.Marshal(entry)
	if err != nil || writeAtomic(path, b, false) != nil {
		return Response{}, errUnconfirmed
	}
	r.Role = "primary"
	return r, nil
}

// An interrupted lookup must leave the ID unavailable to Send. A later
// Restore may retry only the same lookup, even if policy has changed.
func (h Home) restorePath(id string) string {
	return filepath.Join(h.Dir, "ops", id+".restore")
}

func (h Home) fenceRestore(g Grant) error {
	path := h.restorePath(g.RequestID)
	data, err := json.Marshal(g)
	if err != nil {
		return ErrUnsafe
	}
	old, err := readPrivate(path)
	if errors.Is(err, ErrMissing) {
		return writeAtomic(path, data, true)
	}
	if err != nil || !bytes.Equal(old, data) {
		return ErrUnsafe
	}
	return nil
}

// Restore reconstructs a missing journal from the configured reserve. The
// independently retained policy must bind the request ID, body and generation.
// This is a read on the queue, never a new grant, submit or take.
func (h Home) Restore(id string) (Result, error) {
	if !ValidID(id) {
		return Result{}, ErrInput
	}
	unlock, res, ok := h.open()
	if !ok {
		return res, nil
	}
	defer unlock()
	if r, err := h.load(id); err == nil {
		return because(r, "already_claimed"), nil
	} else if !errors.Is(err, ErrNotFound) {
		return h.loadFailure(err), nil
	}
	grants, err := h.loadPolicy()
	if err != nil {
		return fail("blocked", reasonFor(err, "policy")), nil
	}
	var g Grant
	for _, candidate := range grants {
		if candidate.RequestID == id {
			g = candidate
			break
		}
	}
	if g.PayloadSHA256 == "" {
		return fail("blocked", "restore_requires_pinned_grant"), nil
	}
	if h.fenceRestore(g) != nil {
		return fail("blocked", "restore_conflict"), nil
	}
	ep, why := h.endpoint(g.Destination)
	if why != "" {
		return fail("blocked", why), nil
	}
	resp, err := call(ep.Reserve, Request{Action: "status", Role: "reserve", Destination: g.Destination, RequestID: id, Digest: g.PayloadSHA256})
	if err == nil && bound(resp, "reserve", g.Destination, "") && resp.Phase == PhaseAbsent {
		// The reserve answered and no longer holds the request. Only a
		// configured spare may still prove what happened; it is read, never fed.
		spare, ok, why := h.spare(g.Destination)
		if why != "" {
			return fail("blocked", why), nil
		}
		if ok {
			return h.restoreFromSpare(g, spare), nil
		}
	}
	if err != nil || !opRe.MatchString(resp.Operation) || !bound(resp, "reserve", g.Destination, resp.Operation) ||
		resp.Phase == PhaseAbsent || resp.RequestID != id || resp.Digest != g.PayloadSHA256 || len(resp.Payload) > 0 {
		return fail("uncertain", "restore_unconfirmed"), nil
	}
	now := h.now()
	r := &Record{Version: 1, RequestID: id, Operation: resp.Operation, Grant: g.ID, Destination: g.Destination, Digest: g.PayloadSHA256,
		ClaimedAt: now, Authority: "reserve", State: StateSent}
	if resp.Phase == PhaseCancelled || resp.Phase == PhaseCancelling {
		r.RevokedAt = &now
		r.Cancel = CancelPending
	}
	apply(r, resp.Phase)
	h.note(r, "reserve", "restore", resp.Phase)
	if h.save(r, true) != nil {
		return fail("failed", "journal_write_failed"), nil
	}
	return because(r, "restored"), nil
}

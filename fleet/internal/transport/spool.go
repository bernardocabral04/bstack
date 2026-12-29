package transport

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// Spool is the reference queue adapter: a private directory per queue, with
// an optional mirror written before every acknowledgement. The primary mirrors
// into the reserve's directory, so the reserve holds every acknowledged event.
//
// It offers no delete, purge, loss or fault action. A destination worker uses
// take, finish and acknowledge; Fleet itself never sends those.
type Spool struct {
	Queue, Mirror, Role string
	Identity            Identity
	Now                 func() time.Time
}

type spoolEvent struct {
	At    time.Time `json:"at"`
	Phase string    `json:"phase"`
}

type spoolRecord struct {
	Operation   string          `json:"operation"`
	RequestID   string          `json:"requestId"`
	Digest      string          `json:"digest"`
	Destination Identity        `json:"destination"`
	Payload     json.RawMessage `json:"payload"`
	Phase       string          `json:"phase"`
	Events      []spoolEvent    `json:"events"`
}

var errSpool = errors.New("spool io")

// SpoolMain parses argv, serves one request from in and writes one line to out.
// A non-zero return means the effect is unknown.
func SpoolMain(args []string, in io.Reader, out io.Writer) int {
	s := Spool{}
	gen := ""
	for len(args) > 0 {
		if len(args) < 2 {
			return 2
		}
		k, v := args[0], args[1]
		args = args[2:]
		switch k {
		case "--queue":
			s.Queue = v
		case "--mirror":
			s.Mirror = v
		case "--role":
			s.Role = v
		case "--name":
			s.Identity.Name = v
		case "--generation":
			gen = v
		default:
			return 2
		}
	}
	n := 0
	for _, c := range gen {
		if c < '0' || c > '9' || n > 1<<20 {
			return 2
		}
		n = n*10 + int(c-'0')
	}
	s.Identity.Generation = n
	if (s.Role != "primary" && s.Role != "reserve" && s.Role != "spare") || !s.Identity.valid() || !filepath.IsAbs(s.Queue) ||
		(s.Mirror != "" && (!filepath.IsAbs(s.Mirror) || s.Role != "primary")) {
		return 2
	}
	raw, err := io.ReadAll(io.LimitReader(in, MaxPayload*2+1))
	if err != nil || len(raw) > MaxPayload*2 {
		return 1
	}
	resp, err := s.Serve(bytes.TrimSpace(raw))
	if err != nil {
		return 1
	}
	b, _ := json.Marshal(resp)
	if _, err := out.Write(append(b, '\n')); err != nil {
		return 1
	}
	return 0
}

func (s Spool) now() time.Time {
	if s.Now != nil {
		return s.Now().UTC()
	}
	return time.Now().UTC()
}

func (s Spool) reply(phase string) Response {
	id := s.Identity
	return Response{Version: 1, Status: "ok", Role: s.Role, Destination: &id, Phase: phase}
}

func (s Spool) refuse(reason string) Response {
	id := s.Identity
	return Response{Version: 1, Status: "rejected", Reason: reason, Role: s.Role, Destination: &id}
}

// Serve handles one decoded request. Errors are returned only for IO failures.
func (s Spool) Serve(raw []byte) (Response, error) {
	var req Request
	if strict(raw, &req) != nil || req.Version != 1 {
		return Response{Version: 1, Status: "failed", Reason: "invalid_request"}, nil
	}
	if req.Role != s.Role || req.Destination != s.Identity {
		return Response{Version: 1, Status: "failed", Reason: "wrong_destination"}, nil
	}
	dirs := []string{s.Queue}
	if s.Mirror != "" {
		dirs = append(dirs, s.Mirror)
	}
	for _, d := range dirs {
		if (Home{Dir: d}).check() != nil || s.Mirror != "" && filepath.Clean(s.Queue) == filepath.Clean(s.Mirror) {
			return Response{}, errSpool
		}
		unlock, err := lock(filepath.Join(d, ".lock"), 10*time.Second)
		if err != nil {
			return Response{}, errSpool
		}
		defer unlock()
	}
	if s.Role == "spare" {
		return s.serveSpare(req)
	}
	fence, err := s.loadFence()
	if err != nil {
		return Response{}, err
	}
	switch {
	case req.Action == "fence" || req.Action == "handover":
		if s.Role != "reserve" || s.Mirror != "" {
			return Response{Version: 1, Status: "failed", Reason: "unsupported_action"}, nil
		}
		if req.Action == "fence" {
			return s.fence(req, fence)
		}
		return s.handover(req, fence)
	case fence != nil && req.Action != "hello" && req.Action != "status":
		// A successor owns this destination now: this queue only answers reads.
		r := s.refuse("fenced")
		r.Fence = fence
		return r, nil
	}
	resp, err := s.serveQueue(req)
	if err == nil && fence != nil && resp.Status == "ok" {
		resp.Fence = fence
	}
	return resp, err
}

func (s Spool) serveQueue(req Request) (Response, error) {
	if req.Successor != nil || req.Succession != "" {
		return Response{Version: 1, Status: "failed", Reason: "invalid_request"}, nil
	}
	switch req.Action {
	case "hello":
		return s.reply(""), nil
	case "take":
		return s.take()
	}
	if req.Action == "status" && req.Operation == "" && s.Role == "reserve" && ValidID(req.RequestID) && digestRe.MatchString(req.Digest) && len(req.Payload) == 0 && req.Result == "" {
		rec, err := s.byRequest(req.RequestID)
		if err != nil {
			return Response{}, err
		}
		if rec == nil || rec.Digest != req.Digest {
			return s.reply(PhaseAbsent), nil
		}
		return s.answer(rec, rec.Operation), nil
	}
	if !opRe.MatchString(req.Operation) {
		return Response{Version: 1, Status: "failed", Reason: "invalid_request"}, nil
	}
	split, err := s.diverged(req.Operation)
	if err != nil {
		return Response{}, err
	}
	if split {
		return s.refuse("mirror_diverged"), nil
	}
	rec, err := s.read(s.Queue, req.Operation)
	if err != nil {
		return Response{}, err
	}
	switch req.Action {
	case "submit":
		return s.submit(req, rec)
	case "status":
		return s.answer(rec, req.Operation), nil
	case "cancel":
		return s.advance(rec, req.Operation, map[string]string{PhaseSubmitted: PhaseCancelled, PhaseActive: PhaseCancelling})
	case "finish":
		if req.Result != PhaseDone && req.Result != PhaseFailed {
			return Response{Version: 1, Status: "failed", Reason: "invalid_request"}, nil
		}
		return s.advance(rec, req.Operation, map[string]string{PhaseActive: req.Result, PhaseCancelling: req.Result})
	case "acknowledge":
		return s.advance(rec, req.Operation, map[string]string{PhaseCancelling: PhaseCancelled})
	}
	return Response{Version: 1, Status: "failed", Reason: "unsupported_action"}, nil
}

func (s Spool) answer(rec *spoolRecord, op string) Response {
	r := s.reply(PhaseAbsent)
	r.Operation = op
	if rec != nil {
		r.Phase, r.RequestID, r.Digest = rec.Phase, rec.RequestID, rec.Digest
	}
	return r
}

func (s Spool) submit(req Request, rec *spoolRecord) (Response, error) {
	payload, digest, err := Canonical(req.Payload)
	if err != nil || digest != req.Digest || !ValidID(req.RequestID) {
		return s.refuse("invalid_payload"), nil
	}
	if rec != nil {
		if rec.Digest != digest || rec.RequestID != req.RequestID {
			return s.refuse("operation_conflict"), nil
		}
		return s.answer(rec, req.Operation), nil
	}
	// A fresh coordinator may have lost its claim and generated another operation.
	// Serialize the uniqueness check with the write under the queue lock.
	for _, dir := range []string{s.Queue, s.Mirror} {
		if dir == "" {
			continue
		}
		other := s
		other.Queue = dir
		old, err := other.byRequest(req.RequestID)
		if err != nil {
			return Response{}, err
		}
		if old != nil {
			r := s.refuse("request_conflict")
			r.Operation = req.Operation
			return r, nil
		}
	}
	rec = &spoolRecord{Operation: req.Operation, RequestID: req.RequestID, Digest: digest, Destination: s.Identity,
		Payload: payload, Phase: PhaseSubmitted, Events: []spoolEvent{{s.now(), PhaseSubmitted}}}
	return s.answer(rec, req.Operation), s.write(rec)
}

func (s Spool) advance(rec *spoolRecord, op string, moves map[string]string) (Response, error) {
	if rec == nil {
		return s.answer(nil, op), nil
	}
	if next, ok := moves[rec.Phase]; ok {
		rec.Phase = next
		rec.Events = append(rec.Events, spoolEvent{s.now(), next})
		if err := s.write(rec); err != nil {
			return Response{}, err
		}
	}
	return s.answer(rec, op), nil
}

// take hands the oldest submitted request to the destination worker.
func (s Spool) take() (Response, error) {
	ents, err := os.ReadDir(s.Queue)
	if err != nil {
		return Response{}, errSpool
	}
	var pending []*spoolRecord
	for _, e := range ents {
		op, ok := strings.CutSuffix(e.Name(), ".json")
		if !ok || !opRe.MatchString(op) {
			continue
		}
		if split, err := s.diverged(op); err != nil {
			return Response{}, err
		} else if split {
			continue // the reserve moved on alone: never hand it out here again
		}
		rec, err := s.read(s.Queue, op)
		if err != nil {
			return Response{}, err
		}
		if rec != nil && rec.Phase == PhaseSubmitted {
			pending = append(pending, rec)
		}
	}
	if len(pending) == 0 {
		return s.reply(PhaseAbsent), nil
	}
	sort.Slice(pending, func(i, j int) bool { return pending[i].Events[0].At.Before(pending[j].Events[0].At) })
	rec := pending[0]
	rec.Phase = PhaseActive
	rec.Events = append(rec.Events, spoolEvent{s.now(), PhaseActive})
	if err := s.write(rec); err != nil {
		return Response{}, err
	}
	r := s.answer(rec, rec.Operation)
	r.Payload = rec.Payload
	return r, nil
}

func (s Spool) read(dir, op string) (*spoolRecord, error) {
	raw, err := readPrivate(filepath.Join(dir, op+".json"))
	if errors.Is(err, ErrMissing) {
		return nil, nil
	}
	if err != nil {
		return nil, errSpool
	}
	var rec spoolRecord
	if strict(raw, &rec) != nil || rec.Operation != op || rec.Destination != s.Identity ||
		!ValidID(rec.RequestID) || !phases[rec.Phase] || rec.Phase == PhaseAbsent ||
		len(rec.Events) == 0 || rec.Events[len(rec.Events)-1].Phase != rec.Phase {
		return nil, errSpool
	}
	if _, digest, err := Canonical(rec.Payload); err != nil || digest != rec.Digest {
		return nil, errSpool
	}
	return &rec, nil
}

// diverged reports whether the reserve's copy of op no longer matches this
// queue's copy. The primary writes the mirror first with the same bytes, so
// any difference means the reserve acted alone (take, cancel, finish) or one
// copy was lost or altered. Such an operation is frozen on the primary: it is
// neither handed out nor rewritten, and the reserve's data stays untouched.
// A crash between the two writes also freezes it, which is safe.
func (s Spool) diverged(op string) (bool, error) {
	if s.Mirror == "" {
		return false, nil
	}
	mine, err := readPrivate(filepath.Join(s.Queue, op+".json"))
	if err != nil && !errors.Is(err, ErrMissing) {
		return false, errSpool
	}
	theirs, rerr := readPrivate(filepath.Join(s.Mirror, op+".json"))
	if rerr != nil && !errors.Is(rerr, ErrMissing) {
		return false, errSpool
	}
	if err != nil && rerr != nil {
		return false, nil // neither side knows the operation
	}
	return err != nil || rerr != nil || !bytes.Equal(mine, theirs), nil
}

// write replicates to the mirror first, so an acknowledgement always implies
// the reserve already holds the event.
func (s Spool) write(rec *spoolRecord) error {
	b, err := json.Marshal(rec)
	if err != nil {
		return errSpool
	}
	if s.Mirror != "" {
		if writeAtomic(filepath.Join(s.Mirror, rec.Operation+".json"), b, false) != nil {
			return errSpool
		}
	}
	if writeAtomic(filepath.Join(s.Queue, rec.Operation+".json"), b, false) != nil {
		return errSpool
	}
	return nil
}

// byRequest is called with the queue lock held. Do not select arbitrarily
// among duplicate IDs left by older versions or ignore corrupt records.
func (s Spool) byRequest(id string) (*spoolRecord, error) {
	entries, err := os.ReadDir(s.Queue)
	if err != nil {
		return nil, errSpool
	}
	var found *spoolRecord
	for _, e := range entries {
		op, ok := strings.CutSuffix(e.Name(), ".json")
		if !ok || !opRe.MatchString(op) {
			continue
		}
		rec, err := s.read(s.Queue, op)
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

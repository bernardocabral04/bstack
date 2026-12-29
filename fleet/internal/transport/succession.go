package transport

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"time"
)

// A succession replaces the executing reserve of one destination with a new
// generation, the successor. It is opt-in twice: the operator configures the
// successor's queue in executors.json and authorises the move, for a bounded
// window, in policy.json. Fleet first fences the previous executor's queue
// and only trusts the fence once it reads it back. A fenced queue answers
// reads and nothing else, so neither the old worker nor an old primary that
// mirrors into it can take, finish or accept work again, even after it comes
// back. Only requests the fenced queue still holds as never taken move to
// the successor, under the same operation; anything started there is an
// uncertain effect and is quarantined, never repeated. There is no timeout:
// an old queue that does not answer leaves its requests uncertain.

// ErrExecutors marks an invalid executors.json.
var ErrExecutors = errors.New("executors invalid")

// Succession authorises moving a destination's executor from Destination's
// generation to Successor, once, inside [IssuedAt, ExpiresAt).
type Succession struct {
	ID          string    `json:"id"`
	Destination Identity  `json:"destination"`
	Successor   int       `json:"successor"`
	IssuedAt    time.Time `json:"issuedAt"`
	ExpiresAt   time.Time `json:"expiresAt"`
}

func (s Succession) to() Identity { return Identity{Name: s.Destination.Name, Generation: s.Successor} }

func validSuccessions(ss []Succession) bool {
	ids, from := map[string]bool{}, map[Identity]bool{}
	for _, s := range ss {
		if !ValidID(s.ID) || !s.Destination.valid() || s.Successor <= s.Destination.Generation || ids[s.ID] ||
			from[s.Destination] || s.IssuedAt.IsZero() || !s.ExpiresAt.After(s.IssuedAt) || s.ExpiresAt.Sub(s.IssuedAt) > MaxGrant {
			return false
		}
		ids[s.ID], from[s.Destination] = true, true
	}
	return true
}

// Fence is the durable mark a queue keeps once a successor owns its
// destination. It is written once and never changes.
type Fence struct {
	Successor  Identity  `json:"successor"`
	Succession string    `json:"succession"`
	At         time.Time `json:"at"`
}

type fenceFile struct {
	Destination Identity  `json:"destination"`
	Successor   Identity  `json:"successor"`
	Succession  string    `json:"succession"`
	At          time.Time `json:"at"`
}

const fenceName = "fence.json"

func validFence(f Fence, id Identity) bool {
	return f.Successor.Name == id.Name && f.Successor.Generation > id.Generation && ValidID(f.Succession) && !f.At.IsZero()
}

// loadFence reads the fence of this queue and, for a primary, of its mirror:
// a primary whose reserve is fenced is fenced too.
func (s Spool) loadFence() (*Fence, error) {
	dirs := []string{s.Queue}
	if s.Mirror != "" {
		dirs = append(dirs, s.Mirror)
	}
	for _, d := range dirs {
		raw, err := readPrivate(filepath.Join(d, fenceName))
		if errors.Is(err, ErrMissing) {
			continue
		}
		if err != nil {
			return nil, errSpool
		}
		var f fenceFile
		if strict(raw, &f) != nil || f.Destination != s.Identity {
			return nil, errSpool
		}
		fc := Fence{Successor: f.Successor, Succession: f.Succession, At: f.At}
		if !validFence(fc, s.Identity) {
			return nil, errSpool
		}
		return &fc, nil
	}
	return nil, nil
}

// fence marks the queue for a successor. Repeating it changes nothing;
// another successor is refused and shown the fence that holds.
func (s Spool) fence(req Request, cur *Fence) (Response, error) {
	bad := Response{Version: 1, Status: "failed", Reason: "invalid_request"}
	if req.Successor == nil || req.Operation != "" || req.RequestID != "" || req.Digest != "" || len(req.Payload) > 0 ||
		req.Result != "" || req.Phase != "" {
		return bad, nil
	}
	want := Fence{Successor: *req.Successor, Succession: req.Succession, At: s.now()}
	if !validFence(want, s.Identity) {
		return bad, nil
	}
	if cur != nil {
		r := s.reply("")
		if cur.Successor != want.Successor {
			r = s.refuse("fence_conflict")
		}
		r.Fence = cur
		return r, nil
	}
	b, err := json.Marshal(fenceFile{Destination: s.Identity, Successor: want.Successor, Succession: want.Succession, At: want.At})
	if err != nil || writeAtomic(filepath.Join(s.Queue, fenceName), b, true) != nil {
		return Response{}, errSpool
	}
	r := s.reply("")
	r.Fence = &want
	return r, nil
}

// handover returns the body of an operation the fenced queue never handed
// out. It changes nothing, so a lost reply is simply asked again.
func (s Spool) handover(req Request, cur *Fence) (Response, error) {
	if !opRe.MatchString(req.Operation) || req.Successor == nil || req.RequestID != "" || req.Digest != "" ||
		len(req.Payload) > 0 || req.Result != "" || req.Phase != "" {
		return Response{Version: 1, Status: "failed", Reason: "invalid_request"}, nil
	}
	if cur == nil {
		return s.refuse("not_fenced"), nil
	}
	if cur.Successor != *req.Successor {
		r := s.refuse("fence_conflict")
		r.Fence = cur
		return r, nil
	}
	rec, err := s.read(s.Queue, req.Operation)
	if err != nil {
		return Response{}, err
	}
	r := s.answer(rec, req.Operation)
	r.Fence = cur
	if rec != nil && rec.Phase == PhaseSubmitted {
		r.Payload = rec.Payload
	}
	return r, nil
}

// executors.json: the operator's successor queues, one per new generation.

type executorEntry struct {
	Identity
	Reserve Adapter `json:"reserve"`
}

type executorsFile struct {
	Version   int             `json:"version"`
	Executors []executorEntry `json:"executors"`
}

// loadExecutors reads executors.json. ErrMissing means successions are off.
// Every successor is newer than its configured destination and has its own
// command, distinct from every other queue Fleet knows.
func (h Home) loadExecutors() (map[Identity]Adapter, error) {
	raw, err := readPrivate(filepath.Join(h.Dir, "executors.json"))
	if err != nil {
		return nil, err
	}
	var f executorsFile
	if strict(raw, &f) != nil || f.Version != 1 || f.Executors == nil {
		return nil, ErrExecutors
	}
	eps, err := h.loadEndpoints()
	if err != nil {
		return nil, ErrExecutors
	}
	used := [][]string{}
	for _, e := range eps {
		used = append(used, e.Primary.Argv, e.Reserve.Argv)
	}
	spares, err := h.loadSpares()
	if err != nil && !errors.Is(err, ErrMissing) {
		return nil, ErrExecutors
	}
	for _, s := range spares {
		used = append(used, s.Spare.Argv)
	}
	out := map[Identity]Adapter{}
	for _, x := range f.Executors {
		i := slices.IndexFunc(eps, func(e Endpoint) bool { return e.Name == x.Name })
		if _, dup := out[x.Identity]; dup || !x.valid() || !x.Reserve.valid() || i < 0 || x.Generation <= eps[i].Generation ||
			slices.ContainsFunc(used, func(a []string) bool { return slices.Equal(a, x.Reserve.Argv) }) {
			return nil, ErrExecutors
		}
		used = append(used, x.Reserve.Argv)
		out[x.Identity] = x.Reserve
	}
	return out, nil
}

// checkSuccessions ties each authorised succession to configured queues.
func (h Home) checkSuccessions() string {
	p, err := h.policyFile()
	if err != nil {
		return reasonFor(err, "policy")
	}
	if len(p.Successions) == 0 {
		if _, err := h.loadExecutors(); err != nil && !errors.Is(err, ErrMissing) {
			return reasonFor(err, "executors")
		}
		return ""
	}
	for _, s := range p.Successions {
		if _, _, why := h.executorPair(s); why != "" {
			return why
		}
	}
	return ""
}

// executorAt returns the executing reserve of id: the endpoint's reserve at
// its generation, or a configured successor.
func (h Home) executorAt(id Identity) (Adapter, string) {
	ep, why := h.endpointNamed(id.Name)
	if why != "" {
		return Adapter{}, why
	}
	if id.Generation == ep.Generation {
		return ep.Reserve, ""
	}
	ex, err := h.loadExecutors()
	if err != nil {
		return Adapter{}, reasonFor(err, "executors")
	}
	a, ok := ex[id]
	if !ok {
		return Adapter{}, "executor_not_configured"
	}
	return a, ""
}

func (h Home) executorPair(s Succession) (Adapter, Adapter, string) {
	old, why := h.executorAt(s.Destination)
	if why != "" {
		return Adapter{}, Adapter{}, why
	}
	if ep, _ := h.endpointNamed(s.Destination.Name); s.to().Generation == ep.Generation {
		return Adapter{}, Adapter{}, "executor_not_configured"
	}
	next, why := h.executorAt(s.to())
	if why != "" {
		return Adapter{}, Adapter{}, why
	}
	return old, next, ""
}

func (h Home) endpointNamed(name string) (Endpoint, string) {
	eps, err := h.loadEndpoints()
	if err != nil {
		return Endpoint{}, reasonFor(err, "endpoints")
	}
	for _, e := range eps {
		if e.Name == name {
			return e, ""
		}
	}
	return Endpoint{}, "unknown_destination"
}

// The local succession journal: one file per fenced executor, written before
// the fence is asked for, so a crash never leaves Fleet unaware of it.

type successionRecord struct {
	Version     int       `json:"version"`
	Destination Identity  `json:"destination"`
	Successor   Identity  `json:"successor"`
	Successions []string  `json:"successions"`
	State       string    `json:"state"` // fencing, fenced
	FencedAt    time.Time `json:"fencedAt,omitzero"`
	Receipts    []Receipt `json:"receipts"`
}

func (h Home) successionPath(id Identity) string {
	return filepath.Join(h.Dir, "succession", fmt.Sprintf("%s-%d.json", id.Name, id.Generation))
}

func (h Home) loadSuccession(id Identity) (*successionRecord, error) {
	raw, err := readPrivate(h.successionPath(id))
	if err != nil {
		return nil, err
	}
	var s successionRecord
	if strict(raw, &s) != nil || s.Version != 1 || s.Destination != id || s.Successor.Name != id.Name ||
		s.Successor.Generation <= id.Generation || (s.State != "fencing" && s.State != "fenced") {
		return nil, ErrUnsafe
	}
	return &s, nil
}

func (h Home) saveSuccession(s *successionRecord) error {
	d := filepath.Join(h.Dir, "succession")
	if err := os.Mkdir(d, 0o700); err != nil && !errors.Is(err, os.ErrExist) {
		return ErrUnsafe
	}
	if privateDir(d) != nil {
		return ErrUnsafe
	}
	b, err := json.MarshalIndent(s, "", "  ")
	if err != nil {
		return err
	}
	return writeAtomic(h.successionPath(s.Destination), append(b, '\n'), false)
}

// fencedFor reports whether Fleet has started fencing the executor id.
func (h Home) fencedFor(id Identity) (bool, error) {
	_, err := h.loadSuccession(id)
	if errors.Is(err, ErrMissing) {
		return false, nil
	}
	return err == nil, err
}

// SuccessionReport is the outcome of one succession pass.
type SuccessionReport struct {
	Version    int            `json:"version"`
	At         time.Time      `json:"at"`
	Succession string         `json:"succession"`
	From       Identity       `json:"from"`
	To         Identity       `json:"to"`
	Status     string         `json:"status"`
	Reason     string         `json:"reason"`
	Next       string         `json:"nextAction,omitempty"`
	Requests   []RecoveryItem `json:"requests"`
}

// plan is a succession whose fence Fleet has read back in this pass.
type plan struct {
	Succession
	old, next Adapter
}

// authorised returns the succession named id if policy allows it now.
func (h Home) authorised(id string) (Succession, string) {
	p, err := h.policyFile()
	if err != nil {
		return Succession{}, reasonFor(err, "policy")
	}
	i := slices.IndexFunc(p.Successions, func(s Succession) bool { return s.ID == id })
	if i < 0 {
		return Succession{}, "no_succession"
	}
	s, now := p.Successions[i], h.now()
	switch {
	case now.Before(s.IssuedAt):
		return s, "succession_not_yet_valid"
	case !now.Before(s.ExpiresAt):
		return s, "succession_expired"
	}
	return s, ""
}

// Succeed fences the previous executor of the authorised succession, then
// hands every request of that executor that was never taken to the
// successor. It may be repeated at any time: each step is read back.
func (h Home) Succeed(id string) (SuccessionReport, error) {
	if !ValidID(id) {
		return SuccessionReport{}, ErrInput
	}
	rep := SuccessionReport{Version: 1, At: h.now(), Succession: id, Status: "ok", Requests: []RecoveryItem{}}
	s, why := h.authorised(id)
	rep.From, rep.To = s.Destination, s.to()
	if why != "" {
		rep.Status, rep.Reason = "blocked", why
		return rep, nil
	}
	p, res := h.ensureFence(s)
	if res.Status != "ok" {
		rep.Status, rep.Reason, rep.Next = res.Status, res.Reason, res.Next
		return rep, nil
	}
	ids, top := h.List()
	if top.Status != "ok" {
		rep.Status, rep.Reason = top.Status, top.Reason
		return rep, nil
	}
	worst := map[string]int{"ok": 0, "uncertain": 1, "failed": 2, "blocked": 3}
	for _, it := range ids {
		r := it.Record
		if r == nil || r.Destination.Name != s.Destination.Name {
			continue
		}
		out := it
		if r.executing() == s.Destination || (r.Executor != nil && r.Executor.Succession == id) {
			out = h.HandOver(r.RequestID, p)
		} else if r.executing() != s.to() {
			continue
		}
		rep.Requests = append(rep.Requests, item(r.RequestID, out))
		st := out.Status
		if _, known := worst[st]; !known {
			st = "failed"
		}
		if worst[st] > worst[rep.Status] {
			rep.Status = st
		}
	}
	if rep.Status != "ok" {
		rep.Reason = "succession_incomplete"
	} else {
		rep.Reason = "succeeded"
	}
	return rep, nil
}

// ensureFence records the intent, asks the old executor for the fence and
// accepts it only once a fresh hello shows it. It never calls the successor
// before that.
func (h Home) ensureFence(s Succession) (plan, Result) {
	unlock, res, ok := h.open()
	if !ok {
		return plan{}, res
	}
	defer unlock()
	old, next, why := h.executorPair(s)
	if why != "" {
		return plan{}, fail("blocked", why)
	}
	j, err := h.loadSuccession(s.Destination)
	switch {
	case errors.Is(err, ErrMissing):
		j = &successionRecord{Version: 1, Destination: s.Destination, Successor: s.to(), State: "fencing", Receipts: []Receipt{}}
	case err != nil:
		return plan{}, fail("blocked", "succession_insecure")
	case j.Successor != s.to():
		return plan{}, fail("blocked", "succession_conflict")
	}
	if !slices.Contains(j.Successions, s.ID) {
		j.Successions = append(j.Successions, s.ID)
	}
	note := func(role, action, result string) {
		j.Receipts = append(j.Receipts, Receipt{At: h.now(), Role: role, Action: action, Result: result})
	}
	if j.State == "fencing" {
		note("local", "fence", "intent")
		if h.saveSuccession(j) != nil {
			return plan{}, fail("failed", "journal_write_failed")
		}
	}
	to := s.to()
	ack, err := call(old, Request{Action: "fence", Role: "reserve", Destination: s.Destination, Successor: &to, Succession: s.ID})
	if err == nil && ack.Status == "rejected" && ack.Reason == "fence_conflict" && ack.Role == "reserve" &&
		ack.Destination != nil && *ack.Destination == s.Destination {
		note("reserve", "fence", "conflict")
		h.saveSuccession(j)
		return plan{}, fail("blocked", "fence_conflict")
	}
	// The reply alone proves nothing: only a fresh read of the fence does.
	hello, err := call(old, Request{Action: "hello", Role: "reserve", Destination: s.Destination})
	switch {
	case err != nil || !bound(hello, "reserve", s.Destination, ""):
		note("reserve", "hello", "unconfirmed")
		h.saveSuccession(j)
		return plan{}, Result{Status: "uncertain", Reason: "fence_unconfirmed", Next: "fleet transport succeed --succession " + s.ID}
	case hello.Fence == nil:
		note("reserve", "hello", "unfenced")
		h.saveSuccession(j)
		return plan{}, Result{Status: "uncertain", Reason: "fence_unconfirmed", Next: "fleet transport succeed --succession " + s.ID}
	case hello.Fence.Successor != to:
		note("reserve", "hello", "conflict")
		h.saveSuccession(j)
		return plan{}, fail("blocked", "fence_conflict")
	}
	if j.State != "fenced" {
		j.State, j.FencedAt = "fenced", h.now()
		note("reserve", "fence", "confirmed")
		if h.saveSuccession(j) != nil {
			return plan{}, fail("failed", "journal_write_failed")
		}
	}
	nh, err := call(next, Request{Action: "hello", Role: "reserve", Destination: to})
	switch {
	case err != nil || !bound(nh, "reserve", to, ""):
		return plan{}, Result{Status: "uncertain", Reason: "successor_unreachable", Next: "fleet transport succeed --succession " + s.ID}
	case nh.Fence != nil:
		return plan{}, fail("blocked", "successor_fenced")
	}
	return plan{Succession: s, old: old, next: next}, Result{Status: "ok"}
}

// HandOver settles one request of a fenced executor. The fenced queue's own
// phase decides: never taken moves to the successor, started is quarantined,
// ended stays where it is.
func (h Home) HandOver(id string, p plan) Result {
	unlock, res, ok := h.open()
	if !ok {
		return res
	}
	defer unlock()
	r, err := h.load(id)
	if err != nil {
		return h.loadFailure(err)
	}
	if r.Executor != nil && r.Executor.Succession == p.ID {
		return describe(r) // already settled by this succession
	}
	if r.executing() != p.Destination || quarantined(r.State) || frozen(r) ||
		(terminal(r.Remote) && !ambiguous(r.State) && r.Cancel != CancelPending) {
		return describe(r)
	}
	out := h.handover(r, p)
	if h.save(r, false) != nil {
		return fail("failed", "journal_write_failed")
	}
	return out
}

func (h Home) handover(r *Record, p plan) Result {
	from, to := p.Destination, p.to()
	next := "fleet transport succeed --succession " + p.ID
	uncertain := func(reason string) Result {
		out := describe(r)
		out.Status, out.Reason, out.Next = "uncertain", reason, next
		return out
	}
	st, err := call(p.old, Request{Action: "status", Role: "reserve", Destination: from, Operation: r.Operation})
	if err != nil || !bound(st, "reserve", from, r.Operation) || st.Fence == nil || st.Fence.Successor != to {
		h.note(r, "reserve", "status", "unconfirmed")
		return uncertain("fence_unconfirmed")
	}
	if st.Phase != PhaseAbsent && (st.RequestID != r.RequestID || st.Digest != r.Digest) {
		r.State = StateConflict
		h.note(r, "reserve", "status", "foreign")
		return describe(r)
	}
	if st.Phase != PhaseAbsent && regresses(r, st.Phase) {
		h.diverge(r, "reserve", "status", st.Phase)
		return describe(r)
	}
	h.note(r, "reserve", "status", st.Phase)
	settled := func(state string) {
		r.Executor = &Handover{Succession: p.ID, Generation: to.Generation, State: state, At: h.now()}
		h.note(r, "successor", "handover", state)
	}
	switch {
	case st.Phase == PhaseAbsent && ambiguous(r.State):
		r.State = StateLost // the executor never held it: never resend
		return describe(r)
	case st.Phase == PhaseAbsent:
		r.State = StateConflict // the old executor lost it: it may have run
		settled(HandoverQuarantined)
		return describe(r)
	}
	if ambiguous(r.State) {
		r.State = StateSent
	}
	apply(r, st.Phase)
	switch {
	case terminal(st.Phase):
		return describe(r) // ended on the old executor: nothing to move
	case st.Phase != PhaseSubmitted:
		r.State = StateConflict // taken before the fence: the effect is uncertain
		settled(HandoverQuarantined)
		return describe(r)
	case r.RevokedAt != nil:
		r.Cancel = CancelConfirmed // fenced before it started: it can never start
		settled(HandoverWithheld)
		return describe(r)
	}
	hv, err := call(p.old, Request{Action: "handover", Role: "reserve", Destination: from, Operation: r.Operation, Successor: &to, Succession: p.ID})
	if err != nil || !r.matchesAt(hv, "reserve", from) || hv.Phase != PhaseSubmitted || hv.Fence == nil || hv.Fence.Successor != to {
		h.note(r, "reserve", "handover", "unconfirmed")
		return uncertain("handover_unconfirmed")
	}
	payload, digest, err := Canonical(hv.Payload)
	if err != nil || digest != r.Digest {
		h.note(r, "reserve", "handover", "digest_mismatch")
		return uncertain("handover_unconfirmed")
	}
	// Read before writing: the successor is only asked to accept what it
	// provably does not hold yet, so a lost reply is never resubmitted blindly.
	read := func() (Response, bool) {
		cur, err := call(p.next, Request{Action: "status", Role: "reserve", Destination: to, Operation: r.Operation})
		ok := err == nil && r.matchesAt(cur, "reserve", to)
		if !ok {
			h.note(r, "successor", "status", "unconfirmed")
		}
		return cur, ok
	}
	cur, ok := read()
	if !ok {
		return uncertain("successor_unreachable")
	}
	if cur.Phase == PhaseAbsent {
		sub, err := call(p.next, Request{Action: "submit", Role: "reserve", Destination: to, Operation: r.Operation,
			RequestID: r.RequestID, Digest: r.Digest, Payload: payload})
		if err == nil && sub.Status == "rejected" && sub.Role == "reserve" && sub.Destination != nil && *sub.Destination == to {
			r.State = StateConflict
			h.note(r, "successor", "submit", "rejected")
			settled(HandoverQuarantined)
			out := describe(r)
			out.Reason = "successor_conflict"
			return out
		}
		if err == nil && r.matchesAt(sub, "reserve", to) && sub.Phase != PhaseAbsent {
			cur = sub
		} else {
			h.note(r, "successor", "submit", "unconfirmed")
			if cur, ok = read(); !ok || cur.Phase == PhaseAbsent {
				return uncertain("handover_unconfirmed")
			}
		}
	}
	if regresses(r, cur.Phase) {
		h.diverge(r, "successor", "status", cur.Phase)
		return describe(r)
	}
	apply(r, cur.Phase)
	r.Authority = "successor"
	settled(HandoverTransferred)
	h.note(r, "successor", "submit", cur.Phase)
	out := describe(r)
	if out.Status == "ok" {
		out.Reason = "handed_over"
	}
	return out
}

// Handover states of a record after a succession.
const (
	HandoverTransferred = "transferred" // the successor holds it and is its authority
	HandoverWithheld    = "withheld"    // revoked and fenced before it started
	HandoverQuarantined = "quarantined" // started, lost or refused: effect uncertain
)

// Handover is what a succession decided for one record.
type Handover struct {
	Succession string    `json:"succession"`
	Generation int       `json:"generation"`
	State      string    `json:"state"`
	At         time.Time `json:"at"`
}

// executing names the queue that currently executes r.
func (r *Record) executing() Identity {
	if r.Executor != nil && r.Executor.State == HandoverTransferred {
		return Identity{Name: r.Destination.Name, Generation: r.Executor.Generation}
	}
	return r.Destination
}

// frozen records are never read from a queue again.
func frozen(r *Record) bool {
	return r.Authority == "spare" || (r.Executor != nil && r.Executor.State != HandoverTransferred)
}

func (r *Record) matchesAt(resp Response, role string, id Identity) bool {
	if !bound(resp, role, id, r.Operation) {
		return false
	}
	return resp.Phase == PhaseAbsent || (resp.Digest == r.Digest && resp.RequestID == r.RequestID)
}

// authority resolves the adapter, wire role and identity of r's authority.
func (h Home) authority(r *Record) (Adapter, string, Identity, string) {
	if r.Authority == "successor" {
		id := r.executing()
		a, why := h.executorAt(id)
		return a, "reserve", id, why
	}
	ep, why := h.endpoint(r.Destination)
	if why != "" {
		return Adapter{}, "", Identity{}, why
	}
	return r.adapter(ep), r.Authority, r.Destination, ""
}

// successionPlans fences every succession policy allows now, once per pass.
// A configuration error blocks; an unconfirmed fence only skips its plan.
func (h Home) successionPlans() (map[Identity]plan, map[Identity]Result) {
	plans, waits := map[Identity]plan{}, map[Identity]Result{}
	p, err := h.policyFile()
	if err != nil {
		return plans, waits
	}
	for _, s := range p.Successions {
		if _, why := h.authorised(s.ID); why != "" {
			continue
		}
		pl, res := h.ensureFence(s)
		if res.Status == "ok" {
			plans[s.Destination] = pl
		} else {
			waits[s.Destination] = res
		}
	}
	return plans, waits
}

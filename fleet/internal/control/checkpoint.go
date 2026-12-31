package control

import (
	"bytes"
	"encoding/json"
	"errors"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"fleet/internal/store"
)

// A checkpoint is an independent, sealed copy of the management document in
// a private SQLite file chosen by the operator. Restoring one never produces
// an active base directly. It writes a quarantine that every engine refuses
// to open until an explicit release proves the recorded grants and leases
// have ended. Nothing restored is resumed without an operator action.
const (
	ckptFormat      = "fleet-checkpoint"
	ckptQuarantined = "fleet-checkpoint-quarantine"
	ckptReason      = "checkpoint_restored"
	ckptListLimit   = 50
)

type ckptHeader struct {
	Format    string    `json:"format"`
	Version   int       `json:"version"`
	Sequence  uint64    `json:"sequence"`
	Parent    string    `json:"parent,omitempty"`
	SavedAt   time.Time `json:"savedAt"`
	Manager   string    `json:"manager,omitempty"`
	Pair      string    `json:"pair,omitempty"`
	Site      string    `json:"site"`
	Simulated bool      `json:"simulated"`
	Revision  uint64    `json:"revision"`
	Epoch     uint64    `json:"epoch"`
	Digest    string    `json:"digest"`
	Size      int       `json:"size"`
}

// The claim is outside the seal. It records the single restore allowed from
// this file and closes the file to further saves.
type ckptClaim struct {
	ID   string    `json:"id"`
	At   time.Time `json:"at"`
	Seal string    `json:"seal"`
}
type ckptFile struct {
	Header ckptHeader      `json:"header"`
	Seal   string          `json:"seal"`
	Claim  *ckptClaim      `json:"claim,omitempty"`
	State  json.RawMessage `json:"state"`
}

// The quarantine has no top-level version or mirror, so decode, replica
// imports and older binaries all reject it as invalid state.
type ckptQuarantine struct {
	Format     string          `json:"format"`
	ID         string          `json:"id"`
	RestoredAt time.Time       `json:"restoredAt"`
	Seal       string          `json:"seal"`
	Header     ckptHeader      `json:"header"`
	State      json.RawMessage `json:"state"`
}

// Checkpoint runs save, verify, restore or release with the checkpoint file
// at path. On a refused release the report lists the blockers with ErrBusy.
func (e *Engine) Checkpoint(action, path string) (any, error) {
	if !slices.Contains([]string{"save", "verify", "restore", "release"}, action) {
		return nil, ErrInput
	}
	if err := e.ckptApproved(path); err != nil {
		return nil, err
	}
	switch action {
	case "save":
		return e.ckptSave(path)
	case "verify":
		return e.ckptVerify(path)
	case "restore":
		return e.ckptRestore(path)
	case "release":
		return e.ckptRelease(path)
	}
	return nil, ErrInput
}

// An approved copy lives in an existing private directory prepared by the
// operator, outside the state tree of this engine. Fleet never creates it.
func (e *Engine) ckptApproved(path string) error {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path || filepath.Base(path) == "" {
		return store.ErrPath
	}
	root := filepath.Dir(filepath.Dir(e.Path))
	if path == e.Path || strings.HasPrefix(path, root+string(filepath.Separator)) || !filepath.IsAbs(e.Path) {
		return ErrInput
	}
	dir := filepath.Dir(path)
	fi, err := os.Lstat(dir)
	if errors.Is(err, fs.ErrNotExist) {
		return ErrMissing
	}
	if err != nil || !fi.IsDir() || fi.Mode().Perm() != 0o700 {
		return store.ErrUnsafe
	}
	if st, ok := fi.Sys().(*syscall.Stat_t); !ok || int(st.Uid) != os.Geteuid() {
		return store.ErrUnsafe
	}
	if real, err := filepath.EvalSymlinks(dir); err != nil || real != dir {
		return store.ErrUnsafe
	}
	return nil
}

// ckptEngine validates a stored state without the local policy, using the
// identity recorded in the sealed header.
func ckptEngine(h ckptHeader) *Engine {
	v := &Engine{Simulated: h.Simulated}
	if h.Manager != "" {
		v.Policy.Manager = &Manager{ID: h.Manager}
	}
	if h.Pair != "" {
		v.Policy.Replica = &Replica{ID: h.Pair, Site: "reserve"}
	}
	return v
}

func ckptParse(b []byte) (*ckptFile, *State, error) {
	var f ckptFile
	if strict(b, &f) != nil || f.Header.Format != ckptFormat {
		return nil, nil, ErrState
	}
	h := f.Header
	if h.Version > 1 {
		return nil, nil, store.ErrVersion
	}
	if h.Version != 1 || h.Sequence == 0 || hash(h) != f.Seal || textHash(string(f.State)) != h.Digest || len(f.State) != h.Size {
		return nil, nil, store.ErrCorrupt
	}
	if f.Claim != nil && (!idRE.MatchString(f.Claim.ID) || f.Claim.Seal != f.Seal) {
		return nil, nil, store.ErrCorrupt
	}
	s, err := ckptState(h, f.State)
	if err != nil {
		return nil, nil, err
	}
	return &f, s, nil
}

// Reject unknown or duplicate fields, alternative encodings and any header
// that disagrees with the document it seals.
func ckptState(h ckptHeader, raw []byte) (*State, error) {
	if !json.Valid(raw) {
		return nil, store.ErrCorrupt
	}
	s, err := ckptEngine(h).decode(raw)
	if err != nil {
		return nil, ErrState
	}
	canonical, err := json.Marshal(s)
	if err != nil || !bytes.Equal(canonical, raw) {
		return nil, ErrState
	}
	pair, revision := "", uint64(0)
	if s.Mirror != nil {
		pair, revision = s.Mirror.ID, s.Mirror.Revision
		if s.Mirror.Pending || s.Mirror.Transition != nil || s.Mirror.Site != "reserve" {
			return nil, ErrState
		}
	}
	if s.Leadership.ID != h.Manager || pair != h.Pair || revision != h.Revision || s.Leadership.Epoch != h.Epoch || s.Simulated != h.Simulated {
		return nil, store.ErrCorrupt
	}
	return s, nil
}

// ckptImage captures only committed, confirmed content. A source with an
// unconfirmed revision or a replacement in progress must settle first.
func (e *Engine) ckptImage(s *State) (string, []byte, error) {
	if s.Mirror == nil {
		b, err := json.Marshal(s)
		return "standalone", b, err
	}
	if s.Mirror.Transition != nil || s.Mirror.Pending {
		return "", nil, ErrBusy
	}
	site := "reserve"
	if e.source() {
		site = "source"
	} else if s.Mirror.Promoted {
		site = "promoted"
	}
	b, err := image(*s)
	return site, b, err
}

func ckptSameEvent(a, b Event) bool {
	return a.At.Equal(b.At) && a.Stage == b.Stage && a.Status == b.Status && a.Reason == b.Reason
}

// ckptSuccessor accepts next only as a continuation of prev. User operations,
// their history, inference intents and jobs are append-only; epochs and
// mirror revisions never decrease; promotion and pair replacement are one-way.
func ckptSuccessor(prev, next *State) error {
	if prev.Simulated != next.Simulated || prev.Leadership.ID != "" && prev.Leadership.ID != next.Leadership.ID || next.Leadership.Epoch < prev.Leadership.Epoch {
		return ErrConflict
	}
	switch p, n := prev.Mirror, next.Mirror; {
	case p == nil:
	case n == nil:
		return ErrConflict
	case p.ID != n.ID:
		if !p.Promoted {
			return ErrConflict
		}
	case n.Revision < p.Revision || p.Promoted && !n.Promoted:
		return ErrConflict
	case n.Revision == p.Revision && !p.Promoted && !n.Promoted:
		// Two different unpromoted documents at one revision are two writers.
		return ErrConflict
	}
	for id, o := range prev.Operations {
		n := next.Operations[id]
		// A checkpoint can catch a read-only probe before the daemon
		// finishes it. Only a later observation or retirement supersedes it.
		if n == nil && next.supersededProbe(o) {
			continue
		}
		if n == nil || n.Fingerprint != o.Fingerprint || !n.Created.Equal(o.Created) || n.Index < o.Index || len(n.Events) < len(o.Events) {
			return ErrConflict
		}
		for i := range o.Events {
			if !ckptSameEvent(o.Events[i], n.Events[i]) {
				return ErrConflict
			}
		}
		if terminal(o) && (n.Status != o.Status || n.Reason != o.Reason) {
			return ErrConflict
		}
	}
	for k, v := range prev.Inferences {
		if next.Inferences[k] != v {
			return ErrConflict
		}
	}
	for id, j := range prev.Jobs {
		n, ok := next.Jobs[id]
		if ok && j.Queue != nil {
			if n.Profile != j.Profile || n.Mode != "compute" {
				return ErrConflict
			}
			switch {
			case n.Queue != nil:
				if !n.Queue.same(*j.Queue) || n.Intent != j.Intent || !n.Updated.Equal(j.Updated) {
					return ErrConflict
				}
			case n.Name == "":
				if n.Status != "blocked" || n.Intent != j.Intent {
					return ErrConflict
				}
			case len(j.Queue.ProjectGrants) > 0:
				if !slices.Contains(j.Queue.ProjectGrants, projectGrant(n)) || n.ReceiptID == "" || n.Authority != "" {
					return ErrConflict
				}
			case n.Intent != cloudIntent(j.Profile, n.Name, []string{firstTask}):
				return ErrConflict
			}
			continue
		}
		if !ok || n.Intent != j.Intent || n.JobIdentity != j.JobIdentity || !j.active() && n.Status != j.Status {
			return ErrConflict
		}
	}
	return nil
}

func (e *Engine) ckptSave(path string) (any, error) {
	raw, err := store.Read(e.Path)
	if err != nil {
		return nil, err
	}
	if raw == nil {
		return nil, ErrMissing
	}
	s, err := e.decode(raw)
	if err != nil {
		return nil, err
	}
	site, data, err := e.ckptImage(s)
	if err != nil {
		return nil, err
	}
	next, err := ckptEngine(ckptHeader{Simulated: s.Simulated, Manager: s.Leadership.ID, Pair: ckptPair(s)}).decode(data)
	if err != nil {
		return nil, ErrState
	}
	h := ckptHeader{Format: ckptFormat, Version: 1, Sequence: 1, SavedAt: e.now(), Manager: s.Leadership.ID, Pair: ckptPair(s), Site: site,
		Simulated: s.Simulated, Epoch: s.Leadership.Epoch, Digest: textHash(string(data)), Size: len(data)}
	if s.Mirror != nil {
		h.Revision = s.Mirror.Revision
	}
	var out ckptFile
	changed := true
	err = store.Update(path, func(cur []byte) ([]byte, error) {
		if cur != nil {
			// Never replace a document this code cannot fully verify.
			old, prev, err := ckptParse(cur)
			if err != nil {
				return nil, err
			}
			if old.Claim != nil {
				return nil, ErrConflict
			}
			if old.Header.Digest == h.Digest && old.Header.Manager == h.Manager && old.Header.Pair == h.Pair {
				out, changed = *old, false
				return cur, nil
			}
			if err := ckptSuccessor(prev, next); err != nil {
				return nil, err
			}
			h.Sequence = old.Header.Sequence + 1
			h.Parent = old.Seal
		}
		out = ckptFile{Header: h, Seal: hash(h), State: data}
		return json.Marshal(out)
	})
	if err != nil {
		return nil, err
	}
	res := ckptSummary(&out, next)
	res["saved"] = changed
	return res, nil
}

func ckptPair(s *State) string {
	if s.Mirror == nil {
		return ""
	}
	return s.Mirror.ID
}

// ckptCompatible reports whether this engine may take over the copy. The
// lost pair is never reused, and only a local manager can hold the result.
func (e *Engine) ckptCompatible(h ckptHeader) error {
	if h.Simulated != e.Simulated || e.remoteManager() || e.Policy.Protection != nil {
		return ErrPolicy
	}
	if h.Manager != "" && (e.Policy.Manager == nil || e.Policy.Manager.ID != h.Manager) {
		return ErrPolicy
	}
	if r := e.Policy.Replica; r != nil && (r.Site != "source" || r.Replaces != "" || r.ID == h.Pair) {
		return ErrPolicy
	}
	return nil
}

func ckptParseQuarantine(b []byte) (*ckptQuarantine, *State, error) {
	var q ckptQuarantine
	if strict(b, &q) != nil || q.Format != ckptQuarantined || !idRE.MatchString(q.ID) {
		return nil, nil, ErrConflict
	}
	if hash(q.Header) != q.Seal || textHash(string(q.State)) != q.Header.Digest {
		return nil, nil, store.ErrCorrupt
	}
	s, err := ckptState(q.Header, q.State)
	if err != nil {
		return nil, nil, err
	}
	return &q, s, nil
}

// ckptBase describes the local base without ever writing to it.
func (e *Engine) ckptBase(seal string) map[string]any {
	res := map[string]any{"base": "absent"}
	b, err := store.Read(e.Path)
	switch {
	case err != nil:
		res["base"] = "unreadable"
	case b == nil:
	default:
		if q, _, err := ckptParseQuarantine(b); err == nil {
			res["base"] = "quarantine"
			res["quarantine"] = q.ID
			res["boundToCopy"] = q.Seal == seal
		} else if _, err := e.decode(b); err == nil {
			res["base"] = "active"
		} else {
			res["base"] = "unreadable"
		}
	}
	return res
}

func (e *Engine) ckptVerify(path string) (any, error) {
	b, err := store.Read(path)
	if err != nil {
		return nil, err
	}
	if b == nil {
		return nil, ErrMissing
	}
	f, s, err := ckptParse(b)
	if err != nil {
		return nil, err
	}
	res := ckptSummary(f, s)
	maps.Copy(res, e.ckptBase(f.Seal))
	res["compatible"] = e.ckptCompatible(f.Header) == nil
	res["blockers"] = ckptLimit(ckptBlockers(f.Header, s, e.now()))
	return res, nil
}

// Restore writes a quarantine into an absent base, then claims the copy.
// Both steps are idempotent, so an uncertain commit is retried safely.
func (e *Engine) ckptRestore(path string) (any, error) {
	b, err := store.Read(path)
	if err != nil {
		return nil, err
	}
	if b == nil {
		return nil, ErrMissing
	}
	f, s, err := ckptParse(b)
	if err != nil {
		return nil, err
	}
	if err = e.ckptCompatible(f.Header); err != nil {
		return nil, err
	}
	if err = os.MkdirAll(filepath.Dir(filepath.Dir(e.Path)), 0o700); err != nil {
		return nil, err
	}
	var q ckptQuarantine
	replaced := false
	err = store.Update(e.Path, func(cur []byte) ([]byte, error) {
		fresh := ckptQuarantine{Format: ckptQuarantined, ID: NewID(), RestoredAt: e.now(), Seal: f.Seal, Header: f.Header, State: f.State}
		if cur == nil {
			// A claimed copy without our quarantine belongs to another restore.
			if f.Claim != nil {
				return nil, ErrConflict
			}
			q = fresh
			return json.Marshal(q)
		}
		// Never overwrite an active, foreign or unreadable base.
		old, prev, err := ckptParseQuarantine(cur)
		if err != nil {
			return nil, ErrConflict
		}
		if old.Seal == f.Seal {
			if f.Claim != nil && f.Claim.ID != old.ID {
				return nil, ErrConflict
			}
			q = *old
			return cur, nil
		}
		// Only a newer copy of the same lineage may replace the quarantine.
		if f.Claim != nil || ckptSuccessor(prev, s) != nil {
			return nil, ErrConflict
		}
		fresh.ID = old.ID
		q, replaced = fresh, true
		return json.Marshal(q)
	})
	if err != nil {
		return nil, err
	}
	err = store.Update(path, func(cur []byte) ([]byte, error) {
		c, _, err := ckptParse(cur)
		if err != nil {
			return nil, err
		}
		if c.Seal != q.Seal {
			return nil, ErrConflict
		}
		if c.Claim != nil {
			if c.Claim.ID != q.ID {
				return nil, ErrConflict
			}
			return cur, nil
		}
		c.Claim = &ckptClaim{ID: q.ID, At: e.now(), Seal: c.Seal}
		return json.Marshal(c)
	})
	if err != nil {
		return nil, err
	}
	res := ckptSummary(f, s)
	res["base"] = "quarantine"
	res["quarantine"] = q.ID
	res["replaced"] = replaced
	res["blockers"] = ckptLimit(ckptBlockers(f.Header, s, e.now()))
	return res, nil
}

// Release turns the quarantine into an ordinary base under the local
// policy. Every grant and lease recorded in the copy must already be over.
func (e *Engine) ckptRelease(path string) (any, error) {
	b, err := store.Read(path)
	if err != nil {
		return nil, err
	}
	if b == nil {
		return nil, ErrMissing
	}
	f, s, err := ckptParse(b)
	if err != nil {
		return nil, err
	}
	if err = e.ckptCompatible(f.Header); err != nil {
		return nil, err
	}
	if f.Claim == nil {
		return nil, ErrConflict
	}
	var blockers []string
	var released *State
	err = store.Update(e.Path, func(cur []byte) ([]byte, error) {
		if cur == nil {
			return nil, ErrMissing
		}
		q, qs, err := ckptParseQuarantine(cur)
		if err != nil {
			return nil, err
		}
		if q.Seal != f.Seal || q.ID != f.Claim.ID {
			return nil, ErrConflict
		}
		now := e.now()
		if blockers = ckptBlockers(q.Header, qs, now); len(blockers) > 0 {
			return nil, ErrBusy
		}
		e.ckptSanitize(qs, now)
		out, err := json.Marshal(qs)
		if err != nil {
			return nil, ErrState
		}
		if released, err = e.decode(out); err != nil {
			return nil, err
		}
		return out, nil
	})
	if errors.Is(err, ErrBusy) && len(blockers) > 0 {
		res := ckptSummary(f, s)
		res["base"] = "quarantine"
		res["blockers"] = ckptLimit(blockers)
		return res, ErrBusy
	}
	if err != nil {
		return nil, err
	}
	res := map[string]any{"base": "active", "released": true, "sequence": f.Header.Sequence, "digest": f.Header.Digest}
	res["attention"] = ckptLimit(ckptAttention(released))
	return res, nil
}

// ckptBlockers lists what must end before a restored base may run. Later
// grants or refreshes are unknown to the copy and need the manual check.
func ckptBlockers(h ckptHeader, s *State, now time.Time) []string {
	var out []string
	if now.Before(h.SavedAt) {
		out = append(out, "clock_before_checkpoint")
	}
	for _, k := range slices.Sorted(maps.Keys(s.Links)) {
		if l := s.Links[k]; l.Expires.After(now) {
			out = append(out, "grant_active:"+k+"@"+l.Expires.Format(time.RFC3339))
		}
	}
	for _, id := range slices.Sorted(maps.Keys(s.Operations)) {
		if o := s.Operations[id]; o.Status == "running" && o.Until.After(now) {
			out = append(out, "lease_active:"+id+"@"+o.Until.Format(time.RFC3339))
		}
	}
	return out
}

// ckptSanitize fences every writer and effect recorded in the copy. Deposited
// receipts are consumed exactly as a new manager would. No queued work, mesh
// edge or health probe remains eligible to run without an operator.
func (e *Engine) ckptSanitize(s *State, now time.Time) {
	s.Mirror = nil
	s.Owner = ""
	s.Leadership.Role = ""
	s.Leadership.Pulse = 0
	// Every lease has ended, so recoverQueue consumes receipts and never waits.
	e.recoverQueue(s, now)
	for id, j := range s.Jobs {
		if j.Queue != nil {
			j.stopWaiting(ckptReason, now)
			s.Jobs[id] = j
		}
	}
	for _, o := range s.Operations {
		o.Receipt = nil
		o.Ticket = ""
		switch {
		case o.Status == "running" || o.Status == "queued" && o.Pending != nil:
			if o.Pending != nil {
				o.set("uncertain", ckptReason, now)
			} else {
				o.set("blocked", ckptReason, now)
			}
		case o.Status == "queued":
			o.set("blocked", ckptReason, now)
		}
		if !terminal(o) {
			o.Until = time.Time{}
		}
	}
	for _, m := range s.Machines {
		if m.Phase != "cleanup_pending" {
			m.Phase = "quarantined"
			m.Reason = ckptReason
		}
	}
	// The recorded grants have expired. Forget them; never refresh them.
	s.Links = map[string]Link{}
	// Consuming a saved refusal above can finish a provision before any job.
	e.releaseReservations(s)
	s.Version = s.schemaVersion()
}

// ckptAttention lists what the operator must reconcile with the providers.
func ckptAttention(s *State) []string {
	var out []string
	for _, id := range slices.Sorted(maps.Keys(s.Migrations)) {
		if l := s.Migrations[id]; l.active() {
			out = append(out, "migration_"+l.State+":"+id+":"+l.Machine.Name)
		}
	}
	for _, id := range slices.Sorted(maps.Keys(s.Operations)) {
		o := s.Operations[id]
		switch {
		case o.Receipt != nil:
			out = append(out, "receipt:"+id)
		case o.Pending != nil && !terminal(o):
			out = append(out, "effect_unknown:"+id)
		case !terminal(o):
			out = append(out, o.Status+":"+id)
		}
	}
	for _, id := range slices.Sorted(maps.Keys(s.Jobs)) {
		if s.Jobs[id].Queue != nil {
			out = append(out, "job_queued:"+id)
		} else if s.Jobs[id].active() {
			out = append(out, "job_active:"+id)
		}
	}
	for _, k := range slices.Sorted(maps.Keys(s.Links)) {
		out = append(out, "grant:"+k)
	}
	for _, name := range slices.Sorted(maps.Keys(s.Machines)) {
		m := s.Machines[name]
		out = append(out, "machine:"+name+"."+strconv.Itoa(m.Generation)+":"+m.Phase)
	}
	return out
}

func ckptLimit(list []string) []string {
	if list == nil {
		return []string{}
	}
	if len(list) > ckptListLimit {
		return append(slices.Clone(list[:ckptListLimit]), "more:"+strconv.Itoa(len(list)-ckptListLimit))
	}
	return list
}

func ckptSummary(f *ckptFile, s *State) map[string]any {
	h := f.Header
	statuses := map[string]int{}
	for _, o := range s.Operations {
		statuses[o.Status]++
	}
	var grantsUntil time.Time
	for _, l := range s.Links {
		if l.Expires.After(grantsUntil) {
			grantsUntil = l.Expires
		}
	}
	res := map[string]any{
		"format": h.Format, "sequence": h.Sequence, "savedAt": h.SavedAt, "site": h.Site,
		"manager": h.Manager, "pair": h.Pair, "revision": h.Revision, "epoch": h.Epoch,
		"simulated": h.Simulated, "digest": h.Digest, "seal": f.Seal, "claimed": f.Claim != nil,
		"operations": statuses, "machines": len(s.Machines), "grants": len(s.Links), "jobs": len(s.Jobs),
		"attention": ckptLimit(ckptAttention(s)),
	}
	if !grantsUntil.IsZero() {
		res["grantsUntil"] = grantsUntil
	}
	return res
}

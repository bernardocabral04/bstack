package control

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"time"

	"fleet/internal/store"
)

// Replica is opt-in. Unlike manager-io, this channel replicates the complete
// private management document. Both endpoints must trust each other as writers.
type Replica struct {
	Replaces string `json:"replaces,omitempty"`
	ID       string `json:"id"`
	Site     string `json:"site"`
	Path     string `json:"path,omitempty"`
	SHA      string `json:"sha256,omitempty"`
}

func (r Replica) valid(m *Manager) bool {
	if m == nil || m.Path != "" || !nameRE.MatchString(r.ID) {
		return false
	}
	if r.Replaces != "" && (r.Site != "source" || r.ID == r.Replaces || !nameRE.MatchString(r.Replaces)) {
		return false
	}
	switch r.Site {
	case "source":
		return journalHash.MatchString(r.SHA) && pinned(Driver{Path: r.Path, SHA: r.SHA})
	case "reserve":
		return r.Path == "" && r.SHA == ""
	}
	return false
}
func (e *Engine) source() bool { return e.Policy.Replica != nil && e.Policy.Replica.Site == "source" }
func sameReplicaConfig(a, b *Engine) bool {
	p, q := a.Policy.Protection, b.Policy.Protection
	if p != q && (p == nil || q == nil || *p != *q) {
		return false
	}
	x, y := a.Policy.Replica, b.Policy.Replica
	return x == y || x != nil && y != nil && *x == *y
}

// Pending is a durable outbox on the source. It is never transmitted. A
// promoted reserve permanently rejects all imports, even after a clean stop.
type mirror struct {
	Transition *transition `json:"transition,omitempty"`
	ID         string      `json:"id"`
	Site       string      `json:"site"`
	Revision   uint64      `json:"revision"`
	Parent     string      `json:"parent,omitempty"`
	Pending    bool        `json:"pending,omitempty"`
	Promoted   bool        `json:"promoted,omitempty"`
}

func sameMirror(a, b *State) bool {
	return a.Mirror == nil && b.Mirror == nil || a.Mirror != nil && b.Mirror != nil && a.Mirror.Revision == b.Mirror.Revision && a.Mirror.ID == b.Mirror.ID
}
func image(s State) ([]byte, error) {
	m := *s.Mirror
	m.Site = "reserve"
	m.Pending = false
	m.Transition = nil
	s.Mirror = &m
	return json.Marshal(s)
}

type copyRequest struct {
	Manager string          `json:"manager"`
	ID      string          `json:"id"`
	Seconds int             `json:"failoverSeconds"`
	Data    json.RawMessage `json:"data,omitempty"`
}
type copyAck struct {
	Manager  string `json:"manager"`
	ID       string `json:"id"`
	Revision uint64 `json:"revision"`
	Digest   string `json:"digest"`
	Promoted bool   `json:"promoted"`
}

// Only the receiver chooses the database. A missing file accepts only the
// initial quiescent snapshot, never a later revision offered as a fresh seed.
func (e *Engine) receive(q copyRequest) (copyAck, error) {
	r, m := e.Policy.Replica, e.Policy.Manager
	var ack copyAck
	if gone, err := e.replaced(q); err != nil {
		return ack, err
	} else if gone {
		if q.Data != nil {
			return ack, ErrConflict
		}
		return copyAck{Manager: q.Manager, ID: q.ID, Promoted: true}, nil
	}
	if r == nil || r.Site != "reserve" || m == nil || q.Manager != m.ID || q.ID != r.ID || q.Seconds != m.FailoverSeconds {
		return ack, ErrPolicy
	}
	ack.Manager, ack.ID = m.ID, r.ID
	head := func(b []byte) error {
		if len(b) == 0 {
			return nil
		}
		s, err := e.decode(b)
		if err != nil || s.Mirror == nil {
			return ErrState
		}
		ack.Revision, ack.Promoted, ack.Digest = s.Mirror.Revision, s.Mirror.Promoted, textHash(string(b))
		return nil
	}
	if q.Data == nil {
		b, err := store.Read(e.Path)
		if err != nil {
			return ack, err
		}
		err = head(b)
		return ack, err
	}
	if len(q.Data) > store.MaxSize {
		return ack, ErrInput
	}
	next, err := e.decode(q.Data)
	if err != nil || next.Mirror == nil || next.Mirror.Promoted || next.Mirror.Transition != nil {
		return ack, ErrInput
	}
	// Reject unknown/duplicate fields, alternative encodings and schema drift.
	canonical, err := json.Marshal(next)
	if err != nil || !bytes.Equal(q.Data, canonical) {
		return ack, ErrInput
	}
	if err = os.MkdirAll(filepath.Dir(filepath.Dir(e.Path)), 0700); err != nil {
		return ack, err
	}
	err = store.Update(e.Path, func(b []byte) ([]byte, error) {
		if err := head(b); err != nil {
			return nil, err
		}
		if ack.Promoted {
			return nil, ErrConflict
		}
		if bytes.Equal(b, q.Data) {
			return b, nil
		}
		if next.Mirror.Revision != ack.Revision+1 || next.Mirror.Parent != ack.Digest {
			return nil, ErrConflict
		}
		if len(b) == 0 {
			if next.Owner != "" {
				return nil, ErrBusy
			}
			for _, op := range next.Operations {
				if op.Status == "running" {
					return nil, ErrBusy
				}
			}
		}
		ack.Digest = textHash(string(q.Data))
		ack.Revision = next.Mirror.Revision
		return q.Data, nil
	})
	return ack, err
}

func ReplicaIO(in io.Reader, out io.Writer) error {
	const limit = store.MaxSize + 1024
	b, err := io.ReadAll(io.LimitReader(in, limit+1))
	var q copyRequest
	if err != nil || len(b) > limit || strict(b, &q) != nil {
		return ErrInput
	}
	e, err := Home(false)
	if err != nil {
		return err
	}
	ack, err := e.receive(q)
	if err != nil {
		return err
	}
	return json.NewEncoder(out).Encode(ack)
}

func (e *Engine) exchangeCopy(data []byte) (copyAck, error) {
	var ack copyAck
	r, m := e.Policy.Replica, e.Policy.Manager
	if !e.source() || !r.valid(m) {
		return ack, ErrPolicy
	}
	q := copyRequest{m.ID, r.ID, m.FailoverSeconds, data}
	b, err := json.Marshal(q)
	if err != nil {
		return ack, ErrState
	}
	ctx, cancel := context.WithTimeout(context.Background(), min(25*time.Second, time.Duration(m.FailoverSeconds)*time.Second))
	defer cancel()
	cmd := exec.CommandContext(ctx, r.Path)
	cmd.Dir = filepath.Dir(r.Path)
	cmd.Env = []string{"HOME=" + os.Getenv("HOME"), "PATH=/usr/bin:/bin", "LANG=C.UTF-8"}
	cmd.WaitDelay = time.Second
	cmd.Stdin = bytes.NewReader(b)
	var out limited
	cmd.Stdout = &out
	if cmd.Run() != nil || strict(out.buf.Bytes(), &ack) != nil || ack.Manager != m.ID || ack.ID != r.ID {
		return ack, store.ErrUncertain
	}
	if ack.Promoted {
		return ack, ErrConflict
	}
	return ack, nil
}

func (e *Engine) checkHead(s *State) error {
	ack, err := e.exchangeCopy(nil)
	if err != nil {
		return err
	}
	b, err := image(*s)
	if err != nil || ack.Revision != s.Mirror.Revision || ack.Digest != textHash(string(b)) {
		return ErrConflict
	}
	return nil
}

// A pulse may be publishing while a reader compares the two heads.
// Wait for a stable pair, but never serve a stale cache on disconnection.
func (e *Engine) readSource() (*State, error) {
	deadline := time.Now().Add(min(25*time.Second, time.Duration(e.Policy.Manager.FailoverSeconds)*time.Second))
	for {
		b, err := store.Read(e.Path)
		if err != nil {
			return nil, err
		}
		s, err := e.decode(b)
		if err != nil {
			return nil, err
		}
		if s.Mirror == nil {
			return nil, ErrMissing
		}
		if !s.Mirror.Pending {
			err = e.checkHead(s)
			if err == nil {
				return s, nil
			}
			if err != ErrConflict {
				return nil, err
			}
			latest, readErr := store.Read(e.Path)
			if readErr != nil {
				return nil, readErr
			}
			if bytes.Equal(b, latest) {
				return nil, ErrConflict
			}
		}
		if time.Now().After(deadline) {
			return nil, store.ErrUncertain
		}
		time.Sleep(50 * time.Millisecond)
	}
}

var errPublishing = errors.New("replication_pending")

// Stage locally, publish outside SQLite, then clear the exact staged marker.
// No caller may dispatch an adapter or acknowledge a mutation before both
// commits. On a lost response only replica sync may resend the same bytes.
func (e *Engine) replicate(mutate func([]byte) ([]byte, error)) error {
	var staged *State
	deadline := time.Now().Add(min(25*time.Second, time.Duration(e.Policy.Manager.FailoverSeconds)*time.Second))
	for {
		err := store.Update(e.Path, func(b []byte) ([]byte, error) {
			prev, err := e.decode(b)
			if err != nil {
				return nil, err
			}
			if prev.Mirror != nil && prev.Mirror.Pending {
				return nil, errPublishing
			}
			next, err := mutate(b)
			if err != nil {
				return nil, err
			}
			s, err := e.decode(next)
			if err != nil {
				return nil, err
			}
			if prev.Mirror != nil && bytes.Equal(next, b) {
				return b, nil
			}
			meta := &mirror{ID: e.Policy.Replica.ID, Site: "source", Revision: 1, Pending: true}
			if prev.Mirror != nil {
				prior, err := image(*prev)
				if err != nil || prev.Mirror.Revision == ^uint64(0) {
					return nil, ErrState
				}
				meta.Revision = prev.Mirror.Revision + 1
				meta.Parent = textHash(string(prior))
			}
			// Pre-replication binaries must refuse to open either copy.
			s.Mirror = meta
			s.Version = s.schemaVersion()
			staged = s
			return json.Marshal(s)
		})
		if err == errPublishing {
			if time.Now().After(deadline) {
				return store.ErrUncertain
			}
			time.Sleep(50 * time.Millisecond)
			continue
		}
		if err != nil || staged == nil {
			return err
		}
		return e.publish(staged)
	}
}
func (e *Engine) publish(s *State) error {
	data, err := image(*s)
	if err != nil {
		return err
	}
	ack, err := e.exchangeCopy(data)
	digest := textHash(string(data))
	if err != nil || ack.Revision != s.Mirror.Revision || ack.Digest != digest {
		return store.ErrUncertain
	}
	err = store.Update(e.Path, func(b []byte) ([]byte, error) {
		cur, err := e.decode(b)
		if err != nil || !sameMirror(s, cur) {
			return nil, ErrConflict
		}
		snap, err := image(*cur)
		if err != nil || !bytes.Equal(snap, data) {
			return nil, ErrConflict
		}
		cur.Mirror.Pending = false
		return json.Marshal(cur)
	})
	if err != nil {
		return store.ErrUncertain
	}
	return nil
}

// rebuild changes the promoted store in place. A stale writer for the old
// pair can no longer decode it, even if it retained the previous policy.
// The only state allowed between the two commits is a pending revision 1.
// After an ambiguous send, sync can therefore only publish the same bytes.
func (e *Engine) rebuild() error {
	r := e.Policy.Replica
	if !e.source() || r.Replaces == "" || !r.valid(e.Policy.Manager) {
		return ErrPolicy
	}
	prior := *e
	prior.Policy.Replica = &Replica{Site: "reserve", ID: r.Replaces}
	quiescent := func(b []byte) (*State, error) {
		s, err := prior.decode(b)
		if err != nil {
			return nil, err
		}
		if s.Mirror == nil || !s.Mirror.Promoted || s.Leadership.Epoch == 0 {
			return nil, ErrConflict
		}
		if t := s.Mirror.Transition; t != nil && (e.Policy.Protection == nil || t.Plan != e.protectionID() || t.Stage != "sync") {
			return nil, ErrConflict
		}
		if s.Owner != "" {
			return nil, ErrBusy
		}
		for _, op := range s.Operations {
			if op.Status == "running" {
				return nil, ErrBusy
			}
		}
		return s, nil
	}
	b, err := store.Read(e.Path)
	if err != nil {
		return err
	}
	if _, err = quiescent(b); err != nil {
		return err
	}
	ack, err := e.exchangeCopy(nil)
	if err != nil {
		return err
	}
	if ack.Revision != 0 || ack.Digest != "" {
		return ErrConflict
	}
	var staged *State
	err = store.Update(e.Path, func(current []byte) ([]byte, error) {
		if !bytes.Equal(b, current) {
			return nil, ErrConflict
		}
		s, err := quiescent(current)
		if err != nil {
			return nil, err
		}
		t := s.Mirror.Transition
		if t != nil {
			t.Stage = "activate"
		}
		s.Mirror = &mirror{ID: r.ID, Site: "source", Revision: 1, Pending: true, Transition: t}
		staged = s
		return json.Marshal(s)
	})
	if err != nil {
		return err
	}
	return e.publish(staged)
}

func (e *Engine) ReplicaCommand(action string) (any, error) {
	r := e.Policy.Replica
	if r == nil || e.Policy.Manager == nil {
		return nil, ErrPolicy
	}
	switch action {
	case "health":
		return e.replicaHealth()
	case "rebuild":
		if err := e.rebuild(); err != nil {
			return nil, err
		}
	case "seed":
		if !e.source() || r.Replaces != "" {
			return nil, ErrPolicy
		}
		ack, err := e.exchangeCopy(nil)
		if err != nil {
			return nil, err
		}
		if ack.Revision != 0 || ack.Digest != "" {
			return nil, ErrConflict
		}
		if err = e.commit(func(*State) error { return nil }, true, false); err != nil {
			return nil, err
		}
	case "sync":
		if !e.source() {
			return nil, ErrPolicy
		}
		b, err := store.Read(e.Path)
		if err != nil {
			return nil, err
		}
		s, err := e.decode(b)
		if err != nil {
			return nil, err
		}
		if s.Mirror == nil {
			return nil, ErrMissing
		}
		if s.Mirror.Pending {
			if err = e.publish(s); err != nil {
				return nil, err
			}
		}
	case "status":
	default:
		return nil, ErrInput
	}
	s, err := e.Read()
	if err != nil {
		return nil, err
	}
	res := map[string]any{"manager": s.Leadership.ID, "id": r.ID, "site": r.Site, "revision": s.Mirror.Revision, "promoted": s.Mirror.Promoted, "epoch": s.Leadership.Epoch}
	if !e.source() && !s.Mirror.Promoted {
		b, err := image(*s)
		if err != nil {
			return nil, err
		}
		res["digest"] = textHash(string(b))
	}
	if t := s.Mirror.Transition; t != nil {
		res["replacementStage"] = t.Stage
		res["awaitingEvidence"] = t.Request != ""
	}
	return res, nil
}

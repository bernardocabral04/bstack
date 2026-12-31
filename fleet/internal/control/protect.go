package control

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"time"

	"fleet/internal/store"
)

// Protection preauthorizes one replacement. The provider and replication
// transport are separate executables. Neither is chosen by a remote reply.
type Protection struct {
	Target string  `json:"target"`
	Path   string  `json:"path"`
	SHA    string  `json:"sha256"`
	Next   Replica `json:"next"`
}

func (p Protection) valid(r *Replica, m *Manager) bool {
	return r != nil && r.Site == "reserve" && p.Next.Replaces == r.ID && p.Next.valid(m) &&
		nameRE.MatchString(p.Target) && journalHash.MatchString(p.SHA) && pinned(Driver{Path: p.Path, SHA: p.SHA})
}

// Local only. Never copy provider state or the authorization to the next peer.
type transition struct {
	Plan    string `json:"plan"`
	Stage   string `json:"stage"`
	Request string `json:"request,omitempty"`
	Boot    string `json:"boot,omitempty"`
}

func (e *Engine) protectionID() string { return hash([]any{e.Policy.Manager, e.Policy.Protection}) }

// The durable role change and the new local outbox are one SQLite commit.
// Keep the operator's policy file immutable across crashes and restarts.
func (e *Engine) selectPair() error {
	p := e.Policy.Protection
	if p == nil {
		return nil
	}
	b, err := store.Read(e.Path)
	if err != nil || len(b) == 0 {
		return err
	}
	var h struct {
		Mirror *mirror `json:"mirror"`
	}
	if json.Unmarshal(b, &h) != nil {
		return ErrState
	}
	e.selectRecordedPair(h.Mirror)
	return nil
}

// Callers already holding the store lock must use their current snapshot
// instead of opening a nested SQLite read to resolve the effective pair.
func (e *Engine) selectRecordedPair(m *mirror) {
	if p := e.Policy.Protection; p != nil && m != nil && m.ID == p.Next.ID {
		e.Policy.Replica = &p.Next
	}
}

// Transfer the observed grant into a fenced, ownerless snapshot. Consume
// existing receipts, but do not dispatch work while there is only one copy.
func (e *Engine) prepareProtection(s *State) error {
	if s.Mirror == nil || !s.Mirror.Promoted || e.source() {
		return ErrPolicy
	}
	e.recoverQueue(s, e.now())
	for _, op := range s.Operations {
		if op.Status == "running" {
			return ErrBusy
		}
	}
	s.Owner = ""
	s.Leadership.Role = ""
	s.Mirror.Transition = &transition{Plan: e.protectionID(), Stage: "create"}
	return nil
}

type provisionRequest struct {
	Version int    `json:"version"`
	Action  string `json:"action"`
	Stage   string `json:"stage"`
	Request string `json:"requestId"`
	Target  string `json:"target"`
	Manager string `json:"manager"`
	Pair    string `json:"pair"`
	Seconds int    `json:"failoverSeconds"`
	Epoch   uint64 `json:"epoch"`
	Boot    string `json:"bootId,omitempty"`
	Digest  string `json:"digest,omitempty"`
}
type provisionReply struct {
	Version  int    `json:"version"`
	Status   string `json:"status"`
	Stage    string `json:"stage"`
	Request  string `json:"requestId"`
	Manager  string `json:"manager"`
	Pair     string `json:"pair"`
	Boot     string `json:"bootId"`
	Digest   string `json:"digest,omitempty"`
	Watching bool   `json:"watching,omitempty"`
}

func (e *Engine) provision(ctx context.Context, q provisionRequest) (string, error) {
	p := e.Policy.Protection
	if _, err := e.currentManager(); err != nil || !pinned(Driver{Path: p.Path, SHA: p.SHA}) {
		return "", ErrPolicy
	}
	if err := ctx.Err(); err != nil {
		return "", err
	}
	call, cancel := context.WithTimeout(ctx, 5*time.Minute)
	defer cancel()
	raw, err := json.Marshal(q)
	if err != nil {
		return "", ErrInput
	}
	cmd := exec.CommandContext(call, p.Path)
	cmd.Env = []string{"HOME=" + os.Getenv("HOME"), "PATH=/usr/bin:/bin", "LANG=C.UTF-8"}
	cmd.Stdin = bytes.NewReader(raw)
	cmd.WaitDelay = time.Second
	var out limited
	cmd.Stdout = &out
	var ack provisionReply
	if cmd.Run() != nil || strict(out.buf.Bytes(), &ack) != nil || ack.Version != 1 || ack.Status != "ok" ||
		ack.Request != q.Request || ack.Stage != q.Stage || ack.Manager != q.Manager || ack.Pair != q.Pair ||
		!journalHash.MatchString(ack.Boot) || (q.Boot != "" && q.Boot != ack.Boot) ||
		ack.Digest != q.Digest || ack.Watching != (q.Stage == "activate") {
		return "", store.ErrUncertain
	}
	return ack.Boot, nil
}

// Compare the whole local snapshot, including the intent. A second process
// can look up an intent but can never issue the same mutation twice.
func (e *Engine) changeTransition(before []byte, s *State, next *transition) error {
	return store.Update(e.Path, func(b []byte) ([]byte, error) {
		if !bytes.Equal(b, before) {
			return nil, ErrConflict
		}
		s.Mirror.Transition = next
		return json.Marshal(s)
	})
}

func (e *Engine) protectStep(ctx context.Context) error {
	raw, err := store.Read(e.Path)
	if err != nil {
		return err
	}
	s, err := e.decode(raw)
	if err != nil {
		return err
	}
	p := e.Policy.Protection
	if p == nil || s.Mirror == nil || s.Mirror.Transition == nil || s.Owner != "" {
		return ErrConflict
	}
	t := *s.Mirror.Transition
	if t.Plan != e.protectionID() {
		return ErrPolicy
	}
	if !e.source() && !s.Mirror.Promoted {
		return ErrConflict
	}
	if t.Stage == "sync" {
		if e.source() || !s.Mirror.Promoted {
			return ErrConflict
		}
		next := *e
		next.Policy.Replica = &p.Next
		return next.rebuild()
	}
	q := provisionRequest{Version: 1, Stage: t.Stage, Action: t.Stage, Request: t.Request, Target: p.Target, Manager: e.Policy.Manager.ID, Pair: p.Next.ID, Seconds: e.Policy.Manager.FailoverSeconds, Epoch: s.Leadership.Epoch, Boot: t.Boot}
	var following string
	switch t.Stage {
	case "create":
		following = "configure"
	case "configure":
		following = "sync"
	case "activate":
		if !e.source() || s.Mirror.Revision != 1 {
			return ErrConflict
		}
		if s.Mirror.Pending {
			return e.publish(s)
		}
		if err = e.checkHead(s); err != nil {
			return err
		}
		data, err := image(*s)
		if err != nil {
			return err
		}
		q.Digest = textHash(string(data))
	default:
		return ErrState
	}
	if (t.Stage == "activate") != e.source() || (t.Stage != "create") != journalHash.MatchString(t.Boot) {
		return ErrState
	}
	if t.Request == "" {
		t.Request = NewID()
		q.Request = t.Request
		if err = e.changeTransition(raw, s, &t); err != nil {
			return err
		}
		raw, err = json.Marshal(s)
		if err != nil {
			return err
		}
	} else {
		q.Action = "lookup"
	}
	boot, err := e.provision(ctx, q)
	if err != nil {
		return err
	}
	if _, err = e.currentManager(); err != nil {
		return err
	}
	if following == "" {
		if err = e.checkHead(s); err != nil {
			return err
		}
		return e.changeTransition(raw, s, nil)
	}
	return e.changeTransition(raw, s, &transition{Plan: t.Plan, Stage: following, Boot: boot})
}

// Protect waits for a real loss, or resumes the recorded handoff. Once the
// peer has acknowledged a live observer, this process becomes the scheduler.
func (e *Engine) Protect(ctx context.Context, once bool) error {
	for {
		if err := ctx.Err(); err != nil {
			return err
		}
		if e.Policy.Protection == nil || e.Simulated {
			return ErrPolicy
		}
		current, err := e.currentManager()
		if err != nil {
			return err
		}
		raw, err := store.Read(current.Path)
		if err != nil {
			return err
		}
		s, err := current.decode(raw)
		if err != nil {
			return err
		}
		if s.Mirror == nil {
			return ErrMissing
		}
		// The next standby can itself have a replacement plan. Carry the
		// one-shot notification across the live-policy reload only while
		// this is still the expected passive replica.
		if e.watchReady != nil {
			if current.source() || s.Mirror.Promoted || s.Mirror.Transition != nil {
				return ErrConflict
			}
			current.watchReady = e.watchReady
		}
		switch {
		case s.Mirror.Transition != nil:
			if err = current.protectStep(ctx); err != nil {
				return err
			}
		case current.source():
			return current.Daemon(ctx, once)
		case s.Mirror.Promoted:
			return ErrConflict
		default:
			if _, err = current.waitForElection(ctx, NewID()); err != nil {
				return err
			}
		}
		if err = current.selectPair(); err != nil {
			return err
		}
		e = current
	}
}

package control

import (
	"context"
	"errors"
	"time"

	"fleet/internal/store"
)

// Manager selects one authoritative local store. A remote scheduler only
// requests cycles there. It never writes its own copy of the inventory.
type Manager struct {
	ID              string `json:"id"`
	FailoverSeconds int    `json:"failoverSeconds"`
	Path            string `json:"path,omitempty"`
	SHA             string `json:"sha256,omitempty"`
}

func (m Manager) valid() bool {
	return nameRE.MatchString(m.ID) && m.FailoverSeconds >= 3 && m.FailoverSeconds <= 3600 &&
		((m.Path == "" && m.SHA == "") || m.Path != "" && journalHash.MatchString(m.SHA) && pinned(Driver{Path: m.Path, SHA: m.SHA}))
}
func (e *Engine) remoteManager() bool { return e.Policy.Manager != nil && e.Policy.Manager.Path != "" }

type Leadership struct {
	ID    string `json:"id"`
	Role  string `json:"role"`
	Epoch uint64 `json:"epoch"`
	Pulse uint64 `json:"pulse"`
}
type grant struct {
	Writer string `json:"writer"`
	Epoch  uint64 `json:"epoch"`
}

func (g grant) matches(s *State) bool {
	return g.Epoch != 0 && g.Writer != "" && g.Writer == s.Owner && g.Epoch == s.Leadership.Epoch
}

type receipt struct {
	Action string `json:"action"`
	Result Reply  `json:"result"`
}

// The only write allowed after losing ownership: deposit evidence for the
// exact invocation already authorised. Only the elected manager consumes it.
func (e Engine) saveReceipt(id, ticket string, call Call, r Reply) error {
	e.leader = nil
	if !valid(r) {
		r = problem("uncertain", "invalid_receipt")
	}
	return e.update(func(s *State) error {
		o := s.Operations[id]
		if o == nil || o.Status != "running" || o.Ticket != ticket || o.Pending == nil || o.Pending.ID != call.ID || o.Receipt != nil || !o.Until.After(e.now()) {
			return ErrConflict
		}
		o.Receipt = &receipt{Action: call.Action, Result: r}
		return nil
	})
}
func (e *Engine) consume(s *State, o *Operation) {
	r := o.Receipt
	o.Receipt = nil
	e.applyReply(s, o, r.Action, r.Result)
}

// A running executor keeps its ticket until its receipt or its original
// deadline. Never grant a second attempt merely because a manager vanished.
func (e *Engine) recoverQueue(s *State, now time.Time) {
	for _, o := range s.Operations {
		if o.Status != "running" || o.Epoch == s.Leadership.Epoch && o.Until.After(now) {
			continue
		}
		if o.Receipt != nil {
			e.consume(s, o)
			if o.Status != "running" {
				continue
			}
		}
		if o.Pending != nil {
			if o.Until.After(now) {
				continue
			}
			if ardiaPending(o) {
				o.set("uncertain", "interrupted", now)
				if !ardiaWaiting(o) || !e.ardiaApproved(s, o, o.Pending) {
					continue
				}
			}
			if !e.inspectable(o) {
				o.set("uncertain", "manual_reconciliation_required", now)
				continue
			}
			o.set("queued", "inspect_interrupted", now)
		} else if o.Index == len(o.Steps) {
			o.complete(s.Machines[o.Name], now)
		} else {
			o.set("queued", "interrupted", now)
		}
	}
}

// The watcher must present exactly the owner, epoch and pulse it observed
// continuously. SQLite makes this test and the change of writer indivisible.
func (e *Engine) elect(writer string, seen *State) (grant, error) {
	var g grant
	err := e.commit(func(s *State) error {
		l := &s.Leadership
		role := "primary"
		if seen == nil {
			if s.Owner != "" {
				return ErrBusy
			}
		} else {
			if s.Owner == "" || seen.Owner != s.Owner || seen.Leadership != *l || !sameMirror(seen, s) {
				return ErrConflict
			}
			role = "standby"
		}
		if l.Epoch == ^uint64(0) {
			return ErrState
		}
		l.Epoch++
		l.Pulse = 1
		l.Role = role
		s.Owner = writer
		s.Heartbeat = e.now()
		if seen != nil && e.Policy.Protection != nil && !e.source() {
			return e.prepareProtection(s)
		}
		g = grant{writer, l.Epoch}
		return nil
	}, false, seen != nil)
	return g, err
}

// An observer may have waited for days. Re-read approval before acquiring
// a grant, as well as before each pulse and scheduling cycle.
func (e *Engine) currentManager() (*Engine, error) {
	if !e.livePolicy {
		return e, nil
	}
	load := e.reload
	if load == nil {
		load = func() (*Engine, error) { return Home(false) }
	}
	current, err := load()
	if err != nil || current.Policy.Manager == nil || *current.Policy.Manager != *e.Policy.Manager || !sameReplicaConfig(e, current) {
		return nil, ErrPolicy
	}
	return current, nil
}

// A transient SQLite busy response to a read is not a missed heartbeat.
// Only repeat the read. No adapter invocation or grant is retried here.
func (e *Engine) readManager(ctx context.Context) (*State, error) {
	s, err := e.Read()
	if !errors.Is(err, store.ErrBusy) {
		return s, err
	}
	select {
	case <-ctx.Done():
		return nil, ctx.Err()
	case <-time.After(100 * time.Millisecond):
	}
	return e.Read()
}

func (e *Engine) waitForElection(ctx context.Context, writer string) (grant, error) {
	return e.observeElection(ctx, writer, true, nil)
}

func (e *Engine) observeElection(ctx context.Context, writer string, watch bool, r *resumption) (grant, error) {
	ttl := time.Duration(e.Policy.Manager.FailoverSeconds) * time.Second
	poll := time.NewTicker(min(ttl/6, 2*time.Second))
	defer poll.Stop()
	var last *State
	var since time.Time
	for {
		if err := ctx.Err(); err != nil {
			return grant{}, err
		}
		s, err := e.readManager(ctx)
		if err != nil {
			return grant{}, err
		}
		if e.watchReady != nil {
			if s.Mirror == nil || s.Mirror.Promoted {
				return grant{}, ErrConflict
			}
			if err := e.watchReady(); err != nil {
				return grant{}, err
			}
			e.watchReady = nil
		}
		if s.Owner == "" {
			last = nil
			if r.claimable(e, s, watch) {
				current, err := e.currentManager()
				if err != nil {
					return grant{}, err
				}
				g, err := current.elect(writer, nil)
				if !errors.Is(err, ErrBusy) {
					return g, err
				}
			}
		} else if last == nil || last.Owner != s.Owner || last.Leadership != s.Leadership || !sameMirror(last, s) {
			last = s
			since = time.Now()
		} else if time.Since(since) >= ttl {
			if err := ctx.Err(); err != nil {
				return grant{}, err
			}
			current, err := e.currentManager()
			if err != nil {
				return grant{}, err
			}
			g, err := current.elect(writer, last)
			if !errors.Is(err, ErrConflict) {
				return g, err
			}
			last = nil
		}
		select {
		case <-ctx.Done():
			return grant{}, ctx.Err()
		case <-poll.C:
		}
	}
}

// WatchReady notifies the supervisor only after the observer has read a
// passive replica from its local database and entered the election loop.
func (e Engine) WatchReady(ctx context.Context, once bool, ready func() error) error {
	if e.Policy.Replica == nil || e.source() {
		return ErrPolicy
	}
	e.watchReady = ready
	return e.WatchManager(ctx, once)
}

func (e *Engine) WatchManager(ctx context.Context, once bool) error {
	if e.Policy.Manager == nil || e.remoteManager() {
		return ErrPolicy
	}
	if _, err := daemonTransport(); err != nil {
		return err
	}
	if e.Policy.Protection != nil {
		if err := protectedRenewal(); err != nil {
			return err
		}
		return e.Protect(ctx, once)
	}
	return e.manage(ctx, once, true)
}

func (e *Engine) manage(ctx context.Context, once, watch bool) (failure error) {
	m := *e.Policy.Manager
	rs, err := daemonResume(&m)
	if err != nil {
		return err
	}
	defer func() { rs.stopped(failure) }()
	ttl := time.Duration(m.FailoverSeconds) * time.Second
	writer := NewID()
	// Transport recovery runs only while this writer holds the grant.
	th, err := daemonTransport()
	if err != nil {
		return err
	}
	rn, err := daemonRenewal(e)
	if err != nil {
		return err
	}
	g, err := e.waitForGrant(ctx, writer, watch, rs)
	if err != nil {
		return err
	}
	_ = rs.save("holding", g.Epoch, "")
	held := &confirmation{}
	held.mark()
	run, cancel := context.WithCancel(ctx)
	done := make(chan error, 1)
	go func() {
		tick := time.NewTicker(ttl / 3)
		defer tick.Stop()
		for {
			select {
			case <-run.Done():
				done <- nil
				return
			case <-tick.C:
				if _, err := e.exchangeManager(run, "pulse", g); err != nil {
					done <- err
					cancel()
					return
				}
				held.mark()
			}
		}
	}()
	stopped := false
	for {
		if th != nil {
			if err = e.transportPass(run, th, ttl, held, once); err != nil {
				stopped = true
				break
			}
		}
		if _, err = e.exchangeManager(run, "tick", g); err == nil {
			held.mark()
			if rn != nil {
				// A long-lived manager must follow the approvals in force now,
				// not those read when the process started.
				var current *Engine
				if current, err = e.currentManager(); err == nil {
					if err = current.renewalPass(run, rn, ttl, held, once); err != nil {
						stopped = true
						break
					}
				}
			}
		}
		if err != nil || once {
			break
		}
		select {
		case <-run.Done():
		case <-time.After(min(ttl/3, 30*time.Second)):
		}
		if run.Err() != nil {
			break
		}
	}
	cancel()
	return e.finishManager(ctx, g, err, <-done, stopped)
}

func (e *Engine) finishManager(ctx context.Context, g grant, err, pulseErr error, stopped bool) error {
	// A cancellation can coincide with a committed write whose reply
	// was lost. Keep the grant for observation even on a requested stop.
	// A simultaneous refusal (busy, policy, conflict) must not take
	// precedence over the uncertain outcome in the CLI exit code.
	if errors.Is(err, store.ErrUncertain) || errors.Is(pulseErr, store.ErrUncertain) {
		return store.ErrUncertain
	}
	if ctx.Err() == nil {
		if pulseErr != nil && !errors.Is(pulseErr, context.Canceled) {
			return pulseErr
		}
		if err != nil && !stopped {
			return err
		}
	}
	// An unconfirmed exchange leaves the grant in place for the watcher. A
	// transport refusal is a deliberate stop: release, then report it.
	release, stop := context.WithTimeout(context.Background(), 10*time.Second)
	defer stop()
	_, rerr := e.exchangeManager(release, "release", g)
	if errors.Is(rerr, store.ErrUncertain) {
		return store.ErrUncertain
	}
	if stopped {
		return errors.Join(err, rerr)
	}
	return rerr
}

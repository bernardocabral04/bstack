package control

import (
	"context"
	"encoding/json"
	"time"
)

// Heartbeats must invalidate an election in progress, but never collide with
// a checkpoint written concurrently by their own primary.
func (r journalRecord) token(action string) string {
	if action != "takeover" {
		r.Pulse = 0
	}
	return hash(r)
}

func (s sharedTurn) heartbeat(parent context.Context) func() {
	ctx, cancel := context.WithCancel(parent)
	done := make(chan struct{})
	go func() {
		defer close(done)
		tick := time.NewTicker(time.Duration(s.config.FailoverSeconds) * time.Second / 3)
		defer tick.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-tick.C:
				if s.exchange(ctx, "pulse", s.row.Intent, nil) != nil {
					return
				}
			}
		}
	}()
	return func() { cancel(); <-done }
}

// Observe from the standby's monotonic clock. No wall clock synchronisation
// or stale timestamp survives a watcher restart. On uncertainty fail closed.
func (t *toolTurn) watch(ctx context.Context, j Journal, key, intent, previous string, exists bool) (*InferenceReceipt, error) {
	timeout := time.Duration(j.FailoverSeconds) * time.Second
	poll := time.NewTicker(min(timeout/6, 2*time.Second))
	defer poll.Stop()
	var since time.Time
	var last string
	for {
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		probe := &sharedTurn{config: j, key: key}
		if err := probe.exchange(ctx, "read", "", nil); err != nil {
			return nil, err
		}
		r := probe.row
		if r.Revision == 0 {
			if exists || last != "" {
				return nil, ErrConflict
			}
		} else {
			if r.Intent != intent {
				return nil, ErrConflict
			}
			if r.Owner == "standby" {
				// A restart after a successful transfer may continue only at its winner.
				if !exists {
					return nil, ErrConflict
				}
				return nil, t.openJournal(ctx, j, "reconcile", key, intent, previous, true)
			}
			var p struct {
				Version   int
				Phase     string
				Confirmed bool
			}
			if json.Unmarshal(r.Data, &p) != nil {
				return nil, ErrState
			}
			if p.Version == 1 && p.Confirmed {
				return &InferenceReceipt{Status: "confirmed"}, nil
			}
			if token := r.token("takeover"); token != last {
				last = token
				since = time.Now()
			} else if time.Since(since) >= timeout {
				if p.Version == 2 && p.Phase == "posting" {
					v := unknown()
					return &v, nil
				}
				// Use this exact snapshot for the compare-and-swap. Never refresh it
				// between expiration and election, even if an old owner reappears.
				t.shared = probe
				if err := t.bindCandidate(previous, exists); err != nil {
					return nil, err
				}
				if err := ctx.Err(); err != nil {
					return nil, err
				}
				err := t.takeover(ctx, exists, intent)
				if err != ErrConflict {
					return nil, err
				}
				// A pulse or checkpoint may have arrived just before the atomic
				// comparison. Only resume observation if this candidate still owns
				// its local marker and the primary is still the writer.
				fresh := sharedTurn{config: j, key: key}
				if err := fresh.exchange(ctx, "read", "", nil); err != nil {
					return nil, err
				}
				if fresh.row.Owner != "primary" || fresh.row.Intent != intent || fresh.row.token("takeover") == last {
					return nil, ErrConflict
				}
				local, err := t.engine.Read()
				if err != nil {
					return nil, err
				}
				previous, exists = local.Inferences[key]
				if !exists || previous != t.currentIntent() {
					return nil, ErrConflict
				}
				last = fresh.row.token("takeover")
				since = time.Now()
			}
		}
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-poll.C:
		}
	}
}

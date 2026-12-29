package control

import (
	"bytes"
	"errors"
	"os"
	"time"

	"fleet/internal/store"
)

// settle lets a supervised source finish the publication staged by its
// predecessor. Without it, one lost response stops the pair until an operator
// runs `replica sync`: every read and write refuses a pending revision.
// It resends exactly the staged bytes and grants nothing. A promoted peer
// refuses them, so a fenced source stays fenced.
func (e *Engine) settle() error {
	if _, ok := os.LookupEnv(ManagerResumeEnv); !ok || !e.source() {
		return nil
	}
	b, err := store.Read(e.Path)
	if err != nil {
		return err
	}
	s, err := e.decode(b)
	if err != nil {
		return err
	}
	if s.Mirror == nil || !s.Mirror.Pending || s.Mirror.Transition != nil {
		return nil
	}
	return e.publish(s)
}

// replaced answers the source of the pair this store has already left. The
// local document proves the promotion: rebuild only accepts a promoted copy.
// Without this answer the old source cannot tell a fence from an outage.
func (e *Engine) replaced(q copyRequest) (bool, error) {
	r, m := e.Policy.Replica, e.Policy.Manager
	if !e.source() || m == nil || r.Replaces == "" || q.ID != r.Replaces || q.Manager != m.ID || q.Seconds != m.FailoverSeconds {
		return false, nil
	}
	b, err := store.Read(e.Path)
	if err != nil {
		return false, err
	}
	s, err := e.decode(b)
	if err != nil {
		return false, err
	}
	return s.Mirror != nil, nil
}

// Protection states reported by `replica health`. Only confirmed and passive
// mean that a second copy exists or that this is one.
const (
	protectionUnseeded    = "unseeded"    // no pair yet
	protectionPassive     = "passive"     // this is the reserve
	protectionReplacing   = "replacing"   // promoted, successor not armed, queue stopped
	protectionSingle      = "single"      // promoted without a successor
	protectionConfirmed   = "confirmed"   // the reserve holds this exact revision
	protectionPending     = "pending"     // a revision awaits its confirmation
	protectionUnreachable = "unreachable" // the reserve did not answer
	protectionDiverged    = "diverged"    // the reserve holds another revision
	protectionSuperseded  = "superseded"  // the reserve took over for good
)

// replicaHealth describes the pair from this side. It never writes, never
// waits for an election and reports a missing peer as a state, so that a
// supervisor can tell an outage from a permanent fence.
func (e *Engine) replicaHealth() (any, error) {
	r := e.Policy.Replica
	res := map[string]any{"id": r.ID, "site": r.Site, "planned": e.Policy.Protection != nil && !e.source()}
	deadline := time.Now().Add(2 * time.Second)
	var last []byte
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
			res["protection"] = protectionUnseeded
			return res, nil
		}
		snap, err := image(*s)
		if err != nil {
			return nil, ErrState
		}
		digest := textHash(string(snap))
		res["manager"], res["revision"], res["epoch"] = s.Leadership.ID, s.Mirror.Revision, s.Leadership.Epoch
		res["promoted"], res["digest"] = s.Mirror.Promoted, digest
		if t := s.Mirror.Transition; t != nil {
			res["protection"], res["replacementStage"], res["awaitingEvidence"] = protectionReplacing, t.Stage, t.Request != ""
			return res, nil
		}
		if !e.source() {
			res["protection"] = protectionPassive
			if s.Mirror.Promoted {
				res["protection"] = protectionSingle
			}
			return res, nil
		}
		ack, err := e.exchangeCopy(nil)
		switch {
		case errors.Is(err, ErrConflict):
			res["protection"] = protectionSuperseded
			return res, nil
		case errors.Is(err, store.ErrUncertain):
			res["protection"] = protectionUnreachable
			return res, nil
		case err != nil:
			return nil, err
		case !s.Mirror.Pending && ack.Revision == s.Mirror.Revision && ack.Digest == digest:
			res["protection"] = protectionConfirmed
			return res, nil
		}
		// A live manager may be publishing between the two reads.
		if time.Now().After(deadline) {
			res["protection"] = protectionPending
			if !s.Mirror.Pending && bytes.Equal(b, last) {
				res["protection"] = protectionDiverged
			}
			return res, nil
		}
		last = b
		time.Sleep(50 * time.Millisecond)
	}
}

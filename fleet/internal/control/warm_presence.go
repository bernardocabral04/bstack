package control

import (
	"context"
	"errors"
	"maps"
	"slices"
	"time"
)

// warmPresence is an explicit opt-in to a read-only check on every daemon
// pass. The ordinary Anthropic client can read a session but cannot attest
// to the T3 process. A wildcard or a similarly named VM is not an opt-in.
const warmPresence = "warm-presence-v1"

func (e *Engine) presenceEnabled() bool {
	return e.Policy.Warm.Valid() && slices.Contains(e.Policy.Providers["anthropic"].Supports, warmPresence)
}

// Only an independently challenged observation (or the final, challenged
// repair receipt) has a short expiry. A normal verify, even just completed,
// cannot stand in for one on a reserve with presence enabled.
func (e *Engine) warmProof(m *Machine, now time.Time) bool {
	return !e.presenceEnabled() || m.PresenceUntil != nil && !m.Observed.After(now) &&
		now.Before(*m.PresenceUntil) && !m.PresenceUntil.After(m.Observed.Add(time.Minute))
}

// Keep the paid operation terminal even if its first read fails. Re-entry
// follows this same health operation, never the paid turn. The daemon can
// refresh a failed observation on its next pass.
func (e *Engine) afterWarmVerify(ctx context.Context, op *Operation) error {
	if !e.presenceEnabled() || op == nil || op.Status != "completed" ||
		!(isWarmCreation(op) || op.Action == "verify" && op.JobID != "") {
		return nil
	}
	s, err := e.Read()
	if err != nil {
		return err
	}
	m := s.Machines[op.Name]
	if m == nil || e.presenceMembers(s)[op.Name] != op.Generation || m.Phase != "ready" ||
		m.PresenceUntil != nil || s.busy(op.Name) || e.Policy.Warm.Drain {
		return nil
	}
	_, err = e.submit(ctx, Request{ID: "probe-" + hash([]any{"warm-initial", op.ID, op.Generation}),
		Action: "health", Name: op.Name, Generation: op.Generation}, false, true)
	if errors.Is(err, ErrBusy) {
		return nil // Another operation owns it. Admission must recheck the state.
	}
	return err
}

func (e *Engine) presenceMembers(s *State) map[string]int {
	p := e.Policy.Warm
	if !e.presenceEnabled() {
		return nil
	}
	members := make(map[string]int)
	ops, _ := p.warmCreations(s)
	for _, o := range ops {
		if m := warmOwned(s, o); m != nil {
			members[m.Name] = m.Generation
		}
	}
	return members
}

// A stop can trigger repair, replacement and retirement. Bind it as tightly
// as a positive observation. Keep a missing, stale or foreign receipt out of
// both the dispatch and replacement paths. A read retry may reuse a step ID,
// so the proof also has a short lifetime set by the trusted receiver.
func presenceReply(c *Call, m *Machine, r Reply, now time.Time) Reply {
	if r.Status == "uncertain" {
		return r
	}
	if presenceBound(c, m, r, now) {
		if r.Status == "ok" && r.Reason == "verified" ||
			r.Status == "blocked" && (r.Reason == "t3_stopped" || r.Reason == "busy") {
			return r
		}
	}
	return problem("blocked", "observe_unavailable")
}

func presenceBound(c *Call, m *Machine, r Reply, now time.Time) bool {
	return r.Verified && r.ProbeID == c.ID && r.Expires.After(now) && !r.Expires.After(now.Add(time.Minute)) &&
		m.ExternalID != "" && r.ExternalID == m.ExternalID && m.EnvironmentID != "" && r.EnvironmentID == m.EnvironmentID &&
		m.BootID != "" && r.BootID == m.BootID
}

// The only exception to the single running operation is a fresh, automatic
// read on a different member while the elected manager fills the reserve.
// Check both memberships in the claim transaction, not just at scheduling.
func (e *Engine) parallelPresence(s *State, probe, fill *Operation, now time.Time) bool {
	if e.leader == nil || !probe.AutomaticProbe || probe.Action != "health" || probe.JobID != "" ||
		probe.Pending != nil || probe.Index != 0 || !slices.Equal(probe.Steps, []string{"observe"}) ||
		!isWarmCreation(fill) || fill.Epoch != e.leader.Epoch || !fill.Until.After(now) ||
		fill.Pending == nil || fill.Pending.Source != nil || fill.Name == probe.Name {
		return false
	}
	members := e.presenceMembers(s)
	m := s.Machines[probe.Name]
	return m != nil && m.Phase == "ready" && members[probe.Name] == probe.Generation &&
		members[fill.Name] == fill.Generation && !s.busy(probe.Name)
}

// Keep one timer across creation, bootstrap and verification. Each call
// joins its observer before advancing to another stage, especially the mesh.
// A probe failure never discards the result of a paid creation.
func (e *Engine) watchCreation(ctx context.Context, call Call, refresh *time.Ticker) func() {
	if refresh == nil || call.Source != nil {
		return func() {}
	}
	done, joined := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(joined)
		for {
			select {
			case <-ctx.Done():
				return
			case <-done:
				return
			case <-refresh.C:
				e.refreshSurvivors(ctx, call.Name, done)
			}
		}
	}()
	return func() {
		close(done)
		<-joined
	}
}

func (e *Engine) refreshSurvivors(ctx context.Context, creating string, done <-chan struct{}) {
	s, err := e.readManager(ctx)
	if err != nil || !e.leader.matches(s) {
		return
	}
	members := e.presenceMembers(s)
	for _, name := range slices.Sorted(maps.Keys(members)) {
		if name == creating || s.Machines[name].Phase != "ready" || s.busy(name) {
			continue
		}
		select {
		case <-ctx.Done():
			return
		case <-done:
			return
		default:
		}
		current, err := e.currentManager()
		if err != nil || current.Path != e.Path || hash(current.Policy) != hash(e.Policy) {
			return
		}
		// Once submitted, let this read finish even if creation just returned.
		// A cancelled adapter would otherwise leave an uncertain operation.
		probe, cancel := context.WithTimeout(ctx, 20*time.Second)
		_, err = e.submit(probe, Request{ID: "probe-" + NewID(), Action: "health", Name: name,
			Generation: members[name]}, false, true)
		cancel()
		if err != nil && !errors.Is(err, ErrBusy) {
			return
		}
	}
}

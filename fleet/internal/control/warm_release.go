package control

import (
	"context"
	"slices"
	"time"
)

// An adapter that declares releaseProof answers the read-only action
// "check_release" from evidence of the provider that the machine is gone. An
// archived, hidden or missing session is not that evidence.
const releaseProof = "release-v1"

// warmArchived finds the retirement that waits for the release of m.
func warmArchived(s *State, m *Machine) *Operation {
	if m == nil || !m.Managed || m.Phase != "cleanup_pending" || m.ExternalID == "" || s.busy(m.Name) {
		return nil
	}
	return retirement(s, m)
}

// warmCheckDue doubles the wait with the time since the archive: from five
// minutes up to an hour. The operation keeps one event with the last check.
func warmCheckDue(o *Operation) time.Time {
	last := lastEvent(o)
	archived := last
	for _, v := range o.Events {
		if v.Stage == "cleanup_pending" {
			archived = v.At
			break
		}
	}
	if o.Events[len(o.Events)-1].Reason != "release_unconfirmed" {
		return archived
	}
	return last.Add(min(max(last.Sub(archived), 5*time.Minute), time.Hour))
}

// warmReleaseStep proposes to ask about the machine that has waited longest.
// Only the scheduler asks: a client has no queue for a read.
func (e *Engine) warmReleaseStep(s *State, ops []*Operation) *warmStep {
	d := e.Policy.Providers["anthropic"]
	if !slices.Contains(d.Supports, releaseProof) || e.Policy.Manager != nil && e.leader == nil || !e.Simulated && !pinned(d) {
		return nil
	}
	var best *Operation
	var due time.Time
	for _, c := range ops {
		if m := warmOwned(s, c); m != nil && idRE.MatchString(m.EnvironmentID) && !hasRelatedLink(s, m.Name) && !duplicateResource(s, m) {
			o := warmArchived(s, m)
			if o == nil {
				continue
			}
			if at := warmCheckDue(o); best == nil || at.Before(due) {
				best, due = o, at
			}
		}
	}
	if best == nil || e.now().Before(due) {
		return nil
	}
	return &warmStep{WarmAction: WarmAction{Kind: "release", ID: best.ID, Name: best.Name, Generation: best.Generation, Why: "cleanup_pending"}}
}

// warmRelease frees the place only on a positive proof for the exact identity.
// Any other answer, including silence, leaves the machine counted.
func (e *Engine) warmRelease(ctx context.Context, id string) (*Operation, error) {
	return e.checkRelease(ctx, id, "")
}

func (e *Engine) checkRelease(ctx context.Context, id, ref string) (*Operation, error) {
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	s, err := e.Read()
	if err != nil {
		return nil, err
	}
	o := s.Operations[id]
	if o == nil {
		return nil, ErrMissing
	}
	m := s.Machines[o.Name]
	if warmArchived(s, m) != o {
		return nil, ErrConflict
	}
	d := e.Policy.Providers[m.Provider]
	if ref != "" && ref != releaseRef(m, o, d) || e.releaseCase(s, m, o).Blocker != "" ||
		e.leader != nil && !e.leader.matches(s) {
		return nil, ErrConflict
	}
	want, boot, target := m.Endpoint, m.BootID, m.Target
	endpoint := want
	r := e.call(ctx, Call{Version: 1, ID: stepID(o, "check_release"), Action: "check_release", Endpoint: &endpoint, Target: target})
	released := valid(r) && r.Status == "ok" && r.Verified && r.Reason == "released" &&
		r.ExternalID == want.ExternalID && r.EnvironmentID == want.EnvironmentID && (r.BootID == "" || r.BootID == boot)
	err = e.update(func(s *State) error {
		o, m := s.Operations[id], s.Machines[want.Name]
		if o == nil || warmArchived(s, m) != o || m.Endpoint != want || m.BootID != boot || m.Target != target || duplicateResource(s, m) ||
			ref != "" && releaseRef(m, o, d) != ref {
			return ErrConflict // The operator or another controller settled it.
		}
		if !released {
			seen := Event{e.now(), o.Stage, o.Status, "release_unconfirmed"}
			if n := len(o.Events); n > 0 && o.Events[n-1].Reason == seen.Reason {
				o.Events[n-1] = seen
			} else {
				o.Events = append(o.Events, seen)
			}
			return nil
		}
		if hasRelatedLink(s, m.Name) {
			return ErrBusy
		}
		settleRetirement(s, o, m, "provider_confirmed_release", e.now())
		return nil
	})
	if err != nil {
		return nil, err
	}
	return e.Get(id)
}

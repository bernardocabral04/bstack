package control

import "time"

// warmAttempts bounds the automatic follow-up of one stage: about three hours
// with the usual waits. After that the operation stays for the operator.
const warmAttempts = 6

// abandoned reports a step that lost its client in a store without a manager,
// where nobody else would continue it. A running one keeps its whole lease. The
// claim decides if the client was only slow: a step has one holder at a time.
func (e *Engine) abandoned(s *State, o *Operation) bool {
	return e.Policy.Manager == nil && (o.Status == "running" && !o.Until.After(e.now()) ||
		o.Status == "queued" && o.Reason != "capacity" && !s.busy(o.Name))
}

// warmFollow reports when an unfinished step of the reserve may be read again.
// An uncertain step is only inspected, and never sent again. A step refused by
// the adapter goes back with the same request ID, which cannot act twice. What
// the coordinator refused by itself needs a decision, not another attempt.
func (e *Engine) warmFollow(s *State, o *Operation) (time.Time, bool) {
	if o.Action == "destroy" && o.Stage == "admission" && o.Pending == nil {
		if s.projectResultPending(o.Name, o.Generation) {
			return time.Time{}, false
		}
		// A local refusal before any effect (also from an older scheduler)
		// can resume only the reserve's own retirement after discard.
		if o.Status == "blocked" && o.Reason == projectPending {
			m := s.Machines[o.Name]
			return lastEvent(o), m != nil && m.Generation == o.Generation && o.ID == warmRetirement(m)
		}
	}
	if e.abandoned(s, o) {
		return lastEvent(o), true
	}
	n := len(o.Events)
	switch {
	case o.Status == "uncertain" && e.inspectable(o) && !identityConflict(o):
	case o.Status == "blocked" && o.Pending == nil && o.Stage != "cleanup_pending" && n > 1 &&
		o.Events[n-2].Status == "running" && o.Events[n-2].Stage == o.Stage:
	default:
		return time.Time{}, false
	}
	failures := 0
	for i := n - 1; i >= 0 && o.Events[i].Stage == o.Stage; i-- {
		if o.Events[i].Status == o.Status {
			failures++
		}
	}
	return lastEvent(o).Add(warmBackoff(failures)), failures <= warmAttempts
}

func (e *Engine) warmFollows(s *State, o *Operation) bool {
	_, ok := e.warmFollow(s, o)
	return ok
}

// warmReconcileStep follows the operation that has waited longest among the
// creations, checks, probes and retirements of the reserve. Only the scheduler does:
// a client has no queue for a read.
func (e *Engine) warmReconcileStep(s *State, r *WarmReport, ops []*Operation, closable map[string]bool, approved bool) *warmStep {
	if e.Policy.Manager != nil && e.leader == nil || !e.Simulated && !pinned(e.Policy.Providers["anthropic"]) {
		return nil
	}
	own := map[string]bool{}
	for _, c := range ops {
		if m := warmOwned(s, c); m != nil && !closable[m.Name] {
			own[c.ID], own[warmRetirement(m)] = true, true
			for _, o := range s.Operations {
				// A probe only reads. Losing its answer must not cost a place.
				if (o.Action == "health" || o.Action == "verify" && o.JobID != "") && o.Name == m.Name && o.Generation == m.Generation {
					own[o.ID] = true
				}
			}
		}
	}
	var best *Operation
	var due time.Time
	for _, o := range s.Operations {
		if o.Pending != nil && o.Pending.Source != nil {
			return nil // The mesh owns the next step.
		}
		// A setup that would be refused again keeps its attempts. A refused
		// check is not bought again: the work that asked for it may be gone.
		if !own[o.ID] || o.Status == "blocked" && (o.Action == "verify" || o.Action == "create" && !approved) {
			continue
		}
		if at, ok := e.warmFollow(s, o); ok && (best == nil || at.Before(due) || at.Equal(due) && o.ID < best.ID) {
			best, due = o, at
		}
	}
	if best == nil {
		return nil
	}
	if e.now().Before(due) {
		r.NextAttempt = due
		return nil
	}
	why := best.Reason
	if why == "" {
		why = "interrupted"
	}
	return &warmStep{WarmAction: WarmAction{Kind: "reconcile", ID: best.ID, Name: best.Name, Generation: best.Generation, Why: why}}
}

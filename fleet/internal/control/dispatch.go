package control

import (
	"context"
	"errors"
	"maps"
	"slices"
)

// Describe the blocked job without changing the creation receipt on disk.
func dispatchBlocked(op *Operation, reason string) *Operation {
	view := *op
	view.Status, view.Reason = "blocked", reason
	return &view
}

// Pin what the client approved before provisioning. An operator enabling
// recovery tomorrow must not turn old, idle machines into new submissions.
func (e *Engine) dispatchPolicy() string {
	return hash([]any{"dispatch-v1", e.Policy.CloudPool, e.Policy.Providers["anthropic"],
		e.Policy.Workloads.Compute, e.Policy.Workloads.Authority, e.Policy.Revision})
}

// Only abandon checks with no provider side effects. An in-flight create
// still needs its original receipt, even after the operator withdraws access.
func (e *Engine) withdrawDispatch(s *State, o *Operation) bool {
	if isWarmRepair(o) && o.Pending == nil && o.Index < 2 {
		return e.withdrawRepair(s, o)
	}
	if o.Action == "verify" && o.JobID != "" && o.WakePolicy != "" && o.Pending == nil {
		// Never spend another wake, recovery or verification turn under
		// withdrawn authority. A pending turn still needs its receipt.
		current, err := e.cloudCurrent(e.Policy.CloudPool)
		if err != nil || current.wakePolicy() != o.WakePolicy || !current.checkWarmGrant(s, s.Machines[o.Name], o) {
			if m := s.Machines[o.Name]; m != nil && m.Generation == o.Generation && o.Index > 0 {
				m.Phase, m.Reason = "blocked", "warm_check_withdrawn"
			}
			o.set("failed", "warm_check_withdrawn", e.now())
			return true
		}
	}
	if o.DispatchPolicy == "" || o.Action != "create" || !preflightDone(o) ||
		o.Pending != nil && !isPreflight(o.Pending.Action) {
		return false
	}
	current, err := e.cloudCurrent(e.Policy.CloudPool)
	if err == nil && current.dispatchPolicy() == o.DispatchPolicy {
		return false
	}
	if m := s.Machines[o.Name]; m != nil && m.Generation == o.Generation && m.Phase == "reserved" && m.ExternalID == "" {
		delete(s.Machines, o.Name)
	}
	o.Pending = nil
	o.set("failed", "dispatch_withdrawn", e.now())
	return true
}

// Reconstruct only a named, approved operation. The coordinator stores
// neither an argument vector nor a prompt supplied by a departed client.
func (e *Engine) dispatchArgs(s *State, op *Operation) []string {
	p := e.Policy.CloudPool
	if op == nil || p == nil || !p.ResumeProvisioned || p.Provision != "anthropic" || !p.valid() ||
		op.DispatchPolicy == "" || op.DispatchPolicy != e.dispatchPolicy() ||
		op.Action != "create" || op.Provider != p.Provision || op.Status != "completed" ||
		op.Stage != "done" || op.Pending != nil || op.JobID == "" || op.ID != provisionID(op.JobID) ||
		op.Name != DefaultName("cloud", op.JobID) || op.Request.Profile != p.Profile ||
		op.Resolved.Name != p.Profile || op.Resolved.Server != "required" {
		return nil
	}
	m := s.Machines[op.Name]
	if m == nil || !m.Managed || m.Provider != p.Provision || m.Generation != op.Generation ||
		m.Profile.Digest != op.Resolved.Digest || hash(jobIdentity(m, op.JobID)) != op.DispatchIdentity ||
		!s.jobEligible(m, p.Profile, e.now()) || !e.profileApproved(s, m) || !e.Simulated && !e.fixedCloudDriver() {
		return nil
	}
	for _, command := range p.Commands {
		args, fixed, project := p.task(command)
		if fixed && (!project || m.Profile.Tools["bun"] == "required") &&
			op.JobIntent == cloudBinding(cloudIntent(p.Profile, op.Name, args)) {
			return args
		}
	}
	return nil
}

// Never replay a job, even if all that was persisted was submission_pending.
// The same transaction in runJob arbitrates a race with the original client.
func (e *Engine) dispatchProvisioned(ctx context.Context, s *State) (bool, error) {
	changed := false
	for _, id := range slices.Sorted(maps.Keys(s.Operations)) {
		op := s.Operations[id]
		if op == nil || op.DispatchPolicy == "" {
			continue
		}
		if _, exists := s.Jobs[op.JobID]; exists {
			continue
		}
		if err := ctx.Err(); err != nil {
			return false, err
		}
		args := e.dispatchArgs(s, op)
		if args == nil {
			continue
		}
		current, err := e.cloudCurrent(e.Policy.CloudPool)
		if errors.Is(err, ErrPolicy) {
			continue
		}
		if err != nil {
			return false, err
		}
		// cloudCurrent refreshes policy, but the elected writer still has
		// to match the durable leadership record when reserving this job.
		worker := *current
		worker.leader = e.leader
		_, err = worker.runJob(ctx, "compute", op.Resolved.Name, op.Name, op.JobID, args, true)
		if errors.Is(err, ErrBusy) || errors.Is(err, ErrPolicy) {
			continue
		}
		if errors.Is(err, ErrConflict) {
			fresh, readErr := e.Read()
			if readErr != nil {
				return false, readErr
			}
			if e.leader == nil || e.leader.matches(fresh) {
				continue
			}
		}
		if err != nil {
			return false, err
		}
		changed = true
	}
	return changed, nil
}

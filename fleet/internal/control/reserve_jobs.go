package control

import (
	"context"
	"slices"
	"time"
)

// The default proof costs one turn. Bind it to the same operation slot as a
// dedicated creation so re-entry cannot buy a second proof or a new VM.
func (e *Engine) warmCheck(s *State, id string) (Request, bool) {
	w := e.Policy.Warm
	if !w.Valid() {
		return Request{}, false
	}
	var selected *WarmMachine
	ops, _ := w.warmCreations(s)
	want, bad, err := e.warmProfile(w)
	if err != nil || len(bad) != 0 {
		return Request{}, false
	}
	for _, o := range ops {
		m := warmOwned(s, o)
		if m == nil || o.Status != "completed" {
			continue
		}
		v, _ := e.warmInspect(s, w, want, true, o, m)
		if v.State != warmUnproven || !e.canCheckWarm(s, m) {
			continue
		}
		if selected == nil || olderWarm(v, *selected) < 0 {
			selected = &v
		}
	}
	if selected == nil {
		return Request{}, false
	}
	req := Request{ID: provisionID(id), Action: "verify", Name: selected.Name, Generation: selected.Generation, JobID: id,
		JobIntent: cloudBinding(cloudIntent(w.Profile, selected.Name, []string{firstTask}))}
	if e.Policy.CloudPool.WakeOnDemand && want.AutoRecover {
		req.WakePolicy = e.wakePolicy()
	}
	return req, true
}

func (e *Engine) wakePolicy() string {
	return hash([]any{"wake-v1", e.dispatchPolicy(), e.Policy.Warm, e.Policy.Profiles})
}

func (e *Engine) canCheckWarm(s *State, m *Machine) bool {
	p, w := e.Policy.CloudPool, e.Policy.Warm
	// A missing or expired short observation must not let another caller
	// buy a second verify while the first caller still owns this machine.
	if m != nil && e.presenceEnabled() && e.warmClaim(s, m) != "" {
		return false
	}
	return m != nil && w.Valid() && p != nil && p.UseWarm && p.VerifyOnDemand && p.Profile == w.Profile &&
		p.allows([]string{firstTask}) && (e.Simulated || e.fixedCloudDriver()) &&
		m.Profile.Peers == "" && !needsIntegration(m.Profile, m.Provider) && e.profileApproved(s, m) &&
		m.BootID != "" && m.ExternalID != "" && m.EnvironmentID != "" && !m.Observed.After(e.now()) && e.warmTaint(s, m) == "" &&
		(m.Phase == "ready" || m.Phase == "degraded" && (m.Reason == "idle" || m.Reason == "observe_unavailable" ||
			m.Reason == "boot_changed" && p.WakeOnDemand && m.Profile.AutoRecover))
}

func (e *Engine) checkStillApproved(s *State, m *Machine, o *Operation) bool {
	if !e.canCheckWarm(s, m) {
		return false
	}
	return e.checkWarmGrant(s, m, o)
}

// Recheck the grant and retirement deadline between turns, including while
// the machine is verifying and therefore no longer a new job candidate.
func (e *Engine) checkWarmGrant(s *State, m *Machine, o *Operation) bool {
	if m == nil || m.Generation != o.Generation || !e.Policy.Warm.Valid() || o.ID != provisionID(o.JobID) || o.JobIntent != cloudBinding(cloudIntent(m.Profile.Name, m.Name, []string{firstTask})) {
		return false
	}
	w := e.Policy.Warm
	want, bad, err := e.warmProfile(w)
	if err != nil || len(bad) > 0 || outdated(m.Profile, want) || o.Resolved.Digest != m.Profile.Digest {
		return false
	}
	ops, _ := w.warmCreations(s)
	return slices.ContainsFunc(ops, func(c *Operation) bool {
		return c.Status == "completed" && warmOwned(s, c) == m && e.now().Before(warmBorn(c).Add(time.Duration(w.MaxAgeSeconds-w.RetireBeforeSeconds)*time.Second))
	})
}

func (e *Engine) followWarmCheck(ctx context.Context, p *CloudPool, id string, args []string, op *Operation, dry bool, until time.Time) (any, error) {
	if !p.VerifyOnDemand || op.JobID != id || op.JobIntent != cloudBinding(cloudIntent(p.Profile, op.Name, args)) || !slices.Equal(args, []string{firstTask}) {
		return nil, ErrConflict
	}
	if dry {
		return op, nil
	}
	for op.Status == "queued" || op.Status == "running" {
		if !waitForJobPoll(ctx, until) {
			return op, nil
		}
		var err error
		op, err = e.Get(op.ID)
		if err != nil {
			return nil, err
		}
	}
	if op.Status != "completed" {
		return op, nil
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	current, err := e.cloudCurrent(p)
	if err != nil {
		return nil, err
	}
	if err := current.afterWarmVerify(ctx, op); err != nil {
		return nil, err
	}
	job, err := current.runJob(ctx, "compute", p.Profile, op.Name, id, args, true)
	if err != nil {
		return nil, err
	}
	return current.cloudFinish(ctx, job, until)
}

// Rotation changes identities. Approve only the exact fixed task on a
// controller-owned, currently eligible generation. Never grant a shell.
func (e *Engine) warmBinding(s *State, j Job) bool {
	return e.warmBound(s, j) && e.profileApproved(s, s.Machines[j.Name])
}

func (e *Engine) warmBound(s *State, j Job) bool {
	w, p, m := e.Policy.Warm, e.Policy.CloudPool, s.Machines[j.Name]
	if !w.Valid() || m == nil {
		return false
	}
	ops, _ := w.warmCreations(s)
	return slices.ContainsFunc(ops, func(c *Operation) bool { return c.Status == "completed" && warmOwned(s, c) == m }) &&
		p != nil && p.UseWarm && w.Provider == "anthropic" &&
		w.Profile == p.Profile && j.Profile == p.Profile && j.Mode == "compute" &&
		j.Intent == cloudIntent(p.Profile, j.Name, []string{firstTask}) && p.approves(j) &&
		m.Provider == "anthropic" && m.Managed && m.Profile.Name == p.Profile &&
		jobIdentity(m, j.ID) == bare(j.JobIdentity) &&
		j.Adapter == e.Policy.Workloads.Compute.SHA && e.fixedCloudDriver()
}

func (e *Engine) warmAdmission(s *State, j Job) bool {
	if !e.warmBinding(s, j) || !slices.Contains(e.WarmCandidates(s), j.Name) {
		return false
	}
	// Another request may have just paid the turn that proved this machine.
	owner := e.warmClaim(s, s.Machines[j.Name])
	return owner == "" || owner == j.ID
}

// After admission the machine is busy and no longer a candidate. Only the
// saved request, with its original receipt and identity, can be followed.
func (e *Engine) warmReceipt(s *State, j Job) bool {
	saved, ok := s.Jobs[j.ID]
	return ok && j.ReceiptID != "" && saved.JobIdentity == j.JobIdentity &&
		saved.Intent == j.Intent && saved.Adapter == j.Adapter && saved.Mode == j.Mode &&
		saved.Profile == j.Profile && !cloudOwner(s, j) && e.warmBinding(s, j)
}

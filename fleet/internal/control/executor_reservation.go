package control

import "time"

// Before format 19 the intent bound the mode but did not store it separately.
// Only a recognised pool task or on-demand verification proves compute. Until
// the original caller supplies the same direct intent, protect both limits.
const legacyReservation = "unresolved"

func (e *Engine) reservationMode(o *Operation) string {
	if o.Workload != "" {
		return o.Workload
	}
	if e.Simulated || o.JobID == "" || o.ID != provisionID(o.JobID) || o.ArdiaPolicy != "" || o.Task != nil ||
		o.Provider != "anthropic" && o.Provider != "auto" || o.Status == "failed" || o.Status == "cancelled" {
		return ""
	}
	if o.Action == "verify" {
		return "compute"
	}
	if o.Action != "create" {
		return ""
	}
	if o.DispatchPolicy != "" || e.boundPoolRequest(o) {
		return "compute"
	}
	if o.Status == "completed" {
		return ""
	}
	return legacyReservation
}

func (e *Engine) boundPoolRequest(o *Operation) bool {
	p := e.Policy.CloudPool
	if p == nil || p.Profile != o.Resolved.Name || p.Provision != o.Provider || o.Name != DefaultName("cloud", o.JobID) {
		return false
	}
	for _, command := range p.commands() {
		if args, fixed, _ := p.task(command); fixed && o.JobIntent == cloudBinding(cloudIntent(p.Profile, o.Name, args)) {
			return true
		}
	}
	return false
}

// Workload is deliberately outside Request. An old request keeps its original
// fingerprint and can be looked up after the reservation has become a job.
func (s *State) validReservation(o *Operation) bool {
	if o.Workload == "" {
		return true
	}
	_, sent := s.Jobs[o.JobID]
	if s.Simulated || sent || o.Task != nil || o.ArdiaPolicy != "" || turnOperation(o) ||
		o.Workload != "compute" && o.Workload != "thread" || !idRE.MatchString(o.JobID) ||
		o.ID != provisionID(o.JobID) || !journalHash.MatchString(o.JobIntent) ||
		!nameRE.MatchString(o.Name) || o.Generation < 1 || !nameRE.MatchString(o.Resolved.Name) {
		return false
	}
	switch o.Status {
	case "queued", "running", "uncertain", "blocked", "completed":
	default:
		return false
	}
	switch o.Action {
	case "create":
		return o.Profile == o.Resolved.Name && (o.Provider == "anthropic" || o.Provider == "auto") &&
			(o.DispatchPolicy == "" || o.Workload == "compute")
	case "verify":
		return o.Workload == "compute" && o.Provider == "anthropic" && o.Profile == "" &&
			o.JobIntent == cloudBinding(cloudIntent(o.Resolved.Name, o.Name, []string{firstTask}))
	}
	return false
}

// A completed request only holds the slot for the hand-off to a job.
// A new identity waiting for an operator's grant need not stall other work.
func (e *Engine) pendingHandoff(s *State, o *Operation, now time.Time) bool {
	m := s.Machines[o.Name]
	if m == nil || m.Generation != o.Generation || m.Phase != "ready" ||
		now.Sub(lastEvent(o)) > 5*time.Minute || now.Sub(m.Observed) > 5*time.Minute ||
		m.PresenceUntil != nil && !now.Before(*m.PresenceUntil) {
		return false
	}
	if o.Action == "verify" {
		return true
	}
	if e.Policy.Workloads.granted(Job{Mode: o.Workload, JobReply: JobReply{JobIdentity: jobIdentity(m, o.JobID)}}) {
		return true
	}
	return o.Workload != "thread" && e.boundPoolRequest(o)
}

// Drop the marker in the same commit that records a job or ends its claim.
// Keep it on a blocked operation so that Resume rechecks the right limit.
func (e *Engine) releaseReservations(s *State) {
	for _, o := range s.Operations {
		if o.Workload == "" {
			continue
		}
		if _, sent := s.Jobs[o.JobID]; sent || terminal(o) && (o.Status != "completed" || !e.pendingHandoff(s, o, e.now())) {
			o.Workload = ""
		}
	}
}

// A smaller limit must not deadlock two admitted clients. Committed effects
// and completed hand-offs precede queued creations. Break ties deterministically.
func reservationBefore(a, b *Operation) bool {
	committed := func(o *Operation) bool {
		return o.Status == "completed" || o.Pending != nil && !isPreflight(o.Pending.Action) || !preflightDone(o)
	}
	if committed(a) != committed(b) {
		return committed(a)
	}
	return a.Created.Before(b.Created) || a.Created.Equal(b.Created) && a.ID < b.ID
}

// New requests see all reservations. An existing request sees only the
// reservations ahead of it. A job is counted exactly once during hand-off.
func (e *Engine) executorUsage(s *State, mode string, claim *Operation) int {
	n := s.activeJobs(mode)
	for _, o := range s.Operations {
		if o == claim || claim != nil && claim.Workload == mode && !reservationBefore(o, claim) {
			continue
		}
		if _, sent := s.Jobs[o.JobID]; sent {
			continue
		}
		if reserved := e.reservationMode(o); reserved != mode && reserved != legacyReservation {
			continue
		}
		switch o.Status {
		case "running", "queued":
			n++
		case "uncertain", "blocked":
			if o.Pending != nil || !preflightDone(o) {
				n++
			}
		case "completed":
			if e.pendingHandoff(s, o, e.now()) {
				n++
			}
		}
	}
	return n
}

// A resumed operation can encounter a newly occupied executor or a reduced
// policy limit. Recheck before spending anything. Always reconcile past effects.
func (e *Engine) waitForExecutor(s *State, o *Operation) bool {
	if o.Pending != nil {
		return false
	}
	if o.Workload == "" {
		switch e.reservationMode(o) {
		case "":
			return false
		case legacyReservation:
			if !preflightDone(o) {
				return false // finish reconciling a purchase already made
			}
			o.set("blocked", "workload_mode_required", e.now())
			return true
		case "compute":
			o.Workload = "compute"
			if !s.validReservation(o) {
				o.Workload = ""
				o.set("blocked", "workload_mode_required", e.now())
				return true
			}
		}
	}
	if !preflightDone(o) {
		return false
	}
	if e.executorUsage(s, o.Workload, o) < e.jobDriver(o.Workload).Limit {
		return false
	}
	o.set("queued", "executor_full", e.now())
	return true
}

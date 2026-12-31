package control

import "slices"

// refusal is why one machine cannot take a job now. Zero refuses nothing.
// Higher values are harder to clear, so that a missing grant or a closed
// generation is never reported as something that a wait could solve.
type refusal int

const (
	notRefused refusal = iota
	refusedStale
	refusedOccupied
	refusedUnauthorized
	refusedUnusable
	refusedCleaning
)

// ReuseExclusions explains a refused reuse plan with counts alone. Each
// candidate is counted once, under its hardest refusal. The recommendation is
// neither a permission nor a promise that the next plan finds capacity.
type ReuseExclusions struct {
	Candidates     int    `json:"candidates"`
	Occupied       int    `json:"occupied,omitempty"`
	Cleanup        int    `json:"cleanup,omitempty"`
	Stale          int    `json:"staleObservation,omitempty"`
	Unauthorized   int    `json:"unauthorized,omitempty"`
	ExecutorBusy   int    `json:"executorBusy,omitempty"`
	Other          int    `json:"other,omitempty"`
	Recommendation string `json:"recommendation"`
}

// reuseChecks is the whole decision about one target, in evaluation order.
// reusableTarget stops at the first refusal. Only a refused plan reads on.
func (e *Engine) reuseChecks(s *State, p *CloudPool, m *Machine, id string, args []string) []func() refusal {
	refuse := func(bad bool, why refusal) refusal {
		if bad {
			return why
		}
		return notRefused
	}
	return []func() refusal{
		func() refusal {
			return s.jobRefusal(m, p.Profile, e.now(), func(o *Operation) bool {
				return warmMember(s, m) != nil && e.warmFollows(s, o)
			})
		},
		func() refusal { return e.warmRefusal(s, m, p.Profile, warmMember(s, m)) },
		func() refusal { return refuse(!m.Managed || m.Provider != "anthropic", refusedUnusable) },
		// A dedicated generation goes with its own job. Waiting never frees it.
		func() refusal { return refuse(s.heldForAnotherJob(m, id), refusedUnusable) },
		func() refusal { return e.profileRefusal(s, m) },
		func() refusal { return refuse(!e.warmReusable(s, m), refusedUnusable) },
		func() refusal {
			claim := e.warmClaim(s, m)
			return refuse(claim != "" && claim != id, refusedOccupied)
		},
		func() refusal {
			j := Job{Mode: "compute", Profile: p.Profile, Intent: cloudIntent(p.Profile, m.Name, args),
				Adapter: e.Policy.Workloads.Compute.SHA, JobReply: JobReply{JobIdentity: jobIdentity(m, id)}}
			switch {
			case e.jobAllowed(j) || e.warmAdmission(s, j):
				return notRefused
			case e.warmBound(s, j):
				return refusedStale // The grant holds. Another check says what is missing.
			}
			return refusedUnauthorized
		},
	}
}

// Even successful projects and migrations retire this generation from the
// reserve. An outstanding submit or reservation can still be refused before
// use. An ordinary lookup that lost its response cannot prove such a refusal.
func (e *Engine) canReturnToReserve(s *State, m *Machine) bool {
	for _, l := range s.Migrations {
		if l.Machine.Name == m.Name && l.active() {
			return false
		}
	}
	for _, j := range s.Jobs {
		if j.Name == m.Name && j.Generation == m.Generation && j.active() {
			if j.Status == "uncertain" && (j.Reason == "submission_pending" || j.Authority != "") {
				continue
			}
			// Check the best possible result on a copy, never the saved job.
			zero := 0
			j.Status, j.ExitCode = "succeeded", &zero
			if !e.leftClean(j) {
				return false
			}
		}
	}
	return true
}

// reuseCandidates lists the known generations that the pool policy names for
// this task, including members of its reserve that cannot take work now. An
// archive outside the pool, an unfinished creation or a name without a
// recorded generation is not a candidate.
func (e *Engine) reuseCandidates(s *State, p *CloudPool, args []string) []*Machine {
	names := slices.Clone(p.Targets)
	w := e.Policy.Warm
	if (p.UseWarmProjects || p.UseWarm && slices.Equal(args, []string{firstTask})) && w.Valid() && w.Profile == p.Profile {
		ops, _ := w.warmCreations(s)
		for _, c := range ops {
			if c.Status == "completed" && warmOwned(s, c) != nil && !slices.Contains(names, c.Name) {
				names = append(names, c.Name)
			}
		}
	}
	var known []*Machine
	for _, name := range names {
		if m := s.Machines[name]; m != nil && m.Profile.Name == p.Profile {
			known = append(known, m)
		}
	}
	return known
}

// reuseExclusions reads the snapshot that refused the plan. It writes nothing
// and calls no provider.
func (e *Engine) reuseExclusions(s *State, p *CloudPool, id string, args []string) *ReuseExclusions {
	active, limit := e.executorUsage(s, "compute", nil), e.Policy.Workloads.Compute.Limit
	full := !e.Simulated && limit > 0 && active >= limit
	r := &ReuseExclusions{}
	var passive, renew, checkWake bool
	for _, m := range e.reuseCandidates(s, p, args) {
		worst := notRefused
		for _, check := range e.reuseChecks(s, p, m, id, args) {
			worst = max(worst, check())
		}
		if p.UseWarmProjects && !e.projectGranted(m) {
			worst = max(worst, refusedUnauthorized)
		}
		r.Candidates++
		switch worst {
		case notRefused:
			if !full {
				return nil // A deadline passed since the refusal. A new plan is needed.
			}
			r.ExecutorBusy++
		case refusedStale:
			r.Stale++
			switch {
			case m.Phase == "degraded" && m.Reason == "boot_changed":
				// A standalone verify quarantines the changed boot. Only
				// the fixed task can use a wake and its conditional repair.
				if slices.Equal(args, []string{firstTask}) && warmMember(s, m) != nil && e.canCheckWarm(s, m) {
					checkWake = true
				}
			case m.Phase == "ready" && e.presenceEnabled() && warmMember(s, m) != nil:
				passive = true
			case m.Profile.Peers != "":
				// The mesh can restore links, not the underlying machine.
				// A standalone verify is not supported on these profiles.
				if m.Phase == "ready" && (e.Simulated || pinned(e.Policy.Mesh)) &&
					s.jobEligible(m, p.Profile, e.now()) && e.profileRefusal(s, m) == refusedStale {
					passive = true
				}
			case !renew:
				plan, err := e.plan(s, Request{Action: "verify", ID: id, Name: m.Name, Generation: m.Generation})
				renew = err == nil && len(plan.Obstacles) == 0
			}
		case refusedOccupied:
			r.Occupied++
		case refusedUnauthorized:
			r.Unauthorized++
		case refusedCleaning:
			r.Cleanup++
		default:
			r.Other++
		}
	}
	if checkWake && !renew {
		// Consult the pool's actual verification plan once. A changed
		// boot needs an approved wake on this request, not just a verify.
		if req, ok := e.warmCheck(s, id); ok && req.WakePolicy != "" {
			plan, err := e.plan(s, req)
			renew = err == nil && len(plan.Obstacles) == 0
		}
	}
	switch {
	case r.Occupied+r.ExecutorBusy > 0 || passive || full && renew:
		// A proof bought while the executor is full may expire unused.
		r.Recommendation = "wait"
	case renew:
		r.Recommendation = "renew_proof"
	case r.Unauthorized+r.Stale > 0:
		r.Recommendation = "request_authorization"
	default:
		r.Recommendation = "stop"
	}
	return r
}

package control

import (
	"slices"
	"time"
)

// warm-repair-v1 is a promise of in-place recovery and verification without
// a billable turn. Neither action may start a new VM or change the boot.
const warmRepair = "warm-repair-v1"

func warmMember(s *State, m *Machine) *Operation {
	if m != nil && m.Managed && m.Provider == "anthropic" {
		ops, _ := new(WarmPolicy).warmCreations(s)
		for _, c := range ops {
			if warmOwned(s, c) == m {
				return c
			}
		}
	}
	return nil
}

// Bind both steps to the same approval, adapter, machine and boot. An old
// generation cannot acquire a fresh attempt by changing policy or adapter.
func (e *Engine) repairRequest(s *State, m *Machine, verify bool) Request {
	p, d := e.Policy.Warm, e.Policy.Providers["anthropic"]
	if !p.Valid() || p.Drain || !slices.Contains(d.Supports, warmRepair) ||
		!slices.Contains(d.Supports, warmPresence) || !slices.Contains(d.Supports, "recover") {
		return Request{}
	}
	c := warmMember(s, m)
	if c == nil || c.Status != "completed" || m.ExternalID == "" || m.EnvironmentID == "" || m.BootID == "" ||
		!m.Profile.AutoRecover || m.Profile.Peers != "" || needsIntegration(m.Profile, m.Provider) ||
		s.busy(m.Name) || s.heldForAnotherJob(m, "") || hasRelatedLink(s, m.Name) || duplicateResource(s, m) ||
		e.warmClaim(s, m) != "" || e.warmTaint(s, m) != "" {
		return Request{}
	}
	now := e.now()
	if !now.Before(warmBorn(c).Add(time.Duration(p.MaxAgeSeconds-p.RetireBeforeSeconds)*time.Second - p.turnover())) {
		return Request{}
	}
	if verify {
		if m.Phase != "verifying" {
			return Request{}
		}
	} else if m.Phase != "degraded" || m.Reason != "t3_stopped" || m.Observed.After(now) ||
		m.PresenceUntil == nil || !m.PresenceUntil.After(now) || m.PresenceUntil.After(m.Observed.Add(time.Minute)) {
		return Request{}
	}
	want, bad, err := e.warmProfile(p)
	if err != nil || len(bad) != 0 || !want.AutoRecover || outdated(m.Profile, want) || !e.profileApproved(s, m) {
		return Request{}
	}
	return Request{ID: "warm-repair-" + hash([]any{m.Name, m.Generation}), Action: "recover",
		Name: m.Name, Generation: m.Generation, WakePolicy: hash([]any{warmRepair, p, d, m.Endpoint, m.BootID, m.Profile.Digest})}
}

func (e *Engine) warmRepairStep(s *State, r *WarmReport) *warmStep {
	for _, v := range r.Machines {
		if v.State == warmBroken && v.Reason == "t3_stopped" {
			req := e.repairRequest(s, s.Machines[v.Name], false)
			if req.ID != "" && s.Operations[req.ID] == nil {
				return &warmStep{WarmAction{Kind: "repair", ID: req.ID, Name: v.Name, Generation: v.Generation, Why: v.Reason}, req}
			}
		}
	}
	return nil
}

func isWarmRepair(o *Operation) bool {
	return o.Action == "recover" && o.WakePolicy != ""
}

// Check immediately before each external call, including after a queue wait
// or a manager takeover. A pending action can only be inspected.
func (e *Engine) withdrawRepair(s *State, o *Operation) bool {
	m := s.Machines[o.Name]
	current, err := e.cloudCurrent(e.Policy.CloudPool)
	if err == nil {
		req := current.repairRequest(s, m, o.Index > 0)
		if req.ID == o.ID && req.WakePolicy == o.WakePolicy && req.Generation == o.Generation {
			return false
		}
	}
	if m != nil && m.Generation == o.Generation && o.Index > 0 && m.Phase == "verifying" {
		m.Phase, m.Reason = "blocked", "warm_repair_withdrawn"
	}
	o.set("failed", "warm_repair_withdrawn", e.now())
	return true
}

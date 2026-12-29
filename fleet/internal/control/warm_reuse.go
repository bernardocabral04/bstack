package control

import (
	"slices"
	"time"
)

// Why a machine of the reserve can never take more work. Both are read from
// recorded jobs, leases and operations, so a restart, a new scheduler or a new proof of
// the server cannot clear them. Only the end of the generation does.
const (
	warmDirty   = "cleanup_unproven"
	warmForeign = "foreign_use"
)

// The page may still show the end of a Fleet turn as busy after its receipt.
const warmSettle = 5 * time.Minute

// leftClean reports whether a finished job proves that nothing of it stays on
// the machine. The bundled adapter prints the result of the fixed task only
// after its temporary repository was removed, and any failure hides it. No
// other command, exit code or adapter gives that proof.
func (e *Engine) leftClean(j Job) bool {
	if j.Status == "blocked" && j.ExitCode == nil {
		return true // Refused at admission. A lost or later refusal stays uncertain.
	}
	args := []string{firstTask}
	return j.Mode == "compute" && j.Status == "succeeded" && j.ExitCode != nil && *j.ExitCode == 0 &&
		(j.Intent == cloudIntent(j.Profile, j.Name, args) || j.Intent == hash([]any{j.Mode, j.Profile, j.Name, args})) &&
		(e.Simulated || j.ReceiptID != "" && j.Adapter != "" && j.Adapter == e.Policy.Providers["anthropic"].SHA)
}

// warmTaint returns why this generation is quarantined, or nothing. Work still
// active is not judged here: it already keeps the machine.
func (e *Engine) warmTaint(s *State, m *Machine) string {
	for _, j := range s.Jobs {
		if j.Name == m.Name && j.Generation == m.Generation && !j.active() && !e.leftClean(j) {
			return warmDirty
		}
	}
	for _, l := range s.Migrations {
		// The destination is prepared while the lease is held, before a commit.
		if l.Machine.Name == m.Name && !l.active() {
			return warmDirty
		}
	}
	for _, o := range s.Operations {
		if o.Action == "health" && o.Name == m.Name && o.Generation == m.Generation && o.Status == "failed" && o.Reason == "busy" && !s.fleetTurn(m, lastEvent(o)) {
			return warmForeign
		}
	}
	return ""
}

// fleetTurn reports whether a turn of this controller explains activity at t.
func (s *State) fleetTurn(m *Machine, t time.Time) bool {
	near := func(end time.Time) bool { return !end.After(t) && t.Sub(end) < warmSettle }
	for _, j := range s.Jobs {
		if j.Name == m.Name && j.Generation == m.Generation && near(j.Updated) {
			return true
		}
	}
	for _, o := range s.Operations {
		if o.Name == m.Name && o.Generation == m.Generation && o.Action != "health" && !isMesh(o.Action) && near(lastEvent(o)) {
			return true
		}
	}
	return false
}

// warmReusable is the check for paths that do not go through WarmCandidates,
// such as an explicit workload grant. It holds even after the policy section is
// withdrawn. Machines outside the reserve are not its concern.
func (e *Engine) warmReusable(s *State, m *Machine) bool {
	if m == nil {
		return false
	}
	ops, _ := new(WarmPolicy).warmCreations(s)
	return !slices.ContainsFunc(ops, func(o *Operation) bool {
		own := warmOwned(s, o)
		return own != nil && own.Name == m.Name && own.Generation == m.Generation
	}) || e.warmTaint(s, m) == ""
}

// warmClaim names the job that paid for the current proof of this machine and
// was not dispatched yet. The claim ends with the proof.
func (e *Engine) warmClaim(s *State, m *Machine) string {
	for _, o := range s.Operations {
		if o.Action == "verify" && o.JobID != "" && o.Status == "completed" && o.Name == m.Name && o.Generation == m.Generation && e.now().Sub(lastEvent(o)) <= 5*time.Minute {
			if _, sent := s.Jobs[o.JobID]; !sent {
				return o.JobID
			}
		}
	}
	return ""
}

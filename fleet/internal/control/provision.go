package control

import (
	"slices"

	"fleet/internal/profile"
)

// A live creation starts with read-only checks. The provider adapter confirms
// its configuration, the profile and its own journal; the integrations
// verifier confirms that its private policy can prove the profile on a machine
// with this name and generation. Nothing is created, sent or reserved remotely,
// so a refusal releases the local reservation and spends no VM or turn.
const (
	stagePreflight             = "preflight"
	stageIntegrationsPreflight = "integrations-preflight"
)

func isPreflight(stage string) bool {
	return stage == stagePreflight || stage == stageIntegrationsPreflight
}

// withPreflight prefixes the steps of a live creation. Simulation keeps its
// historical step list. Machines adopted through `add` use the host adapter,
// which has no preflight action.
func (e *Engine) withPreflight(p Plan) Plan {
	if e.Simulated || p.Action != "create" || len(p.Steps) == 0 || p.Steps[0] != "create" {
		return p
	}
	steps := []string{stagePreflight}
	if needsIntegration(p.Resolved, p.Provider) {
		steps = append(steps, stageIntegrationsPreflight)
	}
	p.Steps = append(steps, p.Steps...)
	return p
}

// turnScoped lists what a Codex task cannot provide. The task ends with its
// turn: nothing remains for the integrations verifier to reach afterwards.
func (e *Engine) turnScoped(p profile.Profile, provider string) []string {
	if e.Simulated || provider != "openai" || !needsIntegration(p, provider) {
		return nil
	}
	return []string{"integration_turn_scoped"}
}

// ProvisionPreview is the dry-run of a creation as Submit will run it:
// preflight stages included and turn-scoped refusals applied. It writes nothing
// and calls no adapter.
func (e *Engine) ProvisionPreview(r Request) (Plan, error) {
	p, err := e.Preview(r)
	if err != nil {
		return p, err
	}
	return e.amend(p), nil
}

// Automatic selection already checked turn scope before comparing costs.
func (e *Engine) amend(p Plan) Plan {
	if p.Action == "create" && p.Excluded == nil {
		p.Obstacles = append(p.Obstacles, e.turnScoped(p.Resolved, p.Provider)...)
		slices.Sort(p.Obstacles)
	}
	return e.withPreflight(p)
}

// preflightDone reports whether every completed step was a read-only check,
// so the operation can still be cancelled without reconciliation.
func preflightDone(o *Operation) bool {
	for _, s := range o.Steps[:min(o.Index, len(o.Steps))] {
		if !isPreflight(s) {
			return false
		}
	}
	return true
}

// acceptPreflight records a read-only answer. Anything but a clean `ok`
// releases the reservation: nothing exists remotely, and resume reserves again
// and repeats the same check with the same request ID.
func (e *Engine) acceptPreflight(s *State, o *Operation, r Reply) {
	now := e.now()
	o.Pending = nil
	clean := r.ExternalID == "" && r.EnvironmentID == "" && r.BootID == "" && !r.Verified
	if r.Status == "ok" && clean {
		o.Index++
		return
	}
	if m := s.Machines[o.Name]; m != nil && m.Phase == "reserved" && m.Generation == o.Generation && m.ExternalID == "" {
		delete(s.Machines, o.Name)
		s.Generations[o.Name]--
	}
	status, reason := r.Status, r.Reason
	if status == "ok" || status == "uncertain" {
		// A read-only check has no unknown effect. Report it as not proven.
		status, reason = "blocked", "preflight_inconclusive"
	}
	if reason == "" {
		reason = "preflight_" + status
	}
	who := "provider"
	if o.Stage == stageIntegrationsPreflight {
		who = "integrations"
	}
	o.Obstacles = append(slices.DeleteFunc(o.Obstacles, func(x string) bool { return x == who+":"+reason }), who+":"+reason)
	o.set(status, reason, now)
}

package control

import (
	"path/filepath"
	"slices"

	"fleet/internal/profile"
)

const providerTurnUnconfirmed = "provider_turn_unconfirmed"

// Neither the official CLI nor the hybrid launcher can prove the selected
// model and included usage for a new turn. A local cost and a driver digest
// cannot fill that gap. The dedicated Ardia owner has its own admission.
func (e *Engine) unconfirmedTurnDriver(d Driver) bool {
	if e.Simulated {
		return false
	}
	switch filepath.Base(d.Path) {
	case "fleet-anthropic", "fleet-anthropic-cli", "fleet-openai", "fleet-openai-cli":
		return true
	}
	return false
}

// Only actions known to require a new turn belong here. The adapter also
// checks at the point of emission, where the journal can distinguish a new
// prompt from a lookup, a verified prior result or an archive without a turn.
func (e *Engine) newProviderTurn(provider, action string) bool {
	if !e.unconfirmedTurnDriver(e.Policy.Providers[provider]) {
		return false
	}
	switch action {
	case "create", "recover":
		return true
	case "apply", "verify", "wake":
		return provider == "anthropic"
	}
	return false
}

func (e *Engine) admissionObstacles(p profile.Profile, provider, action string) ([]string, []string) {
	bad, warn := e.obstacles(p, provider)
	if e.newProviderTurn(provider, action) {
		bad = append(bad, providerTurnUnconfirmed)
		slices.Sort(bad)
	}
	return bad, warn
}

// A draft from an earlier version can have a local reservation even if it
// never reached create. Release only this operation's preflight reservation.
// In particular, never infer "unsent" from a missing provider identifier.
func (e *Engine) stopNewTurn(s *State, o *Operation) bool {
	if o.Receipt != nil || !e.newProviderTurn(o.Provider, o.Action) || !preflightDone(o) ||
		o.Pending != nil && !isPreflight(o.Pending.Action) {
		return false
	}
	if o.Action == "create" {
		_, sent := o.sent("create")
		if m := s.Machines[o.Name]; m != nil && !sent && m.Managed && m.Generation == o.Generation && m.Generation > 0 &&
			m.Provider == o.Provider && m.Phase == "reserved" && m.ExternalID == "" && m.EnvironmentID == "" && m.BootID == "" && s.Generations[o.Name] == o.Generation {
			delete(s.Machines, o.Name)
			s.Generations[o.Name]--
		}
	}
	o.Pending = nil
	if !slices.Contains(o.Obstacles, providerTurnUnconfirmed) {
		o.Obstacles = append(o.Obstacles, providerTurnUnconfirmed)
	}
	o.set("blocked", providerTurnUnconfirmed, e.now())
	return true
}

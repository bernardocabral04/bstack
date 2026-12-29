package control

import (
	"slices"

	"fleet/internal/profile"
)

// CloudReport describes local eligibility for a new automatic creation.
// It is neither evidence of remote access nor permission to retry a request.
type CloudReport struct {
	Profile   string           `json:"profile"`
	Digest    string           `json:"digest"`
	Budget    int              `json:"budgetCents"`
	Reserved  int              `json:"reservedCents"`
	Selected  string           `json:"selected,omitempty"`
	Providers []CloudCandidate `json:"providers"`
}

type CloudCandidate struct {
	Provider  string   `json:"provider"`
	Scope     string   `json:"scope"`
	Mode      string   `json:"mode"`
	Cost      *int     `json:"costCents"`
	Limit     int      `json:"limit"`
	Used      int      `json:"used"`
	Uncertain int      `json:"uncertainOperations"`
	Cleanup   int      `json:"cleanupPending"`
	Obstacles []string `json:"obstacles"`
	Warnings  []string `json:"warnings"`
}

// CloudDoctor deliberately avoids readSource, which can contact a remote
// witness. A local copy alone cannot attest to the current replicated head.
func (e *Engine) CloudDoctor(file, name string) (CloudReport, error) {
	if e.remoteManager() || e.Policy.Replica != nil {
		return CloudReport{}, ErrPolicy
	}
	p, err := profile.Load(file, name)
	if err != nil {
		return CloudReport{}, ErrInput
	}
	if p.Revision == "approved" {
		p.Revision = e.Policy.Revision
	}
	s, err := e.Read()
	if err != nil {
		return CloudReport{}, err
	}
	report := e.cloudCandidates(s, p)
	for i := range report.Providers {
		c := &report.Providers[i]
		for _, op := range s.Operations {
			if op.Provider == c.Provider && !terminal(op) {
				if op.Status == "uncertain" {
					c.Uncertain++
				}
				if op.Stage == "cleanup_pending" {
					c.Cleanup++
				}
			}
		}
	}
	return report, nil
}

func (r CloudReport) exclusions() map[string][]string {
	out := map[string][]string{}
	for _, c := range r.Providers {
		if len(c.Obstacles) > 0 {
			out[c.Provider] = c.Obstacles
		}
	}
	return out
}

// Share the automatic creation rules with admission and dry-run. In particular
// exclude turn-scoped providers before comparing prices or the remaining budget.
func (e *Engine) cloudCandidates(s *State, p profile.Profile) CloudReport {
	r := CloudReport{Profile: p.Name, Digest: p.Digest, Budget: e.Policy.Budget, Reserved: spent(s)}
	best := 0
	for _, provider := range []string{"anthropic", "openai"} {
		d, configured := e.Policy.Providers[provider]
		c := CloudCandidate{Provider: provider, Scope: "session", Mode: d.Mode, Cost: d.Cost, Used: used(s, provider), Limit: d.Limit}
		if provider == "openai" {
			c.Scope = "turn"
		}
		c.Obstacles, c.Warnings = e.obstacles(p, provider)
		c.Obstacles = append(c.Obstacles, e.turnScoped(p, provider)...)
		if !configured {
			c.Mode = "unconfigured"
		} else {
			if d.Mode != "automatic" {
				c.Obstacles = append(c.Obstacles, "not_automatic")
			}
			if c.Used >= d.Limit {
				c.Obstacles = append(c.Obstacles, "capacity")
			}
		}
		if c.Cost != nil && *c.Cost > r.Budget-r.Reserved && !slices.Contains(c.Obstacles, "budget_exceeded") {
			c.Obstacles = append(c.Obstacles, "budget_exceeded")
		}
		slices.Sort(c.Obstacles)
		if configured && len(c.Obstacles) == 0 && c.Cost != nil && (r.Selected == "" || *c.Cost < best) {
			r.Selected, best = provider, *c.Cost
		}
		r.Providers = append(r.Providers, c)
	}
	return r
}

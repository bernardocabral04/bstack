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
	Reuse     ReuseReport      `json:"reuse"`
	// Only a policy with a cloud pool sets this. It never affects Selected.
	Pool *CloudPoolReport `json:"cloudPool,omitempty"`
}

// ReuseReport counts distinct existing generations for at least one approved
// task. It neither names those tasks nor reserves a slot for a particular one.
type ReuseReport struct {
	State string `json:"state"`
	Ready int    `json:"ready"`
	Slots int    `json:"slots"`
}

type CloudCandidate struct {
	Provider           string   `json:"provider"`
	Scope              string   `json:"scope"`
	Mode               string   `json:"mode"`
	Cost               *int     `json:"costCents"`
	Limit              int      `json:"limit"`
	Used               int      `json:"used"`
	Uncertain          int      `json:"uncertainOperations"`
	Cleanup            int      `json:"cleanupPending"`
	CleanupActive      int      `json:"cleanupActive"`
	ArchivedUnverified int      `json:"archivedUnverified"`
	Obstacles          []string `json:"obstacles"`
	Warnings           []string `json:"warnings"`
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
	report.Reuse = e.reuseReport(s, p)
	report.Pool = e.poolReport(s, p)
	for i := range report.Providers {
		c := &report.Providers[i]
		for _, op := range s.Operations {
			if op.Provider == c.Provider && !terminal(op) {
				if op.Status == "uncertain" {
					c.Uncertain++
				}
				if op.Stage == "cleanup_pending" {
					c.Cleanup++
					m := s.Machines[op.Name]
					if m != nil && m.Provider == c.Provider && m.Generation == op.Generation &&
						op == retirement(s, m) && e.MachineView(s, m).ReleaseState == "archived_unverified" {
						c.ArchivedUnverified++
					} else {
						c.CleanupActive++
					}
				}
			}
		}
	}
	return report, nil
}

func (e *Engine) reuseReport(s *State, profile profile.Profile) ReuseReport {
	p := e.Policy.CloudPool
	switch {
	case p == nil:
		return ReuseReport{State: "not_configured"}
	case !p.valid():
		return ReuseReport{State: "invalid_policy"}
	case p.Profile != profile.Name:
		return ReuseReport{State: "profile_mismatch"}
	case p.turn():
		return ReuseReport{State: "turn_scoped"}
	case e.unconfirmedTurnDriver(e.Policy.Workloads.Compute):
		return ReuseReport{State: providerTurnUnconfirmed}
	}
	ready := make(map[string]bool)
	for _, cmd := range p.Commands {
		args, _, dedicated := p.task(cmd)
		if dedicated {
			continue
		}
		if _, err := e.projectSource("compute", args); err != nil {
			continue
		}
		for _, name := range e.poolTargets(s, p, args) {
			m := s.Machines[name]
			if !ready[name] && m != nil && m.Profile.Digest == profile.Digest && e.reusableTarget(s, p, name, "", args) {
				ready[name] = true
			}
		}
	}
	r := ReuseReport{State: "ready_capacity_required", Ready: len(ready)}
	if r.Ready == 0 {
		return r
	}
	r.State, r.Slots = "ready", r.Ready
	if !e.Simulated {
		r.Slots = min(r.Ready, max(0, e.Policy.Workloads.Compute.Limit-e.executorUsage(s, "compute", nil)))
		if r.Slots == 0 {
			r.State = "compute_full"
		}
	}
	return r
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
		c.Obstacles, c.Warnings = e.admissionObstacles(p, provider, "create")
		if provider == "openai" && !e.Simulated && ardiaDriver(d) {
			// A pool-only controller cannot be selected by a generic create.
			c.Obstacles = append(c.Obstacles, "ardia_pool_required")
			if why := e.ownerObstacle(p); why != "" {
				c.Obstacles = append(c.Obstacles, why)
			}
		}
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

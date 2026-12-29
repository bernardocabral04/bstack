package fleet

import "time"

type Plan struct {
	Task      string `json:"task"`
	Preferred string `json:"preferred"`
	Fallback  string `json:"fallback,omitempty"`
}

func PlanRoute(task, local string, urgent bool) (Plan, bool) {
	return planRoute(task, local, urgent, defaultRoles)
}

func (i Inventory) Plan(task string, urgent bool) Plan {
	roles := i.Roles
	if roles == nil {
		roles = defaultRoles
	}
	p, _ := planRoute(task, i.Local, urgent, roles)
	return p
}

func planRoute(task, local string, urgent bool, roles map[string]string) (Plan, bool) {
	p := Plan{Task: task}
	switch task {
	case "normal":
		p.Preferred = local
	case "desktop", "ios":
		p.Preferred = roles["desktop"]
	case "tests", "build", "audit", "long", "scheduled":
		p.Preferred = roles["heavy"]
		if urgent && task != "scheduled" && local != p.Preferred {
			p.Fallback = local
		}
	default:
		return Plan{}, false
	}
	return p, true
}

type Reason struct {
	Machine string `json:"machine"`
	Code    string `json:"code"`
}

type Decision struct {
	Action  string   `json:"action"`
	Target  *string  `json:"target"`
	Reasons []Reason `json:"-"`
}

// Decide is deterministic for a fixed snapshot and clock. Normal work stays
// local without probing capacity. No recommendation reserves resources.
func (s Snapshot) Decide(p Plan, now time.Time) Decision {
	d := Decision{Action: "wait", Reasons: []Reason{}}
	if s.Local == "" {
		d.Reasons = append(d.Reasons, Reason{Code: "unknown_origin"})
		return d
	}
	if p.Preferred == "" {
		d.Reasons = append(d.Reasons, Reason{Code: "missing_role"})
	}
	for _, name := range []string{p.Preferred, p.Fallback} {
		if name == "" {
			continue
		}
		if p.Task != "normal" {
			o := s.Observations[name]
			if code := s.Check(name, o, now); code != "" {
				d.Reasons = append(d.Reasons, Reason{name, code})
				continue
			}
			if len(o.Blockers) > 0 {
				for _, blocker := range o.Blockers {
					d.Reasons = append(d.Reasons, Reason{name, blocker})
				}
				continue
			}
		}
		d.Action = "remote"
		if name == s.Local {
			d.Action = "local"
		}
		d.Target = &name
		break
	}
	return d
}

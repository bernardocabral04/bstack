package control

import (
	"slices"
	"time"
)

// warmWindow bounds what the reserve may spend by itself. The budget already
// limits what exists at once. Without this, every confirmed release would let
// the same money buy another machine for as long as the rotation runs.
const warmWindow = 24 * time.Hour

// WarmCost is what the policy declares, never an invoice.
type WarmCost struct {
	Basis  string `json:"basis"`     // always "declared": no value here was billed
	Unit   *int   `json:"unitCents"` // null while unknown
	Budget int    `json:"budgetCents"`
	Peak   *int   `json:"peakCents"` // maxMachines at the current price
	// Reserved covers every machine not proven gone. Unreleased is the part of
	// it held by archived sessions.
	Reserved   int `json:"reservedCents"`
	Unreleased int `json:"unreleasedCents"`
	// All creations sent in the window, including those released since.
	Day     int `json:"last24hCents"`
	Created int `json:"last24hCreations"`
	// The part of Created that maxCreationsPerDay limits: a task of another
	// provider ends with its turn and is no machine.
	CloudCreated int `json:"last24hMachines"`
}

// WarmRotation tells before the first creation what would stop the rotation.
// It is a forecast: none of these obstacles stops the reserve from filling.
type WarmRotation struct {
	Obstacles []string `json:"obstacles"`
	PerDay    int      `json:"replacements24h"`
	Cents     *int     `json:"replacements24hCents"`
}

// sent returns when the provider may first have acted on this stage. A refused
// attempt did nothing. One without an answer counts until proven otherwise.
func (o *Operation) sent(stage string) (time.Time, bool) {
	var at time.Time
	unknown := false
	for _, v := range o.Events {
		if v.Stage != stage {
			continue
		}
		switch v.Status {
		case "running":
			if at.IsZero() {
				at = v.At
			}
		case "blocked", "failed":
			if !unknown {
				at = time.Time{}
			}
		default:
			unknown = !at.IsZero()
		}
	}
	return at, !at.IsZero()
}

func isWarmCreation(o *Operation) bool {
	return o.Action == "create" && o.JobIntent == warmIntent(o.ID, o.Name, o.Request.Profile)
}

// daySpent adds the creations paid within the window. Operations are never
// deleted, so neither a release nor a restart can lower it.
func (e *Engine) daySpent(s *State) (cents int, paid []*Operation) {
	from := e.now().Add(-warmWindow)
	for _, o := range s.Operations {
		if at, ok := o.sent("create"); ok && o.Action == "create" && at.After(from) {
			cents += o.Cost
			paid = append(paid, o)
		}
	}
	return cents, paid
}

// warmAfford reports whether the reserve may pay for one more creation, or else
// when enough of the earlier ones leave the window.
func (e *Engine) warmAfford(s *State, cost int) (bool, time.Time) {
	total, paid := e.daySpent(s)
	made, most := machinesMade(paid), 0
	if e.Policy.Warm != nil {
		most = e.Policy.Warm.MaxCreationsPerDay
	}
	fits := func() bool { return (cost == 0 || total+cost <= e.Policy.Budget) && (most == 0 || made < most) }
	if fits() {
		return true, time.Time{}
	}
	slices.SortFunc(paid, func(a, b *Operation) int {
		x, _ := a.sent("create")
		y, _ := b.sent("create")
		return x.Compare(y)
	})
	for _, o := range paid {
		total -= o.Cost
		if o.Provider == "anthropic" {
			made--
		}
		if fits() {
			at, _ := o.sent("create")
			return false, at.Add(warmWindow)
		}
	}
	return false, time.Time{} // One machine alone exceeds the budget.
}

func machinesMade(paid []*Operation) (n int) {
	for _, o := range paid {
		if o.Provider == "anthropic" {
			n++
		}
	}
	return n
}

func (e *Engine) warmForecast(s *State, p *WarmPolicy, own map[string]bool) (c WarmCost, r WarmRotation) {
	d := e.Policy.Providers["anthropic"]
	c = WarmCost{Basis: "declared", Unit: d.Cost, Budget: e.Policy.Budget, Reserved: spent(s)}
	day, paid := e.daySpent(s)
	c.Day, c.Created, c.CloudCreated = day, len(paid), machinesMade(paid)
	places, cents := p.MaxMachines, 0
	for _, m := range s.Machines {
		if m.Phase == "cleanup_pending" {
			c.Unreleased += m.Cost
		}
		if !own[m.Name] {
			cents += m.Cost
			if m.Provider == "anthropic" {
				places++
			}
		}
	}
	life := p.MaxAgeSeconds - p.RetireBeforeSeconds - int(p.turnover()/time.Second)
	r = WarmRotation{Obstacles: []string{}, PerDay: (p.MinReady*int(warmWindow/time.Second) + life - 1) / life}
	if p.MaxMachines == p.MinReady {
		r.Obstacles = append(r.Obstacles, "no_spare_place")
	}
	if places > d.Limit {
		r.Obstacles = append(r.Obstacles, "provider_limit")
	}
	if !e.Simulated && !slices.Contains(d.Supports, releaseProof) {
		r.Obstacles = append(r.Obstacles, "release_proof_missing")
	}
	if n := p.MaxCreationsPerDay; n > 0 && r.PerDay > n {
		r.Obstacles = append(r.Obstacles, "daily_creations")
	}
	if d.Cost == nil {
		r.Obstacles = append(r.Obstacles, "cost_unknown")
	} else {
		if *d.Cost == 0 && p.MaxCreationsPerDay == 0 && !e.Simulated {
			r.Obstacles = append(r.Obstacles, "cost_not_limiting")
		}
		peak, rotation := p.MaxMachines*(*d.Cost), r.PerDay*(*d.Cost)
		c.Peak, r.Cents = &peak, &rotation
		if cents+peak > e.Policy.Budget {
			r.Obstacles = append(r.Obstacles, "peak_budget")
		}
		if rotation > e.Policy.Budget {
			r.Obstacles = append(r.Obstacles, "daily_budget")
		}
	}
	slices.Sort(r.Obstacles)
	return c, r
}

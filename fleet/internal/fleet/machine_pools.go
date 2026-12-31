package fleet

import (
	"context"
	"errors"
	"fmt"
	"math"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"

	"fleet/executor"
	"fleet/internal/jsoncheck"
)

// MachinePools is local scheduling policy. A machine still has one identity,
// one set of limits and one executor regardless of how many pools include it.
type MachinePools struct {
	Pools  map[string]MachinePool `json:"pools"`
	Routes map[string][]string    `json:"routes,omitempty"`
	// SSH permission is never inferred from successful read-only inspection.
	RunFrom map[string][]string `json:"runFrom,omitempty"`
}
type MachinePool struct {
	Members  []string           `json:"members"`
	Strategy string             `json:"strategy"`
	Weights  map[string]float64 `json:"weights,omitempty"`
}

var ErrPool = errors.New("configuração de machine pools inválida")

func distinctKnown[T any](xs []string, allowed map[string]T) bool {
	seen := map[string]bool{}
	for _, x := range xs {
		if _, ok := allowed[x]; !ok || seen[x] {
			return false
		}
		seen[x] = true
	}
	return true
}

func (c MachinePools) Validate(inv Inventory) error {
	if c.Pools == nil {
		return ErrPool
	}
	for name, p := range c.Pools {
		if !validName.MatchString(name) || len(name) > 64 || p.Members == nil || !distinctKnown(p.Members, inv.Machines) {
			return ErrPool
		}
		switch p.Strategy {
		case "capacity", "least-loaded", "priority", "weighted", "affinity", "round-robin":
		default:
			return ErrPool
		}
		for n, w := range p.Weights {
			if p.Strategy != "weighted" || !slices.Contains(p.Members, n) || w <= 0 || w > 1000 {
				return ErrPool
			}
		}
	}
	for task, chain := range c.Routes {
		switch task {
		case "build", "tests", "audit", "long", "scheduled":
		default:
			return ErrPool
		}
		if len(chain) == 0 || !distinctKnown(chain, c.Pools) || slices.Contains(chain, "cloud") {
			return ErrPool
		}
	}
	for dst, src := range c.RunFrom {
		if _, ok := inv.Machines[dst]; !ok || !distinctKnown(src, inv.Machines) {
			return ErrPool
		}
	}
	return nil
}

// Policies are kept beside the inventory so an older Fleet can still read it.
func LoadMachinePools(home string, inv Inventory) (MachinePools, error) {
	var c MachinePools
	if inv.Roles == nil {
		return c, nil
	}
	dir := pathsFor(home).dir
	if ok, err := secureDir(dir, false); !ok || err != nil {
		return c, err
	}
	b, err := readPrivate(filepath.Join(dir, "machine-pools.json"))
	if err != nil || b == nil {
		return c, err
	}
	if !jsoncheck.Unique(b) || decodeOne(b, &c, true) != nil {
		return c, ErrPool
	}
	return c, c.Validate(inv)
}

type PoolMember struct {
	Name         string                `json:"name"`
	Blockers     []string              `json:"blockers"`
	Score        float64               `json:"score"`
	CanRun       bool                  `json:"canRun"`
	ProbeIssue   executor.ProbeIssue   `json:"probeIssue,omitempty"`
	ProbeTimeout executor.ProbeTimeout `json:"probeTimeout,omitempty"`
}
type PoolReport struct {
	Pool     string       `json:"pool"`
	Strategy string       `json:"strategy"`
	Members  []PoolMember `json:"members"`
	Target   string       `json:"target,omitempty"`
}

// Probe each unique member once. Never mix a snapshot with live readings.
func (s *Snapshot) InspectPool(home, source string, p MachinePool) {
	s.InspectPoolContext(context.Background(), home, source, p)
}

// InspectPoolContext propagates the waiting client's deadline to the SSH
// probes. Join all readers before the caller reuses the observations map.
func (s *Snapshot) InspectPoolContext(ctx context.Context, home, source string, p MachinePool) {
	// Collect missing names before starting writers. Fallback pools may overlap.
	var pending []string
	for _, n := range p.Members {
		if _, ok := s.Observations[n]; !ok {
			pending = append(pending, n)
		}
	}
	// Key by the requested name, not the identity asserted by the worker.
	// A wrong machine must remain an identity mismatch, not a lost probe.
	type reading struct {
		name        string
		observation Observation
	}
	results := make(chan reading, len(pending))
	for _, name := range pending {
		go func() {
			results <- reading{name, s.Inventory.inspect(ctx, home, name, source)}
		}()
	}
	for range pending {
		r := <-results
		s.Observations[r.name] = r.observation
	}
}

func poolBlockers(inv Inventory, name string, o Observation, now time.Time) []string {
	if code := inv.Check(name, o, now); code != "" {
		return []string{code}
	}
	if len(o.Blockers) > 0 {
		return o.Blockers
	}
	l := inv.Machines[name].Limits
	b := []string{}
	if o.Available < l.RAM {
		b = append(b, "RAM")
	}
	if o.Disk < l.Disk {
		b = append(b, "disco")
	}
	if o.Load >= float64(o.Cores)*l.Load {
		b = append(b, "carga")
	}
	if o.Jobs >= l.Jobs {
		b = append(b, "slots")
	}
	if inv.Roles["heavy"] == name && !o.Heavy {
		b = append(b, "heavy_missing")
	}
	return b
}

func (s Snapshot) member(c MachinePools, name string, now time.Time, run bool) PoolMember {
	m := PoolMember{Name: name, Blockers: poolBlockers(s.Inventory, name, s.Observations[name], now),
		ProbeIssue:   s.Observations[name].ProbeIssue(),
		ProbeTimeout: s.Observations[name].ProbeTimeout(),
		CanRun:       name == s.Local || slices.Contains(c.RunFrom[name], s.Local)}
	if run && !m.CanRun {
		m.Blockers = append(m.Blockers, "remote_run_disabled")
	}
	return m
}

// DirectRun checks only the requested inventory machine. It never ranks
// alternatives, consults a route or advances a pool cursor.
func (s Snapshot) DirectRun(c MachinePools, name string, now time.Time) PoolReport {
	m := s.member(c, name, now, true)
	report := PoolReport{Strategy: "machine", Members: []PoolMember{m}}
	if len(m.Blockers) == 0 {
		report.Target = name
	}
	return report
}

func (s Snapshot) RankPool(c MachinePools, name, prefer string, now time.Time, run bool, offset int, unpinned ...string) PoolReport {
	p := c.Pools[name]
	r := PoolReport{Pool: name, Strategy: p.Strategy, Members: []PoolMember{}}
	best := math.Inf(-1)
	for idx, n := range p.Members {
		o := s.Observations[n]
		m := s.member(c, n, now, run)
		if slices.Contains(unpinned, n) {
			m.ProbeIssue = ""
			m.ProbeTimeout = ""
			m.Blockers = []string{"receiver_not_pinned"}
			if run && !m.CanRun {
				m.Blockers = append(m.Blockers, "remote_run_disabled")
			}
		}
		if len(m.Blockers) == 0 {
			l := s.Machines[n].Limits
			free := float64(l.Jobs-o.Jobs) / float64(l.Jobs)
			cpu := 1 - o.Load/(float64(o.Cores)*l.Load)
			ram := min(1.0, (o.Available-l.RAM)/max(1.0, o.RAM-l.RAM))
			score := 0.45*free + 0.30*cpu + 0.25*ram
			switch p.Strategy {
			case "priority":
				score = float64(len(p.Members) - idx)
			case "round-robin":
				score = float64(len(p.Members) - (idx+len(p.Members)-offset%len(p.Members))%len(p.Members))
			case "weighted":
				if w := p.Weights[n]; w > 0 {
					score *= w
				}
			case "affinity":
				if n == prefer {
					score += 2
				}
			case "capacity":
				if n == prefer {
					score += 0.1
				}
			}
			m.Score = math.Round(score*10000) / 10000
			if score > best {
				best = score
				r.Target = n
			}
		}
		r.Members = append(r.Members, m)
	}
	return r
}

// Read-only routes peek at the cursor. Only explicit dispatch advances it.
// It is local to the submitting machine, never used as a capacity reservation.
func (s Snapshot) ChoosePool(home string, c MachinePools, name, prefer string) (PoolReport, error) {
	return s.choosePool(home, c, name, prefer, false, false)
}

func (s Snapshot) SelectForRun(home string, c MachinePools, name, prefer string, dry bool, unpinned ...string) (PoolReport, error) {
	return s.choosePool(home, c, name, prefer, true, !dry, unpinned...)
}

func (s Snapshot) choosePool(home string, c MachinePools, name, prefer string, run, advance bool, unpinned ...string) (PoolReport, error) {
	p, ok := c.Pools[name]
	if !ok {
		return PoolReport{}, ErrPool
	}
	offset := 0
	dir := pathsFor(home).dir
	path := filepath.Join(dir, "rotation-"+name)
	rotate := p.Strategy == "round-robin" && len(p.Members) > 0
	if rotate {
		if advance {
			release, err := lockFile(path + ".lock")
			if err != nil {
				return PoolReport{}, err
			}
			defer release()
		}
		b, err := readPrivate(path)
		if err != nil {
			return PoolReport{}, err
		}
		if b != nil {
			offset, err = strconv.Atoi(strings.TrimSpace(string(b)))
			if err != nil || offset < 0 {
				return PoolReport{}, ErrPool
			}
		}
	}
	r := s.RankPool(c, name, prefer, time.Now(), run, offset, unpinned...)
	if rotate && advance && r.Target != "" {
		next := (slices.Index(p.Members, r.Target) + 1) % len(p.Members)
		if err := writeAtomic(dir, path, fmt.Appendf(nil, "%d\n", next)); err != nil {
			return PoolReport{}, err
		}
	}
	return r, nil
}

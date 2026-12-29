package fleet

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

func poolsFixture(t *testing.T) (Snapshot, MachinePools) {
	s := sample(t)
	s.Roles = map[string]string{"heavy": "linux-box-1"}
	for n, o := range s.Observations {
		o.At = time.Now().Add(-time.Second)
		o.Jobs = 0
		o.Heavy = true
		if n == "linux-box-1" {
			o.Available = 14
		}
		o.Blockers = []string{}
		s.Observations[n] = o
	}
	return s, MachinePools{Pools: map[string]MachinePool{"both": {Members: []string{"linux-box-1", "macbook"}, Strategy: "capacity"}, "cloud": {Members: []string{}, Strategy: "capacity"}}}
}
func TestPoolValidation(t *testing.T) {
	s, c := poolsFixture(t)
	if c.Validate(s.Inventory) != nil {
		t.Fatal("valid rejected")
	}
	for _, p := range []MachinePool{
		{Members: []string{"missing"}, Strategy: "priority"},
		{Members: []string{"macbook", "macbook"}, Strategy: "capacity"},
		{Members: []string{}, Strategy: "oops"},
		{Members: []string{"macbook"}, Strategy: "weighted", Weights: map[string]float64{"macbook": 0}},
	} {
		c.Pools["other"] = p
		if c.Validate(s.Inventory) == nil {
			t.Fatal(p)
		}
	}
	delete(c.Pools, "other")
	for _, chain := range [][]string{{"both", "cloud"}, {"missing"}, {"both", "both"}, {}} {
		c.Routes = map[string][]string{"build": chain}
		if c.Validate(s.Inventory) == nil {
			t.Fatal(chain)
		}
	}
}
func TestPoolSelection(t *testing.T) {
	s, c := poolsFixture(t)
	p := c.Pools["both"]
	for _, tc := range []struct {
		strategy, prefer, target string
		run                      bool
	}{
		{"priority", "", "linux-box-1", false}, {"priority", "", "macbook", true},
		{"capacity", "macbook", "macbook", false}, {"affinity", "linux-box-1", "linux-box-1", false},
		{"weighted", "", "macbook", false}, {"least-loaded", "", "linux-box-1", false},
	} {
		p.Strategy = tc.strategy
		p.Weights = nil
		if tc.strategy == "weighted" {
			p.Weights = map[string]float64{"macbook": 2}
		}
		c.Pools["both"] = p
		if r := s.RankPool(c, "both", tc.prefer, time.Now(), tc.run, 0); r.Target != tc.target {
			t.Fatal(tc, r)
		}
	}
	if s.RankPool(c, "cloud", "", time.Now(), false, 0).Target != "" {
		t.Fatal("empty pool")
	}
}
func TestPoolBlockers(t *testing.T) {
	s, c := poolsFixture(t)
	o := s.Observations["linux-box-1"]
	delete(s.Observations, "macbook")
	for _, edit := range []func(*Observation){
		func(o *Observation) { o.Jobs = 3 }, func(o *Observation) { o.Available = 1 }, func(o *Observation) { o.Disk = 1 },
		func(o *Observation) { o.Load = 100 }, func(o *Observation) { o.Heavy = false }, func(o *Observation) { o.Matches = false },
		func(o *Observation) { o.At = time.Now().Add(-2 * time.Minute) }, func(o *Observation) { o.Blockers = []string{"paused"} },
	} {
		v := o
		edit(&v)
		s.Observations["linux-box-1"] = v
		if r := s.RankPool(c, "both", "linux-box-1", time.Now(), false, 0); r.Target != "" {
			t.Fatal(r)
		}
	}
}
func TestPoolRotation(t *testing.T) {
	s, c := poolsFixture(t)
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	if err = os.MkdirAll(filepath.Dir(NativePath(home)), 0700); err != nil {
		t.Fatal(err)
	}
	c.RunFrom = map[string][]string{"linux-box-1": {"macbook"}}
	p := c.Pools["both"]
	p.Strategy = "round-robin"
	c.Pools["both"] = p
	for i, target := range []string{"linux-box-1", "linux-box-1", "macbook", "linux-box-1"} {
		r, err := s.SelectForRun(home, c, "both", "", i == 0)
		if err != nil || r.Target != target {
			t.Fatal(i, r, err)
		}
	}
}

func TestDirectRunPermissionsAndIdentity(t *testing.T) {
	s, c := poolsFixture(t)
	const target = "linux-box-1"
	if r := s.DirectRun(c, target, time.Now()); r.Target != "" || r.Members[0].CanRun || len(r.Members[0].Blockers) == 0 {
		t.Fatal(r)
	}
	c.RunFrom = map[string][]string{target: {s.Local}}
	c.Pools = nil
	if r := s.DirectRun(c, target, time.Now()); r.Target != target {
		t.Fatal(r)
	}
	o := s.Observations[target]
	o.Matches = false
	s.Observations[target] = o
	if r := s.DirectRun(c, target, time.Now()); r.Target != "" {
		t.Fatal(r)
	}
}

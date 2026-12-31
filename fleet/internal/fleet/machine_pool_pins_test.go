package fleet

import (
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"
)

func TestVerifiedPoolPreservesPolicyAndRotation(t *testing.T) {
	s, c := poolsFixture(t)
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	dir := filepath.Dir(NativePath(home))
	if err = os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	const first, other, last = "linux-box-1", "macbook", "second"
	m := s.Machines[first]
	o := s.Observations[first]
	m.Host, m.Environment = "second.invalid", "second-env"
	o.Machine, o.Host, o.Environment = last, m.Host, m.Environment
	s.Machines[last], s.Observations[last] = m, o
	c.RunFrom = map[string][]string{first: {s.Local}, last: {s.Local}}
	p := MachinePool{Members: []string{first, other, last}}
	for _, strategy := range []string{"priority", "capacity", "least-loaded", "weighted", "affinity", "round-robin"} {
		p.Strategy = strategy
		c.Pools["both"] = p
		got, err := s.SelectForRun(home, c, "both", first, true, first, other)
		if err != nil || len(got.Members) != 3 || got.Target != last ||
			!slices.Equal(got.Members[0].Blockers, []string{"receiver_not_pinned"}) ||
			!slices.Equal(got.Members[1].Blockers, []string{"receiver_not_pinned"}) {
			t.Fatal("filter must precede ranking, even with cached resources", strategy, got, err)
		}
	}
	path := filepath.Join(dir, "rotation-both")
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatal("dry-run advanced cursor")
	}
	for i, want := range []string{first, last, first, last} {
		got, err := s.SelectForRun(home, c, "both", other, false, other)
		cursor, readErr := os.ReadFile(path)
		if err != nil || readErr != nil || got.Target != want || string(cursor) != []string{"1\n", "0\n"}[i%2] {
			t.Fatal("positions refer to the full group", got, err, string(cursor), readErr)
		}
	}
	if got, err := s.SelectForRun(home, c, "both", first, false, first, other, last); err != nil || got.Target != "" {
		t.Fatal("unapproved selection", got, err)
	}
	delete(c.RunFrom, first)
	got := s.RankPool(c, "both", first, time.Now(), true, 0, first, other)
	if got.Target != last || got.Members[0].CanRun || !slices.Equal(got.Members[0].Blockers, []string{"receiver_not_pinned", "remote_run_disabled"}) {
		t.Fatal("must not conceal policy denial", got)
	}
	if next := s.DirectRun(c, other, time.Now()); next.Target != other {
		t.Fatal("eligibility escaped the request", next)
	}
}

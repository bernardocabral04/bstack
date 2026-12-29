package control

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"fleet/internal/store"
)

func warmFiveOfSix(e *Engine) {
	p := e.Policy.Warm
	p.MinReady, p.MaxMachines = 5, 6
	d := e.Policy.Providers["anthropic"]
	d.Supports = []string{"*", releaseProof}
	e.Policy.Providers["anthropic"] = d
}

// warmFree counts machines that can still be given work, now or after the
// verification that the pool buys on demand.
func warmFree(r WarmReport) int { return r.Ready + r.Unproven }

func TestWarmScheduleSpreads(t *testing.T) {
	p := &WarmPolicy{MinReady: 5, MaxMachines: 6, MaxAgeSeconds: 7200, RetireBeforeSeconds: 900}
	born := time.Unix(1600000000, 0)
	set := func(states ...string) (v []*warmView) {
		for _, s := range states {
			v = append(v, &warmView{WarmMachine: WarmMachine{State: s, Closes: born.Add(105 * time.Minute)}})
		}
		p.warmSchedule(v)
		return v
	}
	for i, v := range set(warmReady, warmUnproven, warmReady, warmReady, warmReady) {
		if v.Rotates.Sub(born) != time.Duration(30+15*i)*time.Minute {
			t.Fatal(i, v.Rotates)
		}
	}
	// Work and unusable machines take no turn in the queue.
	if v := set(warmReady, warmWorking, warmQuarantine); v[0].Rotates.Sub(born) != 90*time.Minute || !v[1].Rotates.IsZero() {
		t.Fatal(v[0], v[1])
	}
	// A short life never rotates a machine at birth.
	p.MaxAgeSeconds = 1800
	for _, v := range set(warmReady, warmReady, warmReady, warmReady, warmReady, warmReady) {
		if v.Rotates.Sub(born) < 90*time.Minute {
			t.Fatal(v.Rotates)
		}
	}
}

// Five machines born together, a provider that needs nine minutes for each and
// one spare place that comes back only with its release. No operator acts.
func TestWarmAutonomousRotation(t *testing.T) {
	e, now := warmLab(t)
	warmFiveOfSix(e)
	fill(t, e)
	archived := map[string]time.Time{}
	created := 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		switch c.Action {
		case "create":
			created++
			*now = now.Add(5 * time.Minute)
		case "bootstrap":
			*now = now.Add(4 * time.Minute)
		case "destroy":
			*now = now.Add(time.Minute)
			archived[c.ExternalID] = *now
			return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
		case "check_release":
			if at, ok := archived[c.ExternalID]; ok && now.Sub(at) >= 2*time.Minute {
				return gone(c)
			}
			return problem("blocked", "archived")
		}
		return e.simulate(c)
	}
	for end := now.Add(4 * time.Hour); now.Before(end); {
		warm(t, e)
		r, err := e.Warm(ctx, false)
		if err != nil || warmFree(r) < 5 || r.Occupied > 6 {
			t.Fatal(now.Unix()-1600000000, r, err)
		}
		step := 3 * time.Minute
		if r.Action != nil || r.Cleanup > 0 {
			step = time.Minute
		}
		*now = now.Add(step)
	}
	// At most one replacement per turnover of fifteen minutes. No churn.
	if created < 8 || created > 16 {
		t.Fatal(created)
	}
	t.Log("replacements", created)
}

// Two controllers and four clients share one store while the clock moves
// between rounds. Some work stays active, some ends without proof.
func TestWarmConcurrentWork(t *testing.T) {
	e, _ := warmLab(t)
	warmFiveOfSix(e)
	warmPool(e)
	var clock atomic.Int64
	clock.Store(1600000000)
	e.Now = func() time.Time { return time.Unix(clock.Load(), 0) }
	e.Policy.Warm.MaxAgeSeconds, e.Policy.Warm.RetireBeforeSeconds = 4800, 600

	var mu sync.Mutex
	alive := map[string]bool{} // by the provider's account, until a proven release
	dirty := map[string]bool{}
	place := func(name string, generation int) string { return fmt.Sprintf("%s.%d", name, generation) }
	e.Invoke = func(_ context.Context, c Call) Reply {
		switch c.Action {
		case "create":
			mu.Lock()
			alive[place(c.Name, c.Generation)] = true
			if len(alive) > 6 {
				t.Error("over the limit", len(alive))
			}
			mu.Unlock()
		case "destroy":
			if s, err := e.Read(); err != nil || s.busy(c.Name) {
				t.Error("retired active work", c.Name, err)
			}
			return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
		case "check_release":
			mu.Lock()
			delete(alive, place(c.Name, c.Generation))
			mu.Unlock()
			return gone(c)
		}
		return e.simulate(c)
	}
	expected := func(err error) bool {
		return err == nil || errors.Is(err, ErrBusy) || errors.Is(err, store.ErrBusy)
	}
	fill(t, e)

	admitted, quarantined, reused := map[string]string{}, 0, 0
	for round := range 14 {
		var wg sync.WaitGroup
		for range 2 {
			wg.Add(1)
			go func() {
				defer wg.Done()
				if _, err := e.Warm(ctx, true); !expected(err) {
					t.Error(err)
				}
			}()
		}
		for n := range 4 {
			wg.Add(1)
			go func() {
				defer wg.Done()
				id := fmt.Sprintf("work-%d-%d", round, n)
				v, err := e.CloudRun(ctx, id, []string{firstTask}, false, time.Time{})
				if !expected(err) {
					t.Error(err)
				}
				if j, ok := v.(JobReply); ok && err == nil {
					mu.Lock()
					defer mu.Unlock()
					at := place(j.Name, j.Generation)
					if dirty[at] {
						t.Error("work on a quarantined machine", at)
					}
					if slices.Contains([]string{"running", "uncertain"}, j.Status) {
						for other, where := range admitted {
							if where == at && other != id {
								t.Error("two jobs on", at)
							}
						}
						admitted[id] = at
					}
				}
			}()
		}
		wg.Wait()
		clock.Add(120)
		// Every third job never ends, one in four fails, the others finish.
		for i, id := range slices.Sorted(func(yield func(string) bool) {
			for id := range admitted {
				if !yield(id) {
					return
				}
			}
		}) {
			switch {
			case round < 11 && i%3 == 2:
				if err := e.update(func(s *State) error { j := s.Jobs[id]; j.Updated = e.now(); s.Jobs[id] = j; return nil }); err != nil {
					t.Fatal(err)
				}
				continue
			case (round+i)%4 == 1:
				one := 1
				warmEnd(t, e, id, "failed", &one)
				dirty[admitted[id]] = true
				quarantined++
			default:
				if _, err := e.QueryJob(ctx, "status", id); err != nil {
					t.Fatal(err)
				}
				reused++
			}
			delete(admitted, id)
		}
		if err := e.Tick(ctx, "scheduler"); err != nil {
			t.Fatal(err)
		}
		if r, err := e.Warm(ctx, false); err != nil || r.Occupied > 6 || r.Working != len(admitted) {
			t.Fatal(round, r, err)
		}
	}
	if quarantined < 3 || reused < 3 {
		t.Fatal("the rounds did not cover both ends", quarantined, reused)
	}
	for range 20 {
		clock.Add(60)
		warm(t, e)
	}
	r, err := e.Warm(ctx, false)
	if err != nil || warmFree(r) < 5 || r.Quarantined != 0 || r.Occupied > 6 {
		t.Fatal(r, err)
	}
	s := state(t, e)
	for at := range dirty {
		for _, m := range s.Machines {
			if place(m.Name, m.Generation) == at {
				t.Fatal("quarantined machine kept", at)
			}
		}
	}
	t.Log("clean", reused, "quarantined", quarantined, "machines", len(s.Generations))
}

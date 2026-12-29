package control

import (
	"context"
	"slices"
	"testing"
	"time"
)

// warmWork runs the fixed task on the oldest candidate and leaves it active.
func warmWork(t *testing.T, e *Engine, id string) string {
	t.Helper()
	name := e.WarmCandidates(state(t, e))[0]
	if _, err := e.RunJob(ctx, "compute", "pilot", name, id, []string{firstTask}); err != nil {
		t.Fatal(err)
	}
	return name
}

// warmEnd records a final reply that the simulation cannot produce.
func warmEnd(t *testing.T, e *Engine, id, status string, exit *int) {
	t.Helper()
	if err := e.update(func(s *State) error {
		j := s.Jobs[id]
		j.Status, j.Reason, j.ExitCode, j.Updated = status, "", exit, e.now()
		s.Jobs[id] = j
		return nil
	}); err != nil {
		t.Fatal(err)
	}
}

func warmPool(e *Engine) {
	e.Policy.CloudPool = &CloudPool{UseWarm: true, VerifyOnDemand: true, Profile: "pilot", File: e.Policy.Warm.File, Commands: [][]string{{firstTask}}}
}

func TestWarmLeftClean(t *testing.T) {
	zero, one, sha := 0, 1, hash("adapter")
	e := &Engine{Policy: Policy{Providers: map[string]Driver{"anthropic": {SHA: sha}}}}
	good := Job{Mode: "compute", Profile: "pilot", Intent: cloudIntent("pilot", "warm-1", []string{firstTask}), Adapter: sha,
		JobReply: JobReply{JobIdentity: JobIdentity{Name: "warm-1", ReceiptID: hash("receipt")}, Status: "succeeded", ExitCode: &zero}}
	for name, tc := range map[string]struct {
		change func(*Job)
		want   bool
	}{
		"pool":           {func(j *Job) {}, true},
		"explicit grant": {func(j *Job) { j.Intent = hash([]any{"compute", "pilot", "warm-1", []string{firstTask}}) }, true},
		"refused":        {func(j *Job) { j.Status, j.ExitCode = "blocked", nil }, true},
		"other command":  {func(j *Job) { j.Intent = cloudIntent("pilot", "warm-1", []string{"true"}) }, false},
		"other machine":  {func(j *Job) { j.Name = "warm-2" }, false},
		"thread":         {func(j *Job) { j.Mode = "thread" }, false},
		"failed":         {func(j *Job) { j.Status, j.ExitCode = "failed", &one }, false},
		"never started":  {func(j *Job) { j.Status, j.Reason, j.ExitCode = "failed", "unreachable", nil }, false},
		"no exit":        {func(j *Job) { j.ExitCode = nil }, false},
		"no receipt":     {func(j *Job) { j.ReceiptID = "" }, false},
		"other adapter":  {func(j *Job) { j.Adapter = hash("old") }, false},
		"no adapter":     {func(j *Job) { j.Adapter = "" }, false},
	} {
		j := good
		tc.change(&j)
		if e.leftClean(j) != tc.want {
			t.Error(name)
		}
	}
	e.Policy.Providers["anthropic"], good.Adapter = Driver{}, ""
	if e.leftClean(good) {
		t.Error("two missing digests are not a match")
	}
}

func TestWarmQuarantineAfterWork(t *testing.T) {
	e, now := warmLab(t)
	warmPool(e)
	fill(t, e)
	name := warmWork(t, e, "work")
	one := 1
	warmEnd(t, e, "work", "failed", &one)
	m := state(t, e).Machines[name]
	if s := state(t, e); slices.Contains(e.WarmCandidates(s), name) || e.warmReusable(s, m) || m.Phase != "ready" {
		t.Fatal("reused without proof")
	}
	// Neither a new proof of the server nor a withdrawn policy clears it.
	submit(t, e, Request{ID: "again", Action: "verify", Name: name, Generation: 1}, "completed")
	s := state(t, e)
	policy := e.Policy.Warm
	if slices.Contains(e.WarmCandidates(s), name) || e.canCheckWarm(s, s.Machines[name]) {
		t.Fatal("cleared by a verification")
	}
	e.Policy.Warm = nil
	if e.warmReusable(s, s.Machines[name]) {
		t.Fatal("cleared by the policy")
	}
	e.Policy.Warm = policy
	// An on-demand proof is bought only for a machine that can be used.
	*now = now.Add(6 * time.Minute)
	if q, ok := e.warmCheck(state(t, e), "next"); !ok || q.Name == name {
		t.Fatal(q, ok)
	}
	r, err := e.Warm(ctx, false)
	if err != nil || r.Quarantined != 1 || !slices.Contains(r.Blockers, warmDirty) {
		t.Fatal(r, err)
	}
	warmHas(t, warm(t, e), "create")
	r = warm(t, e)
	warmHas(t, r, "retire")
	if r.Action.Name != name || r.Action.Why != warmDirty || r.Quarantined != 0 || r.Occupied != 2 {
		t.Fatal(r, r.Action)
	}
}

// A thread moved to a machine of the reserve holds it like a job. Whatever ends
// the lease says nothing about what was left there.
func TestWarmMigrationHoldsThenIsolates(t *testing.T) {
	for _, end := range []string{"confirmed_stopped", "lease_expired"} {
		e, now := warmLab(t)
		fill(t, e)
		name := e.WarmCandidates(state(t, e))[0]
		set := func(l MigrationLease) {
			t.Helper()
			if err := e.update(func(s *State) error {
				l.Binding, l.Owner = hash("binding"), hash("owner")
				l.Machine, l.Target = migrationMachine{name, hash("identity")}, migrationTarget(s.Machines[name])
				s.Migrations = map[string]MigrationLease{hash("request"): l}
				return nil
			}); err != nil {
				t.Fatal(err)
			}
		}
		set(MigrationLease{State: "committed", Expires: now.Add(time.Hour).Unix()})
		if r := warm(t, e); r.Working != 1 || r.Quarantined != 0 || r.Action.Kind != "create" {
			t.Fatal(r, r.Action)
		}
		*now = now.Add(3 * time.Hour)
		for range 5 {
			warm(t, e)
		}
		if state(t, e).Machines[name] == nil {
			t.Fatal("retired during a migration")
		}
		set(MigrationLease{State: "released", Reason: end})
		s := state(t, e)
		if e.warmReusable(s, s.Machines[name]) {
			t.Fatal("reused after a migration", end)
		}
		r := warm(t, e)
		warmHas(t, r, "retire")
		if r.Action.Name != name || r.Action.Why != warmDirty {
			t.Fatal(r.Action)
		}
	}
}

// Activity without a Fleet turn behind it isolates the machine, but it is not
// a reason to cut whatever is there.
func TestWarmForeignUse(t *testing.T) {
	e, now := warmLab(t)
	fill(t, e)
	names := e.WarmCandidates(state(t, e))
	busy := names[0]
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "observe" && c.Name == busy {
			return Reply{Version: 1, Status: "ok", Reason: "busy", ExternalID: c.ExternalID, EnvironmentID: c.EnvironmentID}
		}
		return e.simulate(c)
	}
	probe := func(id, name string) {
		t.Helper()
		if _, err := e.Submit(ctx, Request{ID: id, Action: "health", Name: name, Generation: 1}, false); err != nil {
			t.Fatal(err)
		}
	}
	// The tail of a Fleet turn is not foreign use.
	warmWork(t, e, "work")
	*now = now.Add(time.Minute)
	if _, err := e.QueryJob(ctx, "status", "work"); err != nil {
		t.Fatal(err)
	}
	*now = now.Add(time.Minute)
	probe("tail", busy)
	if s := state(t, e); e.warmTaint(s, s.Machines[busy]) != "" {
		t.Fatal("own turn")
	}
	*now = now.Add(10 * time.Minute)
	probe("foreign", busy)
	if r, err := e.Warm(ctx, false); err != nil || r.Working != 1 || r.Action != nil && r.Action.Kind == "retire" {
		t.Fatal(r, err)
	}
	name := busy
	busy = ""
	probe("idle", name)
	s := state(t, e)
	if s.Machines[name].Phase != "ready" || e.warmTaint(s, s.Machines[name]) != warmForeign || slices.Contains(e.WarmCandidates(s), name) {
		t.Fatal(s.Machines[name])
	}
	warmHas(t, warm(t, e), "create", warmForeign)
	warmHas(t, warm(t, e), "", warmForeign)
	*now = now.Add(2 * time.Hour)
	for range 6 {
		warm(t, e)
	}
	if state(t, e).Machines[name] != nil {
		t.Fatal("kept after its deadline")
	}
}

// The turn that proved a machine belongs to the request that paid for it.
func TestWarmClaim(t *testing.T) {
	e, now := warmLab(t)
	warmPool(e)
	fill(t, e)
	*now = now.Add(6 * time.Minute)
	q, ok := e.warmCheck(state(t, e), "payer")
	if !ok {
		t.Fatal(q)
	}
	submit(t, e, q, "completed")
	s := state(t, e)
	if e.warmClaim(s, s.Machines[q.Name]) != "payer" {
		t.Fatal("claim")
	}
	e.Policy.Warm.MinReady = 1
	*now = now.Add(4 * time.Minute)
	e.Policy.Warm.IdleSeconds = 60
	// Both are idle, ready and surplus. The paid one is the oldest.
	for name := range s.Machines {
		if name != q.Name {
			submit(t, e, Request{ID: "probe", Action: "health", Name: name, Generation: 1}, "completed")
		}
	}
	if r := warm(t, e); r.Action == nil || r.Action.Name == q.Name {
		t.Fatal(r.Action)
	}
	if r, err := e.CloudRun(ctx, "payer", []string{firstTask}, false, time.Time{}); err != nil || r.(JobReply).Name != q.Name {
		t.Fatal(r, err)
	}
	s = state(t, e)
	if e.warmClaim(s, s.Machines[q.Name]) != "" {
		t.Fatal("claim after dispatch")
	}
}

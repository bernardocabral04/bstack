package control

import (
	"context"
	"slices"
	"testing"
	"time"
)

func expectNoReuse(t *testing.T, e *Engine, id string, args []string, reason string) {
	t.Helper()
	got, err := e.ReuseCloud(ctx, id, args, true, time.Time{})
	plan, ok := got.(Plan)
	if err != nil || !ok || plan.Action != "run" || plan.Name != "" || plan.CostKnown || len(plan.Steps) != 0 ||
		!slices.Equal(plan.Obstacles, []string{reason}) {
		t.Fatal(got, err)
	}
	if r, err := e.ReuseCloud(ctx, id, args, false, time.Time{}); err != ErrBusy || r != nil {
		t.Fatal(r, err)
	}
}

func TestReuseOnlyReadyOrBusy(t *testing.T) {
	e := lab(t)
	submit(t, e, create("existing"), "completed")
	args := []string{"bun", "test"}
	e.Policy.CloudPool = &CloudPool{Profile: "default", Commands: [][]string{args}, Targets: []string{"existing"}, Provision: "anthropic"}
	e.Policy.Workloads.Compute.Supports = []string{"receipt-v1"}
	e.Invoke = func(_ context.Context, c Call) Reply {
		t.Fatalf("unexpected provider action %s", c.Action)
		return Reply{}
	}
	for _, preview := range []func(context.Context, string, []string, bool, time.Time) (any, error){e.ReuseCloud, e.CloudRun} {
		got, err := preview(ctx, "later", args, true, time.Time{})
		p, ok := got.(Plan)
		if err != nil || !ok || p.Name != "existing" || !p.CostKnown || p.Cost != 0 ||
			p.CostBasis != "additional_reservation" || len(p.Obstacles) != 0 || !slices.Equal(p.Steps, []string{"compute"}) {
			t.Fatal(got, err)
		}
	}
	// A second request wins after the first client's non-binding plan.
	run := func(id string) JobReply {
		t.Helper()
		got, err := e.ReuseCloud(ctx, id, args, false, time.Time{})
		j, ok := got.(JobReply)
		if err != nil || !ok || j.Name != "existing" || j.ReceiptID == "" {
			t.Fatal(got, err)
		}
		return j
	}
	first := run("winner")
	expectNoReuse(t, e, "later", args, "ready_capacity_required")
	if second := run("winner"); first.Status != "running" || second.Status != "succeeded" || second.ReceiptID != first.ReceiptID {
		t.Fatal(first, second)
	}
	if s := state(t, e); len(s.Jobs) != 1 || len(s.Machines) != 1 || len(s.Operations) != 1 {
		t.Fatal("lost race dispatched, queued or reserved")
	}
	if _, err := e.ReuseCloud(ctx, "other", []string{"bun", "install"}, true, time.Time{}); err != ErrPolicy {
		t.Fatal(err)
	}
}

func TestReuseOnlyDoesNotRefreshOrFollowProvision(t *testing.T) {
	e, clock := warmLab(t)
	fill(t, e)
	warmPool(e)
	e.Policy.CloudPool.Provision = "anthropic"
	e.Policy.CloudPool.WakeOnDemand = true
	*clock = clock.Add(6 * time.Minute)
	e.Invoke = func(_ context.Context, c Call) Reply {
		t.Fatalf("unexpected %s", c.Action)
		return Reply{}
	}
	args := []string{firstTask}
	expectNoReuse(t, e, "expired", args, "ready_capacity_required")
	if s := state(t, e); len(s.Operations) != 2 || len(s.Jobs) != 0 {
		t.Fatal(s)
	}
	v, err := e.CloudRun(ctx, "probe", args, true, time.Time{})
	if err != nil || v.(Plan).Action != "verify" {
		t.Fatal(v, err)
	}
	if _, err := e.Submit(ctx, v.(Plan).Request, true); err != nil {
		t.Fatal(err)
	}
	for _, dry := range []bool{true, false} {
		if _, err := e.ReuseCloud(ctx, "probe", args, dry, time.Time{}); err != ErrConflict {
			t.Fatal(err)
		}
	}
}

func TestReuseOnlyIsolatedFromOtherAdmissions(t *testing.T) {
	e := queueLab(t)
	args := []string{firstTask}
	enqueueTest(t, e, "waiting")
	if _, err := e.ReuseCloud(ctx, "waiting", args, false, time.Time{}); err != ErrConflict {
		t.Fatal(err)
	}
	if _, err := e.runJob(ctx, "compute", "pilot", "", "waiting", args, true); err != ErrConflict {
		t.Fatal(err)
	}
	e = lab(t)
	e.Policy.CloudPool = &CloudPool{Profile: "default", Commands: [][]string{args}, Provision: "anthropic"}
	if _, err := e.CloudRun(ctx, "new", args, false, time.Time{}); err != nil {
		t.Fatal(err)
	}
	if _, err := e.ReuseCloud(ctx, "new", args, false, time.Time{}); err != ErrConflict {
		t.Fatal(err)
	}
	if _, err := e.runJob(ctx, "compute", "default", "", "new", args, true); err != ErrConflict {
		t.Fatal(err)
	}
	if s := state(t, e); s.Jobs["new"].Status != "running" || len(s.Operations) != 1 {
		t.Fatal("dedicated job polled or cleaned up")
	}
}

func TestReuseOnlyRejectsDedicatedTasks(t *testing.T) {
	e, home := turnLab(t)
	expectNoReuse(t, e, "turn", turnArgs, "turn_scoped")
	if len(turnCalls(t, home)) != 0 {
		t.Fatal("started a turn")
	}
	e = lab(t)
	args := []string{"bun", "test"}
	e.Policy.CloudPool = &CloudPool{Profile: "default", Provision: "anthropic",
		Commands: [][]string{args}, BunProjectSHA256: hash("project")}
	expectNoReuse(t, e, "project", args, "dedicated_required")
	if s := state(t, e); len(s.Jobs) != 0 || len(s.Operations) != 0 {
		t.Fatal("started a dedicated job")
	}
}

func TestReuseOnlyExplicitProjectRequiresCurrentAdapter(t *testing.T) {
	e := lab(t)
	submit(t, e, create("fixed"), "completed")
	args := []string{projectTask, "fixture", "sha256:" + hash("source"), "go", "test"}
	e.Policy.CloudPool = &CloudPool{Profile: "default", Targets: []string{"fixed"}, Commands: [][]string{args}}
	e.Policy.Workloads.Compute.Supports = []string{projectTask, "receipt-v1"}
	v, err := e.ReuseCloud(ctx, "run", args, true, time.Time{})
	if err != nil || v.(Plan).Name != "fixed" {
		t.Fatal(v, err)
	}
	e.Policy.Workloads.Compute.Supports = []string{"receipt-v1"}
	for _, preview := range []func(context.Context, string, []string, bool, time.Time) (any, error){e.ReuseCloud, e.CloudRun} {
		for _, dry := range []bool{true, false} {
			if got, err := preview(ctx, "run", args, dry, time.Time{}); err != ErrPolicy || got != nil {
				t.Fatal(got, err)
			}
		}
	}
	if s := state(t, e); len(s.Jobs) != 0 || len(s.Operations) != 1 {
		t.Fatal("attempt to acquire a target without project support")
	}
}

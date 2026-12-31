package control

import (
	"context"
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"
)

func TestCloudDoctorReuseIndependentOfCreation(t *testing.T) {
	e, clock := warmLab(t)
	fill(t, e)
	warmPool(e)
	p := e.Policy.CloudPool
	p.Targets = append(p.Targets, e.WarmCandidates(state(t, e))...)
	p.Commands = append(p.Commands, []string{"bun", "test"})
	for name, d := range e.Policy.Providers {
		d.Limit = 1
		if name == "openai" {
			d.Mode = "manual"
		}
		e.Policy.Providers[name] = d
	}
	e.Invoke = func(_ context.Context, c Call) Reply {
		t.Fatal("doctor contacted provider", c.Action)
		return Reply{}
	}
	inspect := func(want ReuseReport) {
		t.Helper()
		r, err := e.CloudDoctor(p.File, p.Profile)
		if err != nil || r.Selected != "" || r.Reuse != want {
			t.Fatal(r, err)
		}
	}
	inspect(ReuseReport{State: "ready", Ready: 2, Slots: 2})
	if _, err := e.ReuseCloud(ctx, "run", []string{firstTask}, false, time.Time{}); err != nil {
		t.Fatal(err)
	}
	inspect(ReuseReport{State: "ready", Ready: 1, Slots: 1})
	*clock = clock.Add(6 * time.Minute)
	inspect(ReuseReport{State: "ready_capacity_required"})
	if r, err := e.CloudDoctor(p.File, "openai-task"); err != nil || r.Reuse.State != "profile_mismatch" {
		t.Fatal(r, err)
	}
	if s := state(t, e); len(s.Jobs) != 1 || len(s.Operations) != 2 {
		t.Fatal("doctor changed state")
	}
}

func TestCloudDoctorMatchesAutomaticCreation(t *testing.T) {
	e, w, file := provisionLab(t)
	report, err := e.CloudDoctor(file, "plain")
	if err != nil || report.Selected != "openai" || len(w.calls) != 0 {
		t.Fatal(report, err)
	}
	if _, err := os.Stat(e.Path); !os.IsNotExist(err) {
		t.Fatal("doctor created a database", err)
	}
	// The cheaper task cannot support CPA. The session can, but the
	// previous generation has already reserved the entire budget.
	e.Policy.Budget = 1
	submit(t, e, createRequest(file, "anthropic", "plain"), "completed")
	before := len(w.calls)
	r := createRequest(file, "auto", "task-cpa")
	r.ID, r.Name = "another-request", "another-vm"
	report, err = e.CloudDoctor(file, r.Profile)
	if err != nil || report.Reserved != 1 || report.Selected != "" ||
		!slices.Contains(report.Providers[0].Obstacles, "budget_exceeded") ||
		!slices.Contains(report.Providers[1].Obstacles, "integration_turn_scoped") {
		t.Fatal(report, err)
	}
	plan, err := e.ProvisionPreview(r)
	if err != nil || plan.Provider != "auto" || !slices.Contains(plan.Obstacles, "no_eligible_provider") ||
		!slices.Equal(plan.Excluded["anthropic"], report.Providers[0].Obstacles) ||
		!slices.Equal(plan.Excluded["openai"], report.Providers[1].Obstacles) {
		t.Fatal(plan, err)
	}
	submit(t, e, r, "blocked")
	if len(w.calls) != before {
		t.Fatal("unexpected adapter call")
	}
	e.Policy.Budget++
	// The shared fixture otherwise gives both generations the same external ID.
	e.Invoke = func(ctx context.Context, call Call) Reply {
		reply := w.invoke(ctx, call)
		if reply.ExternalID != "" {
			reply.ExternalID = "ant-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
		}
		return reply
	}
	if o, err := e.Resume(ctx, r.ID); err != nil || o.Status != "completed" || o.Provider != "anthropic" || len(o.Excluded["anthropic"]) != 0 {
		t.Fatal(o, err)
	}
}

func TestCloudLateTurnOnlyInspectsPreviousRequest(t *testing.T) {
	e, w, file := provisionLab(t)
	d := e.Policy.Providers["anthropic"]
	dir := filepath.Dir(d.Path)
	if err := os.Mkdir(filepath.Join(dir, "fleet_anthropic"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "fleet_anthropic", "__init__.py"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	d.Path = filepath.Join(dir, "fleet-anthropic-cli")
	if err := os.WriteFile(d.Path, []byte("#!/bin/sh\nexit 1\n"), 0700); err != nil {
		t.Fatal(err)
	}
	var err error
	if d.SHA, err = AdapterDigest(d.Path); err != nil {
		t.Fatal(err)
	}
	var pending Call
	queries := 0
	e.Invoke = func(ctx context.Context, call Call) Reply {
		switch call.Action {
		case "bootstrap":
			if pending.ID != "" {
				t.Fatal("second dispatch")
			}
			pending = call
			return problem("uncertain", "result_pending")
		case "check_bootstrap":
			queries++
			if pending.ID != call.ID || *pending.Endpoint != *call.Endpoint {
				t.Fatal("changed identity")
			}
			if queries == 1 {
				return problem("blocked", "config_missing")
			}
			return w.invoke(ctx, pending)
		}
		return w.invoke(ctx, call)
	}
	o := submit(t, e, createRequest(file, "anthropic", "plain"), "uncertain")
	// Adopt an existing journal with a pending turn. The installed client
	// can still inspect it even when it cannot start another one.
	e.Policy.Providers["anthropic"] = d
	if op, err := e.Resume(ctx, o.ID); err != nil || op.Status != "uncertain" || op.Pending == nil {
		t.Fatal(op, err)
	}
	if op, err := e.Resume(ctx, o.ID); err != nil || op.Status != "completed" || queries != 2 {
		t.Fatal(op, err)
	}
}

func TestCloudDoctorCapacityAndPolicy(t *testing.T) {
	e, _, file := provisionLab(t)
	d := e.Policy.Providers["openai"]
	d.Mode = "assisted"
	e.Policy.Providers["openai"] = d
	d = e.Policy.Providers["anthropic"]
	d.Limit = 1
	e.Policy.Providers["anthropic"] = d
	submit(t, e, createRequest(file, "anthropic", "plain"), "completed")
	report, err := e.CloudDoctor(file, "plain")
	if err != nil || report.Selected != "" || !slices.Equal(report.Providers[0].Obstacles, []string{"capacity"}) ||
		!slices.Equal(report.Providers[1].Obstacles, []string{"not_automatic"}) {
		t.Fatal(report, err)
	}
	e.Policy.Replica = &Replica{Site: "source"}
	if _, err := e.CloudDoctor(file, "plain"); err != ErrPolicy {
		t.Fatal(err)
	}
}

func TestCloudDoctorArchivedUnverifiedKeepsCapacity(t *testing.T) {
	e := lab(t)
	archivedRequest(t, e, "anthropic", "first")
	archivedRequest(t, e, "openai", "second")
	before := hash(state(t, e))
	initial := e.Policy.Providers["anthropic"]
	enableProof(e, "anthropic")
	for _, active := range []string{"anthropic", "openai"} {
		r, err := e.CloudDoctor("", "")
		if err != nil || len(r.Providers) != 2 || hash(state(t, e)) != before {
			t.Fatal(r, err)
		}
		for _, c := range r.Providers {
			if c.Cleanup != 1 || c.Used != 1 || c.CleanupActive+c.ArchivedUnverified != 1 ||
				(c.CleanupActive == 1) != (c.Provider == active) {
				t.Fatal(c)
			}
		}
		e.Policy.Providers["anthropic"] = initial
		enableProof(e, "openai")
	}
}

func TestCloudDoctorReuseHonorsComputeLimitAndAdapter(t *testing.T) {
	e := lab(t)
	for _, name := range []string{"first", "second"} {
		submit(t, e, create(name), "completed")
	}
	s := state(t, e)
	p := s.Machines["first"].Profile
	p.Peers = ""
	s.Machines["first"].Profile, s.Machines["second"].Profile = p, p
	adapter := filepath.Join(filepath.Dir(e.Path), "compute-test")
	if err := os.WriteFile(adapter, []byte("#!/bin/sh\nexit 1\n"), 0700); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(adapter)
	if err != nil {
		t.Fatal(err)
	}
	e.Simulated = false
	e.Policy.Profiles = map[string]string{p.Name: p.Digest}
	e.Policy.Revision = p.Revision
	e.Policy.CloudPool = &CloudPool{Profile: p.Name, Targets: []string{"first", "second"}, Commands: [][]string{{firstTask}}}
	e.Policy.Workloads = Workloads{
		Compute: Driver{Path: adapter, SHA: sha, Mode: "automatic", Limit: 1},
		Targets: map[string]WorkTarget{"first": projectQueueGrant(s.Machines["first"]), "second": projectQueueGrant(s.Machines["second"])},
	}
	check := func(want ReuseReport) {
		t.Helper()
		if got := e.reuseReport(s, p); got != want {
			t.Fatalf("got %+v, want %+v", got, want)
		}
	}
	check(ReuseReport{State: "ready", Ready: 2, Slots: 1})
	s.Jobs = map[string]Job{"other": {Mode: "compute", JobReply: JobReply{JobIdentity: JobIdentity{Name: "outside"}, Status: "running"}}}
	check(ReuseReport{State: "compute_full", Ready: 2})
	delete(s.Jobs, "other")
	delete(e.Policy.Workloads.Targets, "second")
	check(ReuseReport{State: "ready", Ready: 1, Slots: 1})
	if err := os.WriteFile(adapter, []byte("#!/bin/sh\nexit 2\n"), 0700); err != nil {
		t.Fatal(err)
	}
	check(ReuseReport{State: "ready_capacity_required"})
}

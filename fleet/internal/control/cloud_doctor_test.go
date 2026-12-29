package control

import (
	"context"
	"os"
	"path/filepath"
	"slices"
	"testing"
)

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
	e.Policy.Providers["anthropic"] = d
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

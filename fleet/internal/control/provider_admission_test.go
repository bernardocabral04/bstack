package control

import (
	"context"
	"fleet/internal/profile"
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"
)

// The manager must refuse by policy before calling even a reviewed adapter.
// Pin the real distribution sources, never start them in these tests.
func useBundledProvider(t *testing.T, e *Engine, provider, suffix string) Driver {
	t.Helper()
	d := e.Policy.Providers[provider]
	path, err := filepath.Abs(filepath.Join("../../adapters", provider, "fleet-"+provider+suffix))
	if err != nil {
		t.Fatal(err)
	}
	d.Path, err = filepath.EvalSymlinks(path)
	if err != nil {
		t.Fatal(err)
	}
	d.SHA, err = AdapterDigest(d.Path)
	if err != nil {
		t.Fatal(err)
	}
	e.Policy.Providers[provider] = d
	return d
}

func TestProviderTurnNoAutomaticSelection(t *testing.T) {
	for _, suffix := range []string{"-cli", ""} {
		t.Run("bundled"+suffix, func(t *testing.T) {
			e, w, file := provisionLab(t)
			useBundledProvider(t, e, "openai", suffix)
			auto := createRequest(file, "auto", "plain")
			report, err := e.CloudDoctor(file, auto.Profile)
			if err != nil || report.Selected != "anthropic" || !slices.Contains(report.Providers[1].Obstacles, "provider_turn_unconfirmed") {
				t.Fatal(report, err)
			}
			plan, err := e.ProvisionPreview(auto)
			if err != nil || plan.Provider != report.Selected || len(plan.Obstacles) != 0 {
				t.Fatal(plan, err)
			}
			useBundledProvider(t, e, "anthropic", suffix)
			report, err = e.CloudDoctor(file, auto.Profile)
			if err != nil || report.Selected != "" || len(report.Providers) != 2 {
				t.Fatal(report, err)
			}
			for _, p := range report.Providers {
				if !slices.Equal(p.Obstacles, []string{"provider_turn_unconfirmed"}) {
					t.Fatal(p)
				}
			}
			plan, err = e.ProvisionPreview(auto)
			if err != nil || plan.Provider != "auto" || !slices.Equal(plan.Obstacles, []string{"no_eligible_provider"}) || len(plan.Excluded) != 2 {
				t.Fatal(plan, err)
			}
			if _, err := os.Stat(e.Path); !os.IsNotExist(err) {
				t.Fatal("preview created state", err)
			}
			submit(t, e, auto, "blocked")
			if s := state(t, e); len(w.calls) != 0 || len(s.Machines) > 0 || spent(s) != 0 || len(s.Jobs) > 0 {
				t.Fatal(w.calls, s)
			}
		})
	}
}

func TestProviderTurnFreshAndQueued(t *testing.T) {
	for _, who := range []string{"anthropic", "openai"} {
		for _, suffix := range []string{"-cli", ""} {
			t.Run(who+suffix, func(t *testing.T) {
				e, w, file := provisionLab(t)
				r := createRequest(file, who, "plain")
				if o, err := e.Submit(ctx, r, true); err != nil || o.Status != "queued" || len(o.Obstacles) != 0 {
					t.Fatal(o, err)
				}
				useBundledProvider(t, e, who, suffix)
				if o, err := e.Resume(ctx, r.ID); err != nil || o.Status != "blocked" || o.Reason != "provider_turn_unconfirmed" {
					t.Fatal(o, err)
				}
				r.ID, r.Name = "other-id", "other-name"
				p, err := e.ProvisionPreview(r)
				if err != nil || !slices.Equal(p.Obstacles, []string{"provider_turn_unconfirmed"}) {
					t.Fatal(p, err)
				}
				o := submit(t, e, r, "blocked")
				if o.Reason != "provider_turn_unconfirmed" || o.Pending != nil {
					t.Fatal(o)
				}
				if s := state(t, e); len(s.Machines) != 0 || len(s.Jobs) != 0 || len(w.calls) != 0 || spent(s) != 0 {
					t.Fatal(s, w.calls)
				}
			})
		}
	}
}

func TestProviderTurnObsoletePreflight(t *testing.T) {
	e, w, file := provisionLab(t)
	r := createRequest(file, "openai", "plain")
	o, err := e.Submit(ctx, r, true)
	if err != nil {
		t.Fatal(err)
	}
	if err = e.update(func(s *State) error {
		op := s.Operations[o.ID]
		if !e.reserve(s, op) {
			t.Fatalf("fixture not reserved: %+v", op)
		}
		op.Pending = e.next(s, op)
		if op.Pending == nil || !isPreflight(op.Pending.Action) {
			t.Fatal(op)
		}
		op.set("uncertain", "interrupted", e.now())
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	useBundledProvider(t, e, "openai", "-cli")
	op, err := e.Resume(ctx, o.ID)
	if err != nil || op.Reason != "provider_turn_unconfirmed" || op.Pending != nil {
		t.Fatal(op, err)
	}
	if s := state(t, e); len(s.Machines) != 0 || spent(s) != 0 || s.Generations[o.Name] != 0 || len(w.calls) > 0 {
		t.Fatal(s, w.calls)
	}
}

func TestProviderTurnReconcileSubmitted(t *testing.T) {
	e, w, file := provisionLab(t)
	w.replies["create"] = problem("uncertain", "create_unconfirmed")
	r := createRequest(file, "openai", "plain")
	before := submit(t, e, r, "uncertain")
	if before.Pending == nil || before.Pending.Action != "create" {
		t.Fatal(before)
	}
	useBundledProvider(t, e, "openai", "-cli")
	calls := len(w.calls)
	w.replies["lookup"] = problem("uncertain", "waiting")
	op, err := e.Resume(ctx, r.ID)
	if err != nil || op.Status != "uncertain" || op.Pending == nil || op.Pending.ID != before.Pending.ID ||
		len(w.calls) != calls+1 || w.calls[calls].Action != "lookup" || state(t, e).Machines[r.Name] == nil {
		t.Fatal(op, err, w.calls)
	}
	w.replies["lookup"] = problem("failed", "not_created")
	op, err = e.Resume(ctx, r.ID)
	if err != nil || op.Reason != "not_created" || op.Pending != nil || len(w.calls) != calls+2 ||
		w.calls[calls+1].Action != "lookup" || len(state(t, e).Machines) != 0 {
		t.Fatal(op, err, w.calls)
	}
}

func TestProviderTurnCloudPool(t *testing.T) {
	e, _, _ := provisionLab(t)
	p := turnPool(t)
	pro, err := profile.Load(p.File, p.Profile)
	if err != nil {
		t.Fatal(err)
	}
	e.Policy.Profiles[p.Profile] = pro.Digest
	e.Policy.CloudPool = p
	d := useBundledProvider(t, e, "openai", "-cli")
	d.Supports = append(d.Supports, firstTask)
	e.Policy.Providers["openai"] = d
	e.Invoke = func(context.Context, Call) Reply { t.Fatal("unexpected provider call"); return Reply{} }
	for _, dry := range []bool{true, false} {
		x, err := e.CloudRun(ctx, "new-request", turnArgs, dry, time.Time{})
		plan, ok := x.(Plan)
		if err != nil || !ok || !slices.Equal(plan.Obstacles, []string{"provider_turn_unconfirmed"}) {
			t.Fatal(x, err)
		}
	}
	if _, err := os.Stat(e.Path); !os.IsNotExist(err) {
		t.Fatal("refusal created state", err)
	}
}

func TestProviderTurnWarmNoReplenishment(t *testing.T) {
	e, _ := warmLab(t)
	e.Simulated = false
	p, err := profile.Load(e.Policy.Warm.File, "pilot")
	if err != nil {
		t.Fatal(err)
	}
	e.Policy.Profiles = map[string]string{p.Name: p.Digest}
	d := useBundledProvider(t, e, "anthropic", "-cli")
	zero := 0
	d.Cost = &zero
	d.Mode = "automatic"
	d.Limit = 6
	d.Supports = []string{"tool:git", "t3"}
	e.Policy.Providers["anthropic"] = d
	e.Invoke = func(context.Context, Call) Reply { t.Fatal("replenished with blocked driver"); return Reply{} }
	r := warm(t, e)
	warmHas(t, r, "", "provider_turn_unconfirmed")
	if r.Occupied != 0 || r.Ready != 0 || len(state(t, e).Operations) > 0 {
		t.Fatal(r)
	}
}

func TestProviderTurnIndependentCompute(t *testing.T) {
	e, w, file := provisionLab(t)
	req := createRequest(file, "anthropic", "plain")
	submit(t, e, req, "completed")
	m := state(t, e).Machines[req.Name]
	before := len(w.calls)
	d := useBundledProvider(t, e, "anthropic", "-cli")
	useBundledProvider(t, e, "openai", "-cli")
	args := []string{firstTask}
	e.Policy.CloudPool = &CloudPool{Profile: "plain", File: file, Provision: "anthropic", Targets: []string{m.Name}, Commands: [][]string{args}}
	e.Policy.Workloads = Workloads{Compute: d, Targets: map[string]WorkTarget{m.Name: projectQueueGrant(m)}}
	if r, err := e.CloudDoctor(file, "plain"); err != nil || r.Selected != "" || r.Reuse.State != providerTurnUnconfirmed {
		t.Fatal(r, err)
	}
	for _, run := range []func(context.Context, string, []string, bool, time.Time) (any, error){e.CloudRun, e.ReuseCloud} {
		for _, dry := range []bool{true, false} {
			got, err := run(ctx, "turn-required", args, dry, time.Time{})
			p, ok := got.(Plan)
			if err != nil || !ok || p.ID != "turn-required" || p.CostKnown || len(p.Steps) != 0 ||
				!slices.Equal(p.Obstacles, []string{providerTurnUnconfirmed}) {
				t.Fatal(got, err)
			}
		}
	}
	if _, err := e.RunJob(ctx, "compute", "plain", m.Name, "direct", args); err != ErrPolicy {
		t.Fatal(err)
	}
	if _, err := e.ProvisionJob(ctx, "compute", "plain", "new-vm", "provision", "anthropic", file, args); err != ErrPolicy {
		t.Fatal(err)
	}
	if s := state(t, e); len(s.Jobs) != 0 || len(s.Operations) != 1 || len(w.calls) != before {
		t.Fatal("blocked request changed work", s, w.calls)
	}
	// A previous VM with an approved independent executor still has value.
	// The local provider decision must leave that capability intact.
	bin := filepath.Join(filepath.Dir(e.Path), "executor")
	script := `#!/usr/bin/env python3
import json,pathlib,sys
q=json.load(sys.stdin)
assert q.pop("action")=="submit" and q.pop("argv")==["git-roundtrip-v1"]
pathlib.Path("effect").touch(exist_ok=False)
print(json.dumps(dict(q,status="succeeded",exitCode=0)))
`
	if err := os.WriteFile(bin, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(bin)
	if err != nil {
		t.Fatal(err)
	}
	e.Policy.Workloads.Compute = Driver{Mode: "automatic", Path: bin, SHA: sha, Limit: 1, Supports: []string{"receipt-v1"}}
	if r, err := e.CloudDoctor(file, "plain"); err != nil || r.Selected != "" || r.Reuse.State != "ready" || r.Reuse.Ready != 1 {
		t.Fatal(r, err)
	}
	got, err := e.ReuseCloud(ctx, "approved", args, false, time.Time{})
	j, ok := got.(JobReply)
	if err != nil || !ok || j.Status != "succeeded" || j.Name != m.Name || j.ReceiptID == "" {
		t.Fatal(got, err)
	}
	e.Policy.Workloads.Compute = d
	for _, run := range []func(context.Context, string, []string, bool, time.Time) (any, error){e.CloudRun, e.ReuseCloud} {
		got, err = run(ctx, "approved", args, false, time.Time{})
		result, ok := got.(JobReply)
		if err != nil || !ok || result.Status != j.Status || result.ReceiptID != j.ReceiptID {
			t.Fatal(got, err)
		}
	}
	if s := state(t, e); len(s.Jobs) != 1 || len(s.Operations) != 1 || len(w.calls) != before {
		t.Fatal("unexpected work", s, w.calls)
	}
}

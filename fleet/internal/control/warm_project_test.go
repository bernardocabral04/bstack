package control

import (
	"testing"
	"time"
)

func TestWarmProjectPolicy(t *testing.T) {
	args := []string{projectTask, "fleet", "sha256:" + hash("revision"), "go", "test"}
	p := CloudPool{Profile: "pilot", UseWarmProjects: true, Commands: [][]string{args}}
	if !p.valid() {
		t.Fatal("project-only pool refused")
	}
	for i, change := range []func(*CloudPool){
		func(p *CloudPool) { p.UseWarmProjects = false },
		func(p *CloudPool) { p.UseWarm = true },
		func(p *CloudPool) { p.Targets = []string{"alpha"} },
		func(p *CloudPool) { p.Provision = "anthropic" },
		func(p *CloudPool) { p.VerifyOnDemand = true },
		func(p *CloudPool) { p.Commands = [][]string{args, {firstTask}} },
		func(p *CloudPool) { p.Commands = [][]string{{projectTask, "fleet", "latest", "go"}} },
		func(p *CloudPool) { p.Commands = [][]string{args[:3]} },
	} {
		q := p
		change(&q)
		if q.valid() {
			t.Fatal("unsafe or empty policy", i)
		}
	}
}

func TestWarmProjectAdmission(t *testing.T) {
	e, _ := warmLab(t)
	fill(t, e)
	s := state(t, e)
	names := e.WarmCandidates(s)
	args := []string{projectTask, "fleet", "sha256:" + hash("revision"), "go", "test"}
	p := &CloudPool{Profile: "pilot", UseWarmProjects: true, Commands: [][]string{args}}
	e.Policy.CloudPool = p
	w := &e.Policy.Workloads
	w.Compute.Supports = []string{projectTask, "receipt-v1"}
	w.Targets = map[string]WorkTarget{}
	run := func(dry bool) (any, error) { return e.CloudRun(ctx, "project", args, dry, time.Time{}) }
	if _, err := run(true); err != ErrBusy {
		t.Fatal("no grant", err)
	}
	m := s.Machines[names[1]]
	grant := WorkTarget{m.Generation, m.EnvironmentID, m.ExternalID, m.BootID, []string{"compute"}}
	w.Targets[m.Name] = grant
	if result, err := run(true); err != nil || result.(Plan).Name != m.Name {
		t.Fatal("wrong preview", result, err)
	}
	for _, change := range []func(*WorkTarget){
		func(g *WorkTarget) { g.Generation++ },
		func(g *WorkTarget) { g.Boot = "other" },
		func(g *WorkTarget) { g.Environment = "other" },
		func(g *WorkTarget) { g.External = "other" },
		func(g *WorkTarget) { g.Modes = []string{"thread"} },
	} {
		other := grant
		change(&other)
		w.Targets[m.Name] = other
		if _, err := e.runJob(ctx, "compute", "pilot", "", "project", args, true); err != ErrBusy {
			t.Fatal("stale grant", err)
		}
	}
	w.Targets[m.Name] = grant
	e.Policy.Warm.Drain = true
	if _, err := run(false); err != ErrBusy {
		t.Fatal("draining", err)
	}
	e.Policy.Warm.Drain = false
	if _, err := run(false); err != nil {
		t.Fatal(err)
	}
	after := state(t, e)
	if j := after.Jobs["project"]; j.Name != m.Name || j.ProjectSource != hash("revision") || len(after.Operations) != len(s.Operations) {
		t.Fatal(j)
	}
}

// An ordinary cycle must wait for discard without opening a retirement.
// A retirement that lost admission to the project can already be in the
// queue, or blocked by reserve (including on an older controller).
func TestWarmProjectRetirement(t *testing.T) {
	for _, path := range []string{"normal", "queued", "blocked", "manual"} {
		t.Run(path, func(t *testing.T) {
			e, now := warmLab(t)
			e.Policy.Warm.MinReady, e.Policy.Warm.MaxMachines = 1, 1
			e.Policy.Workloads.Compute.Supports = []string{projectTask, "receipt-v1"}
			fill(t, e)
			s := state(t, e)
			m := s.Machines[e.WarmCandidates(s)[0]]
			args := []string{projectTask, "fleet", "sha256:" + hash("revision"), "go", "test"}
			if _, err := e.RunJob(ctx, "compute", "pilot", m.Name, "project", args); err != nil {
				t.Fatal(err)
			}
			req := Request{ID: warmRetirement(m), Action: "destroy", Name: m.Name, Generation: m.Generation}
			if path == "queued" {
				submit(t, e, req, "queued")
			}
			zero := 0
			warmEnd(t, e, "project", "succeeded", &zero)
			if path == "blocked" || path == "manual" {
				if path == "manual" {
					req.ID = "operator"
				}
				submit(t, e, req, "blocked")
			}
			for range 2 {
				r := warm(t, e)
				warmHas(t, r, "", "project_result_pending")
				if r.Quarantined != 1 || r.Occupied != 1 || r.Ready != 0 || r.Machines[0].Reason != warmDirty {
					t.Fatal(r)
				}
				*now = now.Add(3 * time.Hour)
				e.Policy.Warm.Drain = true
			}
			if path == "normal" && state(t, e).Operations[req.ID] != nil {
				t.Fatal("premature retirement")
			}
			if err := e.update(func(s *State) error {
				j := s.Jobs["project"]
				j.ProjectClosed = hash("manifest")
				s.Jobs[j.ID] = j
				return nil
			}); err != nil {
				t.Fatal(err)
			}
			r := warm(t, e)
			if path == "manual" {
				warmHas(t, r, "", "operation_unresolved")
				return
			}
			kind := "reconcile"
			if path == "normal" {
				kind = "retire"
			}
			warmHas(t, r, kind)
			if r.Action.ID != req.ID || r.Action.Status != "completed" || r.Occupied != 0 {
				t.Fatal(r, r.Action)
			}
		})
	}
}

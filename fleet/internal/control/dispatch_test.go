package control

import (
	"path/filepath"
	"testing"
	"time"
)

func dispatchLab(t *testing.T, enabled bool) *Engine {
	t.Helper()
	e := managedLab(t)
	file, err := filepath.Abs("../../examples/pilot.yaml")
	if err != nil {
		t.Fatal(err)
	}
	e.Policy.CloudPool = &CloudPool{ResumeProvisioned: enabled, Profile: "pilot", File: file, Provision: "anthropic", Commands: [][]string{{firstTask}}}
	v, err := e.CloudRun(ctx, "ticket", []string{firstTask}, false, time.Time{})
	op, ok := v.(*Operation)
	if err != nil || !ok || op.Status != "queued" || (op.DispatchPolicy != "") != enabled {
		t.Fatal(v, err)
	}
	return elected(t, e, nil)
}

func TestDispatchManagerTakeover(t *testing.T) {
	e := dispatchLab(t, true)
	op, err := e.drive(ctx, provisionID("ticket"), false)
	if err != nil || op.Status != "completed" || op.DispatchIdentity == "" {
		t.Fatal(op, err)
	}
	before := state(t, e)
	if len(before.Jobs) != 0 {
		t.Fatal("job before dispatch")
	}
	standby := elected(t, e, before)
	if _, err = e.dispatchProvisioned(ctx, before); err != ErrConflict {
		t.Fatal("old manager", err)
	}
	for range 2 {
		if err := standby.Tick(ctx, standby.leader.Writer); err != nil {
			t.Fatal(err)
		}
	}
	s := state(t, standby)
	j := s.Jobs["ticket"]
	if len(s.Jobs) != 1 || j.Status != "running" || !cloudOwner(s, j) {
		t.Fatal(s.Jobs)
	}
	if _, err = standby.QueryJob(ctx, "status", "ticket"); err != nil {
		t.Fatal(err)
	}
	if err = standby.Tick(ctx, standby.leader.Writer); err != nil {
		t.Fatal(err)
	}
	s = state(t, standby)
	if len(s.Operations) != 2 || len(s.Machines) != 0 || s.Jobs["ticket"].Status != "succeeded" {
		t.Fatal(s)
	}
}

func TestDispatchWithdrawn(t *testing.T) {
	e := dispatchLab(t, true)
	e.Policy.CloudPool.ResumeProvisioned = false
	if err := e.Tick(ctx, e.leader.Writer); err != nil {
		t.Fatal(err)
	}
	s := state(t, e)
	if s.Operations[provisionID("ticket")].Reason != "dispatch_withdrawn" || len(s.Machines) != 0 || len(s.Jobs) != 0 {
		t.Fatal(s)
	}
}

func TestDispatchBinding(t *testing.T) {
	e := dispatchLab(t, true)
	if _, err := e.drive(ctx, provisionID("ticket"), false); err != nil {
		t.Fatal(err)
	}
	for _, test := range []string{"unchanged", "generation", "boot", "profile", "adapter", "authority", "policy", "legacy", "intent", "stale", "missing", "busy"} {
		t.Run(test, func(t *testing.T) {
			worker := *e
			s := state(t, e)
			op := s.Operations[provisionID("ticket")]
			m := s.Machines[op.Name]
			switch test {
			case "generation":
				m.Generation++
			case "boot":
				m.BootID += "other"
			case "profile":
				m.Profile.Digest = "changed"
			case "adapter":
				worker.Policy.Workloads.Compute.SHA = "changed"
			case "authority":
				worker.Policy.Workloads.Authority = &Authority{}
			case "policy":
				worker.Policy.CloudPool = nil
			case "legacy":
				op.DispatchPolicy = ""
			case "intent":
				op.JobIntent = "other"
			case "stale":
				m.Observed = m.Observed.Add(-6 * time.Minute)
			case "missing":
				delete(s.Machines, op.Name)
			case "busy":
				s.Operations["pending"] = &Operation{Plan: Plan{Request: Request{Name: op.Name}}, Status: "queued"}
			}
			if got := worker.dispatchArgs(s, op); (got != nil) != (test == "unchanged") {
				t.Fatal(got)
			}
		})
	}
}

func TestDispatchNotRetroactive(t *testing.T) {
	e := dispatchLab(t, false)
	e.Policy.CloudPool.ResumeProvisioned = true
	if err := e.Tick(ctx, e.leader.Writer); err != nil {
		t.Fatal(err)
	}
	s := state(t, e)
	if len(s.Jobs) != 0 || s.Operations[provisionID("ticket")].Status != "completed" {
		t.Fatal(s)
	}
}

func TestDispatchWithdrawDuringPreflight(t *testing.T) {
	for _, phase := range []string{"reserved", "pending", "checked", "creating"} {
		t.Run(phase, func(t *testing.T) {
			e := dispatchLab(t, true)
			id := provisionID("ticket")
			if err := e.update(func(s *State) error {
				o := s.Operations[id]
				o.Steps = append([]string{stagePreflight}, o.Steps...)
				if !e.reserve(s, o) {
					t.Fatal(o.Reason)
				}
				switch phase {
				case "pending":
					o.Pending = &Call{Action: stagePreflight}
				case "checked":
					o.Index = 1
				case "creating":
					o.Index = 1
					o.Pending = &Call{Action: "create"}
				}
				return nil
			}); err != nil {
				t.Fatal(err)
			}
			e.Policy.CloudPool.ResumeProvisioned = false
			if phase == "creating" {
				s := state(t, e)
				op := s.Operations[id]
				if e.withdrawDispatch(s, op) || op.Pending == nil || len(s.Machines) != 1 {
					t.Fatal("lost create to reconcile")
				}
				return
			}
			if err := e.Tick(ctx, e.leader.Writer); err != nil {
				t.Fatal(err)
			}
			s := state(t, e)
			o := s.Operations[id]
			if o.Status != "failed" || o.Reason != "dispatch_withdrawn" || o.Pending != nil || len(s.Machines)+len(s.Jobs) != 0 {
				t.Fatal(o, s.Machines, s.Jobs)
			}
		})
	}
}

func TestDispatchClientKeepsReceipt(t *testing.T) {
	e := dispatchLab(t, true)
	id := provisionID("ticket")
	if op, err := e.drive(ctx, id, false); err != nil || op.Status != "completed" {
		t.Fatal(op, err)
	}
	now := e.now()
	e.Now = func() time.Time { return now.Add(6 * time.Minute) }
	for _, why := range []string{"observation_expired", "dispatch_withdrawn"} {
		if why == "dispatch_withdrawn" {
			e.Policy.Revision += "x"
		}
		got, err := e.CloudRun(ctx, "ticket", []string{firstTask}, false, time.Time{})
		op, ok := got.(*Operation)
		if err != nil || !ok || op.ID != id || op.Status != "blocked" || op.Reason != why {
			t.Fatal(got, err)
		}
		s := state(t, e)
		if len(s.Operations) != 1 || s.Operations[id].Status != "completed" || len(s.Jobs) != 0 {
			t.Fatal("mutated original operation")
		}
	}
}

package control

import (
	"context"
	"slices"
	"testing"
	"time"
)

func TestWarmVerifyOnDemand(t *testing.T) {
	for _, outcome := range []string{"ok", "uncertain", "withdrawn"} {
		t.Run(outcome, func(t *testing.T) {
			e, clock := warmLab(t)
			fill(t, e)
			*clock = clock.Add(6 * time.Minute)
			args := []string{firstTask}
			e.Policy.CloudPool = &CloudPool{UseWarm: true, VerifyOnDemand: true, Profile: "pilot", File: e.Policy.Warm.File, Commands: [][]string{args}, Provision: "anthropic"}
			checks := 0
			e.Invoke = func(_ context.Context, c Call) Reply {
				if c.Action == "create" {
					t.Fatal("unexpected provisioning")
				}
				if c.Action == "verify" {
					checks++
					if outcome == "uncertain" {
						return Reply{Version: 1, Status: "uncertain", Reason: "timeout"}
					}
				}
				return e.simulate(c)
			}
			run := func(dry bool) any {
				v, err := e.CloudRun(ctx, "test", args, dry, time.Time{})
				if err != nil {
					t.Fatal(err)
				}
				return v
			}
			plan := run(true).(Plan)
			if plan.Action != "verify" || !slices.Contains(plan.Warnings, "verification_consumes_turn") || checks != 0 || len(state(t, e).Operations) != 2 {
				t.Fatal(plan)
			}
			if outcome == "withdrawn" {
				op, err := e.Submit(ctx, plan.Request, true)
				if err != nil {
					t.Fatal(err)
				}
				e.Policy.CloudPool.VerifyOnDemand = false
				op, err = e.drive(ctx, op.ID, false)
				if err != nil || op.Reason != "warm_check_withdrawn" || checks != 0 {
					t.Fatal(err, op, checks)
				}
				return
			}
			for range 2 {
				reply := run(false)
				if outcome == "uncertain" {
					op, ok := reply.(*Operation)
					if !ok || op.Status != "uncertain" || len(state(t, e).Jobs) != 0 {
						t.Fatal(reply)
					}
				} else {
					j, ok := reply.(JobReply)
					if !ok || j.Name != plan.Name || j.Generation != plan.Generation {
						t.Fatal(reply)
					}
				}
			}
			if checks != 1 || len(state(t, e).Operations) != 3 || len(state(t, e).Machines) != 2 {
				t.Fatal(checks)
			}
		})
	}
}

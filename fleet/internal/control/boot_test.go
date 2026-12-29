package control

import (
	"context"
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"
)

func TestAnthropicWakeRechecksBothDirections(t *testing.T) {
	e := lab(t)
	submit(t, e, create("alpha"), "completed")
	submit(t, e, create("beta"), "completed")
	r := Request{ID: "wake-alpha", Action: "wake", Name: "alpha", Generation: 1}
	p, err := e.ProvisionPreview(r)
	if err != nil || !slices.Equal(p.Steps, []string{"wake", recoverIfRebooted, "verify", "integrations", "mesh"}) {
		t.Fatal(p, err)
	}
	var calls []string
	e.Invoke = func(_ context.Context, c Call) Reply {
		reply := e.simulate(c)
		if c.Source != nil {
			calls = append(calls, "mesh-"+c.Action)
			return reply
		}
		calls = append(calls, c.Action)
		if c.Action == "recover" {
			s := state(t, e)
			if s.Machines["alpha"].Phase == "ready" || len(s.Links) != 2 {
				t.Fatal(s.Machines, s.Links)
			}
			for _, l := range s.Links {
				if l.Verified {
					t.Fatal("stale proof", l)
				}
			}
		}
		if c.Action == "integrations" && c.BootID != "newboot" {
			t.Fatal(c)
		}
		reply.BootID = "newboot"
		return reply
	}
	o := submit(t, e, r, "completed")
	submit(t, e, r, "completed")
	s := state(t, e)
	if !o.BootChanged || !slices.Equal(calls, []string{"wake", "recover", "verify", "integrations", "mesh-verify", "mesh-verify"}) ||
		s.Machines["alpha"].Phase != "ready" || s.Machines["alpha"].BootID != "newboot" {
		t.Fatal(calls, o, s.Machines["alpha"])
	}
	for _, l := range s.Links {
		if !l.Verified {
			t.Fatal(l)
		}
	}
}

func TestAnthropicWakeConditions(t *testing.T) {
	for _, tc := range []struct {
		name, boot, reason, drift, status string
		auto, repair                      bool
	}{
		{"unchanged", "", "awake", "", "completed", true, false},
		{"reported", "", "rebooted", "", "completed", true, true},
		{"manual", "new", "rebooted", "", "completed", false, false},
		{"missing-wake-identity", "new", "awake", "wake", "uncertain", true, false},
		{"second-reboot", "new", "rebooted", "recover", "uncertain", true, true},
		{"verify-drift", "new", "rebooted", "verify", "uncertain", true, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			e := lab(t)
			submit(t, e, create("alpha"), "completed")
			if err := e.update(func(s *State) error { s.Machines["alpha"].Profile.AutoRecover = tc.auto; return nil }); err != nil {
				t.Fatal(err)
			}
			n := 0
			e.Invoke = func(_ context.Context, c Call) Reply {
				reply := e.simulate(c)
				if tc.boot != "" {
					reply.BootID = tc.boot
				}
				if c.Action == "wake" {
					reply.Reason = tc.reason
				}
				if c.Action == "recover" {
					n++
				}
				if c.Action == tc.drift {
					if c.Action == "wake" {
						reply.EnvironmentID = ""
					} else {
						reply.BootID = "third"
					}
				}
				return reply
			}
			o := submit(t, e, Request{ID: "wake", Action: "wake", Name: "alpha"}, tc.status)
			if (n == 1) != tc.repair || n > 1 {
				t.Fatal(n, o)
			}
			if tc.status == "uncertain" && (o.Reason != "identity_mismatch" || state(t, e).Machines["alpha"].Phase != "quarantined") {
				t.Fatal(o)
			}
		})
	}
}

func TestAnthropicWakeLostRecovery(t *testing.T) {
	e := lab(t)
	submit(t, e, create("alpha"), "completed")
	d := e.Policy.Providers["anthropic"]
	d.Path = "/lab/fleet-anthropic-cli"
	e.Policy.Providers["anthropic"] = d
	var id string
	var calls []string
	e.Invoke = func(_ context.Context, c Call) Reply {
		calls = append(calls, c.Action)
		switch c.Action {
		case "recover":
			id = c.ID
			return problem("uncertain", "result_pending")
		case "check_recover":
			if c.ID != id || id == "" {
				t.Fatal(c)
			}
		}
		reply := e.simulate(c)
		reply.BootID = "newboot"
		return reply
	}
	r := Request{ID: "wake", Action: "wake", Name: "alpha"}
	submit(t, e, r, "uncertain")
	if state(t, e).Machines["alpha"].Phase == "ready" {
		t.Fatal("unconfirmed recovery")
	}
	other := *e
	o, err := other.Resume(ctx, r.ID)
	if err != nil || o.Status != "completed" || !slices.Equal(calls, []string{"wake", "recover", "check_recover", "verify", "integrations"}) {
		t.Fatal(calls, o, err)
	}
}

func TestAnthropicObservationCannotAcknowledgeReboot(t *testing.T) {
	e := lab(t)
	submit(t, e, create("alpha"), "completed")
	before := state(t, e).Machines["alpha"].BootID
	e.Invoke = func(_ context.Context, c Call) Reply {
		reply := e.simulate(c)
		reply.BootID = "newboot"
		return reply
	}
	o := submit(t, e, Request{ID: "observe", Action: "health", Name: "alpha"}, "failed")
	m := state(t, e).Machines["alpha"]
	if o.Reason != "boot_changed" || m.BootID != before || m.Phase != "degraded" {
		t.Fatal(o, m)
	}
	e.Invoke = func(_ context.Context, c Call) Reply {
		reply := e.simulate(c)
		reply.BootID, reply.Verified, reply.Reason = "newboot", false, "busy"
		return reply
	}
	if o := submit(t, e, Request{ID: "busy", Action: "health", Name: "alpha"}, "failed"); o.Reason != "busy" {
		t.Fatal(o)
	}
}

func TestWarmWakeOnDemand(t *testing.T) {
	for _, outcome := range []string{"same", "reboot", "withdraw", "drain", "expired"} {
		t.Run(outcome, func(t *testing.T) {
			e, clock := warmLab(t)
			path := filepath.Join(t.TempDir(), "auto.yaml")
			if err := os.WriteFile(path, []byte("version: 1\ndefaultProfile: pilot\nprofiles:\n  pilot:\n    tools: {git: required}\n    t3: {server: required}\n    lifecycle: {autoRecover: true}\n"), 0600); err != nil {
				t.Fatal(err)
			}
			e.Policy.Warm.File = path
			warmPool(e)
			p := e.Policy.CloudPool
			p.WakeOnDemand = true
			p.VerifyOnDemand = false
			if p.valid() {
				t.Fatal("wake requires explicit verification policy")
			}
			p.VerifyOnDemand = true
			fill(t, e)
			*clock = clock.Add(6 * time.Minute)
			if outcome == "expired" {
				*clock = clock.Add(98 * time.Minute)
			}
			args := []string{firstTask}
			v, err := e.CloudRun(ctx, "pending", args, true, time.Time{})
			if err != nil {
				t.Fatal(err)
			}
			plan := v.(Plan)
			if !slices.Equal(plan.Steps, []string{"wake", recoverIfRebooted, "verify", "mesh"}) || !slices.Contains(plan.Warnings, "recovery_may_consume_turn") {
				t.Fatal(plan)
			}
			var calls []string
			e.Invoke = func(_ context.Context, c Call) Reply {
				calls = append(calls, c.Action)
				r := e.simulate(c)
				if outcome != "same" {
					r.BootID = "newboot"
				}
				if c.Action == "wake" {
					switch outcome {
					case "withdraw":
						p.WakeOnDemand = false
					case "drain":
						e.Policy.Warm.Drain = true
					case "expired":
						*clock = clock.Add(2 * time.Minute)
					}
				}
				return r
			}
			v, err = e.CloudRun(ctx, "pending", args, false, time.Time{})
			if err != nil {
				t.Fatal(err)
			}
			switch outcome {
			case "same", "reboot":
				want := []string{"wake", "verify"}
				if outcome == "reboot" {
					want = []string{"wake", "recover", "verify"}
				}
				job, ok := v.(JobReply)
				if !ok || job.Name != plan.Name || !slices.Equal(calls, want) || outcome == "reboot" && job.Boot != "newboot" {
					t.Fatal(v, calls)
				}
			default:
				op, ok := v.(*Operation)
				if !ok || op.Reason != "warm_check_withdrawn" || len(state(t, e).Jobs) != 0 || !slices.Equal(calls, []string{"wake"}) {
					t.Fatal(v, calls)
				}
			}
		})
	}
}

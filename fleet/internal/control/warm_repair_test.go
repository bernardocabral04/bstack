package control

import (
	"context"
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"
)

func repairLab(t *testing.T, n int) (*Engine, *time.Time, string) {
	t.Helper()
	e, now := warmLab(t)
	p := e.Policy.Warm
	p.MinReady, p.MaxMachines, p.MaxCreationsPerDay = n, n, n
	p.File = filepath.Join(t.TempDir(), "repair.yaml")
	if err := os.WriteFile(p.File, []byte("version: 1\ndefaultProfile: pilot\nprofiles:\n  pilot:\n    tools: {git: required}\n    t3: {server: required}\n    lifecycle: {autoRecover: true}\n"), 0600); err != nil {
		t.Fatal(err)
	}
	d := e.Policy.Providers["anthropic"]
	price := 10
	d.Cost, d.Supports = &price, []string{warmPresence, warmRepair, "recover", releaseProof}
	e.Policy.Budget, e.Policy.Providers["anthropic"] = price*n, d
	fill(t, e)
	name := e.WarmCandidates(state(t, e))[0]
	e.Invoke = func(_ context.Context, c Call) Reply {
		switch c.Action {
		case "destroy":
			return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
		case "check_release":
			return problem("blocked", "still_running")
		}
		r := observed(e, c)
		if c.Action == "observe" && c.Name == name {
			r.Status, r.Reason = "blocked", "t3_stopped"
		}
		if c.Action == "recover" {
			r.Reason = "restarted"
		}
		return r
	}
	submit(t, e, Request{ID: "stopped", Action: "health", Name: name, Generation: 1}, "failed")
	return e, now, name
}

func TestWarmRepairOnceAtCeiling(t *testing.T) {
	e, now, name := repairLab(t, 6)
	before := state(t, e).Machines[name]
	_, step := e.warmAssess(state(t, e), e.Policy.Warm)
	if step == nil || step.Kind != "repair" {
		t.Fatal(step)
	}
	if err := e.Tick(ctx, "owner"); err != nil {
		t.Fatal(err)
	}
	s := state(t, e)
	after := s.Machines[name]
	if o := s.Operations[step.ID]; o == nil || o.Status != "completed" || after.Endpoint != before.Endpoint ||
		after.BootID != before.BootID || after.PresenceUntil == nil || !after.PresenceUntil.Equal(now.Add(45*time.Second)) {
		t.Fatal(o, before, after)
	}
	submit(t, e, step.request, "completed") // another controller saw the same failure
	r := warm(t, e)
	if r.Action != nil || r.Ready != 6 || r.Occupied != 6 || r.Cost.CloudCreated != 6 || r.Cost.Day != 60 || r.Cost.Reserved != 60 {
		t.Fatal(r)
	}
	*now = now.Add(45 * time.Second)
	if len(e.WarmCandidates(state(t, e))) != 0 {
		t.Fatal("repair extended a short proof")
	}
	if err := e.Tick(ctx, "owner"); err != nil {
		t.Fatal(err)
	}
	r = warm(t, e)
	warmHas(t, r, "release", "max_machines", "cleanup_pending")
	if r.Occupied != 6 || r.Cost.Day != 60 || r.Cost.Reserved != 60 || r.Cost.Unreleased != 10 {
		t.Fatal(r)
	}
	count := 0
	for _, o := range state(t, e).Operations {
		if o.Action == "recover" {
			count++
		}
	}
	if count != 1 {
		t.Fatalf("%d repair attempts", count)
	}
}

func TestWarmRepairRequiresTwoFreshReceipts(t *testing.T) {
	for _, stage := range []string{"recover", "verify"} {
		for label, change := range map[string]func(*Reply){
			"boot":        func(r *Reply) { r.BootID = "other" },
			"session":     func(r *Reply) { r.ExternalID = "" },
			"environment": func(r *Reply) { r.EnvironmentID = "other" },
			"challenge":   func(r *Reply) { r.ProbeID = "old" },
			"expired":     func(r *Reply) { r.Expires = r.Expires.Add(-time.Minute) },
			"unverified":  func(r *Reply) { r.Verified = false },
			"wrongReason": func(r *Reply) { r.Reason = "archived" },
			"uncertain":   func(r *Reply) { *r = problem("uncertain", "lost_reply") },
		} {
			t.Run(stage+"/"+label, func(t *testing.T) {
				e, _, name := repairLab(t, 1)
				old := e.Invoke
				var calls []string
				e.Invoke = func(ctx context.Context, c Call) Reply {
					calls = append(calls, c.Action)
					r := old(ctx, c)
					if c.BootID != r.BootID {
						t.Fatal(c, r)
					}
					if c.Action == stage {
						change(&r)
					}
					return r
				}
				r := warm(t, e)
				warmHas(t, r, "repair")
				if r.Action.Status != "uncertain" || r.Ready != 0 || r.Occupied != 1 || !slices.Equal(calls, []string{"recover", "verify"}[:map[string]int{"recover": 1, "verify": 2}[stage]]) {
					t.Fatal(r, r.Action, calls)
				}
				e.Invoke = func(context.Context, Call) Reply { t.Fatal("retried uncertain outcome"); return Reply{} }
				if got := warm(t, e); got.Action != nil || got.Occupied != 1 || got.Ready != 0 || got.Machines[0].Name != name {
					t.Fatal(got)
				}
			})
		}
	}
}

func TestWarmRepairWithdrawnBeforeDispatch(t *testing.T) {
	for _, reason := range []string{warmRepair, warmPresence, "recover", "stale", "drain", "profile", "adapter", "retirement"} {
		t.Run(reason, func(t *testing.T) {
			e, now, name := repairLab(t, 1)
			_, step := e.warmAssess(state(t, e), e.Policy.Warm)
			if step == nil || step.Kind != "repair" {
				t.Fatal(step)
			}
			if _, err := e.Submit(ctx, step.request, true); err != nil {
				t.Fatal(err)
			}
			d := e.Policy.Providers["anthropic"]
			switch reason {
			case "stale":
				*now = now.Add(time.Minute)
			case "drain":
				e.Policy.Warm.Drain = true
			case "profile":
				e.Policy.Warm.Profile = "different"
			case "adapter":
				d.SHA = "other"
			case "retirement":
				e.Policy.Warm.MaxAgeSeconds = 3600
			default:
				d.Supports = slices.DeleteFunc(d.Supports, func(v string) bool { return v == reason })
			}
			e.Policy.Providers["anthropic"] = d
			e.Invoke = func(context.Context, Call) Reply { t.Fatal("repair no longer authorized"); return Reply{} }
			o, err := e.Resume(ctx, step.ID)
			if err != nil || o.Status != "failed" || o.Reason != "warm_repair_withdrawn" || state(t, e).Machines[name].Phase != "degraded" {
				t.Fatal(o, err)
			}
		})
	}
}

func TestWarmRepairWithdrawalBetweenCalls(t *testing.T) {
	e, _, name := repairLab(t, 1)
	old := e.Invoke
	e.Invoke = func(ctx context.Context, c Call) Reply {
		if c.Action != "recover" {
			t.Fatal(c.Action)
		}
		e.Policy.Warm.Drain = true
		return old(ctx, c)
	}
	got := warm(t, e)
	if got.Action == nil || got.Action.Reason != "warm_repair_withdrawn" || got.Ready != 0 || got.Occupied != 1 || state(t, e).Machines[name].Phase == "ready" {
		t.Fatal(got)
	}
}

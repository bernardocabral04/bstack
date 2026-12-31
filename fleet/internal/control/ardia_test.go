package control

import (
	"context"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

func ardiaLab(t *testing.T) (*Engine, string) {
	t.Helper()
	e, home := turnLab(t)
	d := e.Policy.Providers["openai"]
	d.Supports = append(d.Supports, ardiaCapability)
	e.Policy.Providers["openai"] = d
	return e, home
}

func loseArdia(t *testing.T, e *Engine, home string) *Operation {
	t.Helper()
	turnFault(t, home, `{"drop":"bootstrap"}`)
	r, err := turnRun(e, 0)
	op, ok := r.(*Operation)
	if err != nil || !ok || !ardiaWaiting(op) || op.Reason != "invalid_receipt" ||
		!e.inspectable(op) || op.Pending.ID != e.ardiaID(op, *op.Pending) {
		t.Fatalf("no bound intent: %+v %v", r, err)
	}
	return op
}

func TestArdiaLostReceipt(t *testing.T) {
	for _, path := range []string{"normal", "wait", "resume", "daemon", "manager"} {
		t.Run(path, func(t *testing.T) {
			e, home := ardiaLab(t)
			advance := turnClock(e)
			if path != "normal" {
				turnFault(t, home, `{"drop":"bootstrap"}`)
			}
			if path == "manager" {
				e.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3}
			}
			want := []string{"preflight", "create", "bootstrap"}
			switch path {
			case "resume":
				o := loseArdia(t, e, home)
				got, err := e.Resume(ctx, o.ID)
				if err != nil || got.Status != "completed" {
					t.Fatal(got, err)
				}
			case "daemon", "manager":
				if _, err := turnRun(e, 0); err != nil {
					t.Fatal(err)
				}
				owner, worker := "scheduler", e
				if path == "manager" {
					worker = elected(t, e, nil)
					owner = worker.leader.Writer
				}
				tick := func() {
					t.Helper()
					if err := worker.Tick(ctx, owner); err != nil {
						t.Fatal(err)
					}
				}
				tick()
				advance(time.Minute - time.Second)
				tick()
				if calls := turnCalls(t, home); !slices.Equal(calls, want) {
					t.Fatal(calls)
				}
				advance(time.Second)
				tick()
				tick()
				if state(t, e).Jobs["proof"].Status != "succeeded" {
					t.Fatal("scheduler did not settle the original turn")
				}
			}
			if path != "normal" {
				want = append(want, "check_bootstrap")
			}
			want = append(want, "verify", "destroy")
			for range 2 {
				r, err := turnRun(e, time.Minute)
				got, ok := r.(CloudResult)
				if err != nil || !ok || got.Job.Status != "succeeded" || got.Job.ReceiptID == "" ||
					got.Cleanup == nil || got.Cleanup.Stage != "cleanup_pending" || got.Cleanup.Reason != "archived" {
					t.Fatalf("%+v %v calls=%v", r, err, turnCalls(t, home))
				}
			}
			if calls := turnCalls(t, home); !slices.Equal(calls, want) || turnSent(t, home) != 1 || used(state(t, e), "openai") != 1 {
				t.Fatal(calls)
			}
		})
	}
}

func TestArdiaBoundedAutomaticChecks(t *testing.T) {
	e, home := ardiaLab(t)
	advance := turnClock(e)
	old := loseArdia(t, e, home)
	turnFault(t, home, `{"invisible":true}`)
	for range 2 {
		r, err := turnRun(e, time.Minute)
		if op, ok := r.(*Operation); err != nil || !ok || op.Status != "uncertain" || op.Pending == nil ||
			op.Pending.ID != old.Pending.ID || ardiaWaiting(op) {
			t.Fatal(r, err)
		}
		advance(time.Hour)
		if err := e.Tick(ctx, "scheduler"); err != nil {
			t.Fatal(err)
		}
	}
	calls := turnCalls(t, home)
	if turnCount(calls, "check_bootstrap") != 3 || turnCount(calls, "bootstrap") != 1 ||
		len(state(t, e).Jobs) != 0 || turnSent(t, home) != 1 {
		t.Fatal(calls)
	}
	turnFault(t, home, "{}")
	got, err := e.Resume(ctx, old.ID)
	if err != nil || got.Status != "completed" {
		t.Fatal(got, err)
	}
	if _, err = e.followArdia(ctx, old); err != nil || turnCount(turnCalls(t, home), "check_bootstrap") != 4 {
		t.Fatal(err, turnCalls(t, home))
	}
}

func TestArdiaRequiresCurrentApproval(t *testing.T) {
	e, home := ardiaLab(t)
	o := loseArdia(t, e, home)
	before := turnCalls(t, home)
	for name, alter := range map[string]func(*Engine, *Driver){
		"capability": func(_ *Engine, d *Driver) { d.Supports = []string{firstTask, "tool:git"} },
		"cli":        func(_ *Engine, d *Driver) { d.Path = filepath.Join(home, "fleet-openai-cli") },
		"digest":     func(_ *Engine, d *Driver) { d.SHA = strings.Repeat("a", 64) },
		"identity":   func(_ *Engine, d *Driver) { d.Supports = append(slices.Clone(d.Supports), "account:other") },
		"budget":     func(x *Engine, _ *Driver) { x.Policy.Budget++ },
		"profile":    func(x *Engine, _ *Driver) { x.Policy.Profiles = nil },
		"pool":       func(x *Engine, _ *Driver) { x.Policy.CloudPool = nil },
		"mode":       func(_ *Engine, d *Driver) { d.Mode = "assisted" },
	} {
		t.Run(name, func(t *testing.T) {
			x := *e
			d := x.Policy.Providers["openai"]
			alter(&x, &d)
			x.Policy.Providers = map[string]Driver{"openai": d}
			if got, err := x.Resume(ctx, o.ID); err != nil || got.Reason != "manual_reconciliation_required" ||
				got.Pending == nil || got.Pending.ID != o.Pending.ID || !slices.Equal(turnCalls(t, home), before) {
				t.Fatal(got, err)
			}
		})
	}
	for name, change := range map[string]func(*State, *Operation){
		"request":    func(_ *State, o *Operation) { o.Pending.ID += "1" },
		"endpoint":   func(_ *State, o *Operation) { o.Pending.Port++ },
		"target":     func(_ *State, o *Operation) { o.Pending.Target = "other" },
		"profile":    func(_ *State, o *Operation) { o.Pending.Profile = nil },
		"generation": func(s *State, o *Operation) { s.Generations[o.Name]++ },
		"resource":   func(s *State, o *Operation) { s.Machines[o.Name].Managed = false },
		"phase":      func(s *State, o *Operation) { s.Machines[o.Name].Phase = "quarantined" },
		"foreign":    func(s *State, o *Operation) { s.Machines[o.Name].ExternalID = "other" },
		"missing":    func(s *State, o *Operation) { delete(s.Machines, o.Name) },
		"intent":     func(_ *State, o *Operation) { o.JobIntent = "other" },
		"old":        func(_ *State, o *Operation) { o.Pending.ID = stepID(o, "bootstrap") },
	} {
		s := state(t, e)
		op := s.Operations[o.ID]
		change(s, op)
		if e.ardiaApproved(s, op, op.Pending) {
			t.Fatal("accepted drift", name)
		}
	}
	journal := filepath.Join(home, ".local/state/fleet/openai/requests", stepID(o, "create")+".json")
	if err := os.Chmod(journal, 0644); err != nil {
		t.Fatal(err)
	}
	if got, err := e.Resume(ctx, o.ID); err != nil || got.Reason != "manual_reconciliation_required" ||
		!slices.Equal(turnCalls(t, home), before) {
		t.Fatal(got, err)
	}
}

func TestArdiaRequiresBoundProof(t *testing.T) {
	e, home := ardiaLab(t)
	o := loseArdia(t, e, home)
	r := readTurn(o)
	if r == nil || r.Prep == nil {
		t.Fatal("missing test record")
	}
	good := Reply{Version: 1, Status: "ok", Reason: "prepared", ProbeID: o.Pending.ID, ExternalID: r.External,
		EnvironmentID: r.Prep.Environment, BootID: r.Prep.Boot}
	for why, change := range map[string]func(*Reply){
		"unbound":          func(r *Reply) { r.ProbeID = "" },
		"wrong proof":      func(r *Reply) { r.ProbeID = "other" },
		"unverified state": func(r *Reply) { r.Verified = true },
		"external":         func(r *Reply) { r.ExternalID = "other" },
		"environment":      func(r *Reply) { r.EnvironmentID = "env_other" },
		"boot":             func(r *Reply) { r.BootID = strings.Repeat("c", 64) },
		"expired":          func(r *Reply) { r.Expires = e.now() },
		"missing reason":   func(r *Reply) { r.Reason = "" },
		"refusal":          func(r *Reply) { r.Status = "blocked" },
		"fault":            func(r *Reply) { r.Status = "failed" },
		"version":          func(r *Reply) { r.Version = 2 },
	} {
		s := state(t, e)
		op := s.Operations[o.ID]
		reply := good
		change(&reply)
		e.applyReply(s, op, "check_bootstrap", reply)
		if op.Status != "uncertain" || op.Pending == nil || op.Pending.ID != o.Pending.ID || s.Machines[o.Name].EnvironmentID != "" {
			t.Fatal(why, op)
		}
	}
	s := state(t, e)
	op := s.Operations[o.ID]
	e.applyReply(s, op, "bootstrap", good)
	if op.Status != "uncertain" || op.Pending == nil {
		t.Fatal("inspection accepted as a fresh bootstrap")
	}
}

func TestArdiaRefusalNeverResends(t *testing.T) {
	e, home := ardiaLab(t)
	live := *e
	e.Invoke = func(c context.Context, call Call) Reply {
		r := live.call(c, call)
		if call.Action == "bootstrap" {
			return problem("blocked", "turn_running")
		}
		return r
	}
	got, err := turnRun(e, time.Minute)
	r, ok := got.(CloudResult)
	if err != nil || !ok || r.Job.Status != "succeeded" || turnCount(turnCalls(t, home), "bootstrap") != 1 || turnSent(t, home) != 1 {
		t.Fatal(got, err, turnCalls(t, home))
	}
}

// A dead owner may have completed the write in the adapter but failed to save
// its receipt. A new leader cannot repeat either the turn or the terminal command.
func TestArdiaLostManager(t *testing.T) {
	e, home := ardiaLab(t)
	advance := turnClock(e)
	e.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3}
	if _, err := turnRun(e, 0); err != nil {
		t.Fatal(err)
	}
	first := elected(t, e, nil)
	first.Invoke = func(c context.Context, call Call) Reply {
		r := e.call(c, call)
		if call.Action == "bootstrap" {
			advance(9 * time.Minute)
		}
		return r
	}
	if err := first.Tick(ctx, first.leader.Writer); err != ErrConflict {
		t.Fatal(err)
	}
	second := elected(t, e, state(t, e))
	if err := second.Tick(ctx, second.leader.Writer); err != nil {
		t.Fatal(err)
	}
	s := state(t, e)
	calls := turnCalls(t, home)
	if s.Jobs["proof"].Status != "succeeded" || !slices.Equal(calls, []string{"preflight", "create", "bootstrap", "check_bootstrap", "verify", "destroy"}) || turnSent(t, home) != 1 {
		t.Fatal(calls, s.Jobs)
	}
}

// A stale follower and a concurrent user asking to resume cannot both claim
// the same uncertain intent. No other step inherits the queued read.
func TestArdiaConcurrentWaiters(t *testing.T) {
	e, home := ardiaLab(t)
	old := loseArdia(t, e, home)
	arrived, release := make(chan struct{}), make(chan struct{})
	live := *e
	e.Invoke = func(c context.Context, call Call) Reply {
		if call.Action == "check_bootstrap" {
			close(arrived)
			<-release
		}
		return live.call(c, call)
	}
	done := make(chan error, 1)
	go func() { _, err := e.followArdia(ctx, old); done <- err }()
	select {
	case <-arrived:
	case err := <-done:
		t.Fatal("no inspection", err)
	case <-time.After(30 * time.Second):
		close(release)
		t.Fatal("inspection timed out")
	}
	other, err := e.followArdia(ctx, old)
	resumed, err2 := e.Resume(ctx, old.ID)
	close(release)
	err3 := <-done
	if err != nil || err2 != nil || err3 != nil || other.Status != "running" || resumed.Status != "running" {
		t.Fatal(other, resumed, err, err2, err3)
	}
	if op, err := e.followArdia(ctx, old); err != nil || op.Status != "completed" || turnCount(turnCalls(t, home), "check_bootstrap") != 1 || turnSent(t, home) != 1 {
		t.Fatal(op, err, turnCalls(t, home))
	}
}

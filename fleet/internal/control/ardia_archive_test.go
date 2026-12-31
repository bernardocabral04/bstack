package control

import (
	"context"
	"slices"
	"strings"
	"testing"
	"time"
)

func archiveLab(t *testing.T) (*Engine, string) {
	t.Helper()
	e, home := ardiaLab(t)
	d := e.Policy.Providers["openai"]
	d.Supports = append(d.Supports, "ardia-check-archive-v1")
	e.Policy.Providers["openai"] = d
	turnFault(t, home, `{"drop":"destroy"}`)
	return e, home
}

func TestArdiaInspectArchive(t *testing.T) {
	for _, path := range []string{"client", "daemon", "resume"} {
		t.Run(path, func(t *testing.T) {
			e, home := archiveLab(t)
			advance := turnClock(e)
			if path != "client" {
				res, err := turnRun(e, 0)
				r, ok := res.(CloudResult)
				if err != nil || !ok || r.Job.Status != "succeeded" || r.Cleanup == nil || r.Cleanup.Status != "uncertain" || r.Cleanup.Pending == nil || !strings.HasPrefix(r.Cleanup.Pending.ID, "archive-") {
					t.Fatal(res, err, turnCalls(t, home))
				}
				if path == "daemon" {
					if err := e.Tick(ctx, "scheduler"); err != nil || turnCount(turnCalls(t, home), "check_archive") != 0 {
						t.Fatal(err)
					}
					advance(time.Minute)
					if err := e.Tick(ctx, "scheduler"); err != nil {
						t.Fatal(err)
					}
					if state(t, e).Operations[r.Cleanup.ID].Stage != "cleanup_pending" {
						t.Fatal("no archive confirmation")
					}
				} else if c, err := e.Resume(ctx, r.Cleanup.ID); err != nil || c.Stage != "cleanup_pending" {
					t.Fatal(c, err)
				}
			}
			for range 2 {
				res, err := turnRun(e, time.Minute)
				r, ok := res.(CloudResult)
				if err != nil || !ok || r.Job.Status != "succeeded" || r.Job.ReceiptID == "" || r.Cleanup == nil || r.Cleanup.Status != "blocked" || r.Cleanup.Stage != "cleanup_pending" || r.Cleanup.Reason != "archived" || r.Cleanup.Pending != nil {
					t.Fatalf("%+v %v %v", r.Cleanup, err, turnCalls(t, home))
				}
			}
			want := []string{"preflight", "create", "bootstrap", "verify", "destroy", "check_archive"}
			if calls := turnCalls(t, home); !slices.Equal(calls, want) || turnSent(t, home) != 1 || used(state(t, e), "openai") != 1 {
				t.Fatal(calls)
			}
		})
	}
}

func TestArdiaArchiveAutoRequiresBinding(t *testing.T) {
	e, home := archiveLab(t)
	res, err := turnRun(e, 0)
	if err != nil {
		t.Fatal(err)
	}
	r := res.(CloudResult)
	before := turnCalls(t, home)
	for name, change := range map[string]func(*State, *Operation){
		"receipt": func(s *State, _ *Operation) {
			j := s.Jobs["proof"]
			j.ReceiptID = hash("different")
			s.Jobs["proof"] = j
		},
		"pending":    func(_ *State, op *Operation) { op.Pending.ID += "b" },
		"target":     func(_ *State, op *Operation) { op.Pending.Target = "other" },
		"generation": func(s *State, op *Operation) { s.Generations[op.Name]++ },
		"owner":      func(s *State, _ *Operation) { delete(s.Operations, provisionID("proof")) },
		"phase":      func(s *State, op *Operation) { s.Machines[op.Name].Phase = "ready" },
		"stage":      func(_ *State, op *Operation) { op.Stage = "drain" },
	} {
		s := state(t, e)
		op := s.Operations[r.Cleanup.ID]
		if !e.ardiaApproved(s, op, op.Pending) {
			t.Fatal("original archive not inspectable")
		}
		change(s, op)
		if e.ardiaApproved(s, op, op.Pending) {
			t.Fatal("accepted drift", name)
		}
	}
	d := e.Policy.Providers["openai"]
	d.Supports = d.Supports[:len(d.Supports)-1]
	e.Policy.Providers["openai"] = d
	if c, err := e.Resume(ctx, r.Cleanup.ID); err != nil || c.Pending == nil || c.Reason != "manual_reconciliation_required" {
		t.Fatal(c, err)
	}
	if !slices.Equal(before, turnCalls(t, home)) {
		t.Fatal("no longer approved", turnCalls(t, home))
	}
}

func TestArdiaArchiveRequiresBothCapabilities(t *testing.T) {
	e, _ := archiveLab(t)
	d := e.Policy.Providers["openai"]
	op := &Operation{Plan: Plan{Request: Request{ID: "release-" + hash("receipt"), Action: "destroy", Provider: "openai"}}}
	if !e.ardiaRetirement(op) {
		t.Fatal("missing retirement")
	}
	d.Supports = []string{firstTask, ardiaArchiveCapability}
	e.Policy.Providers["openai"] = d
	if e.ardiaRetirement(op) {
		t.Fatal("archive opt-in alone cannot bind a turn")
	}
}

func TestArdiaArchiveNoFalseSuccess(t *testing.T) {
	e, home := archiveLab(t)
	real := *e
	e.Invoke = func(c context.Context, call Call) Reply {
		r := real.call(c, call)
		if call.Action == "check_archive" {
			r.Verified = true
		}
		return r
	}
	for range 2 {
		res, err := turnRun(e, time.Minute)
		r, ok := res.(CloudResult)
		if err != nil || !ok || r.Job.Status != "succeeded" || r.Cleanup.Pending == nil ||
			r.Cleanup.Status != "uncertain" || r.Cleanup.Reason != "archive_unconfirmed" {
			t.Fatal(res, err)
		}
	}
	if calls := turnCalls(t, home); turnCount(calls, "check_archive") != 3 || turnCount(calls, "destroy") != 1 || turnSent(t, home) != 1 {
		t.Fatal(calls)
	}
}

func TestArdiaHistoricArchiveKeepsManualRecovery(t *testing.T) {
	e, home := ardiaLab(t)
	turnFault(t, home, `{"drop":"destroy"}`)
	res, err := turnRun(e, time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	r := res.(CloudResult)
	if r.Cleanup.Status != "uncertain" || r.Cleanup.Pending.ID != stepID(r.Cleanup, "destroy") {
		t.Fatal(r.Cleanup)
	}
	d := e.Policy.Providers["openai"]
	d.Supports = append(d.Supports, "ardia-check-archive-v1")
	e.Policy.Providers["openai"] = d
	if _, err := turnRun(e, time.Minute); err != nil || turnCount(turnCalls(t, home), "check_archive") != 0 {
		t.Fatal(err, turnCalls(t, home))
	}
	if got, err := e.Resume(ctx, r.Cleanup.ID); err != nil || got.Reason != "archived" {
		t.Fatal(got, err)
	}
}

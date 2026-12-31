package control

import (
	"context"
	"encoding/json"
	"slices"
	"testing"
	"time"
)

// Simulate the second client precisely inside the provider call. The daemon
// must not inherit a queued purchase after the first client receives its job.
func TestAdmissionDoesNotBuyTwice(t *testing.T) {
	l := newAdmissionLab(t, "elsewhere")
	l.Policy.CloudPool = &CloudPool{Profile: "pilot", File: l.file, Provision: "anthropic", Commands: [][]string{{firstTask}}}
	run := func(id string, dry bool) (any, error) {
		return l.CloudRun(ctx, id, []string{firstTask}, dry, time.Time{})
	}
	invoke, inside := l.Invoke, false
	l.Invoke = func(c context.Context, call Call) Reply {
		if call.Action == "create" && !inside {
			inside = true
			s := state(t, l.Engine)
			if s.Version != 19 || !l.executorFull(s, "compute") || l.executorFull(s, "thread") {
				t.Fatal("missing or cross-mode reservation", s.Version)
			}
			if v, err := run("second", true); err != nil || !slices.Contains(v.(Plan).Obstacles, "compute_full") {
				t.Fatal("preview", v, err)
			}
			if v, err := run("second", false); v != nil || err != ErrBusy {
				t.Fatal("concurrent purchase", v, err)
			}
			if _, err := l.RunJob(ctx, "compute", "pilot", "elsewhere", "other", []string{"true"}); err != ErrBusy {
				t.Fatal("concurrent executor", err)
			}
			l.Policy.CloudPool.Targets = []string{"elsewhere"}
			if got := l.reuseReport(s, s.Machines["elsewhere"].Profile); got.Slots != 0 || got.Ready != 1 || got.State != "compute_full" {
				t.Fatal(got)
			}
			if got := l.reuseExclusions(s, l.Policy.CloudPool, "another", []string{firstTask}); got == nil || got.ExecutorBusy != 1 || got.Occupied != 0 || got.Recommendation != "wait" {
				t.Fatal(got)
			}
			l.Policy.CloudPool.Targets = nil
		}
		return invoke(c, call)
	}
	if v, err := run("first", false); err != nil || v.(JobReply).Status != "running" || !inside {
		t.Fatal(v, err)
	}
	if err := l.Tick(ctx, "owner"); err != nil {
		t.Fatal(err)
	}
	s := state(t, l.Engine)
	if len(l.creates) != 1 || s.Operations[provisionID("second")] != nil || s.Version >= 19 || l.executorUsage(s, "compute", nil) != 1 {
		t.Fatal("slot was bought twice or never transferred", l.creates, s.Version)
	}
	l.sent("submit first")
}

func (l *admissionLab) reserveRequest(id string, cloud bool) Request {
	name := DefaultName("job", id)
	intent := hash([]any{"compute", "pilot", name, []string{"true"}})
	if cloud {
		name = DefaultName("cloud", id)
		intent = cloudBinding(cloudIntent("pilot", name, []string{firstTask}))
	}
	return Request{ID: provisionID(id), Action: "create", Provider: "anthropic", Name: name, Profile: "pilot", File: l.file, JobID: id, JobIntent: intent}
}

func TestAdmissionDeduplicatesAfterJobWasRecorded(t *testing.T) {
	l := newAdmissionLab(t)
	req := l.reserveRequest("ask", false)
	if v, err := l.provision("ask", "true"); err != nil || v.(JobReply).Reason != "workload_approval_required" {
		t.Fatal(v, err)
	}
	if s := state(t, l.Engine); s.Version >= 19 || l.executorFull(s, "compute") {
		t.Fatal("unapproved identity held the slot")
	}
	l.grant(req.Name)
	if v, err := l.provision("ask", "true"); err != nil || v.(JobReply).Status != "running" {
		t.Fatal(v, err)
	}
	before := hash(state(t, l.Engine))
	if op, err := l.submitWith(ctx, req, submission{workload: "compute"}); err != nil || op.Status != "completed" {
		t.Fatal(op, err)
	}
	req.JobIntent = hash("changed")
	if op, err := l.submitWith(ctx, req, submission{workload: "compute"}); err != ErrConflict || op != nil {
		t.Fatal(op, err)
	}
	if hash(state(t, l.Engine)) != before || len(l.creates) != 1 {
		t.Fatal("the old ID wrote new work")
	}
	l.sent("submit ask")
}

func TestAdmissionCompletedHandoff(t *testing.T) {
	l := newAdmissionLab(t, "elsewhere")
	l.Policy.CloudPool = &CloudPool{Profile: "pilot", File: l.file, Provision: "anthropic", Commands: [][]string{{firstTask}}}
	req := l.reserveRequest("first", true)
	op, err := l.submitWith(ctx, req, submission{workload: "compute"})
	if err != nil || op.Status != "completed" || op.Workload != "compute" {
		t.Fatal(op, err)
	}
	s := state(t, l.Engine)
	if s.Version != 19 || len(s.Jobs) != 0 || l.executorUsage(s, "compute", nil) != 1 {
		t.Fatal("lost the reservation between calls")
	}
	if v, err := l.provision("another", "true"); v != nil || err != ErrBusy {
		t.Fatal(v, err)
	}
	at := lastEvent(op)
	l.Now = func() time.Time { return at.Add(5 * time.Minute) }
	if !l.executorFull(s, "compute") {
		t.Fatal("released while the proof was still fresh")
	}
	l.Now = func() time.Time { return at.Add(5*time.Minute + time.Nanosecond) }
	if l.executorFull(s, "compute") {
		t.Fatal("abandoned request blocked later jobs")
	}
	if err := l.update(func(*State) error { return nil }); err != nil {
		t.Fatal(err)
	}
	if s := state(t, l.Engine); s.Version >= 19 || s.Operations[req.ID].Workload != "" {
		t.Fatal("expired reservation persisted")
	}
}

func TestAdmissionReducedLimitDoesNotDeadlock(t *testing.T) {
	l := newAdmissionLab(t)
	l.Policy.Workloads.Compute.Limit = 2
	var ids []string
	at := l.now()
	for i, id := range []string{"first", "second"} {
		l.Now = func() time.Time { return at.Add(time.Duration(i) * time.Second) }
		op, err := l.submitWith(ctx, l.reserveRequest(id, false), submission{queue: true, workload: "compute"})
		if err != nil || op.Status != "queued" {
			t.Fatal(op, err)
		}
		ids = append(ids, op.ID)
	}
	l.Policy.Workloads.Compute.Limit = 1
	if op, err := l.Resume(ctx, ids[1]); err != nil || op.Reason != "executor_full" || len(l.creates) != 0 {
		t.Fatal(op, err, l.creates)
	}
	for _, id := range ids {
		if op, err := l.Resume(ctx, id); err != nil || op.Status != "completed" {
			t.Fatal(op, err)
		}
	}
	if len(l.creates) != 2 || l.executorFull(state(t, l.Engine), "compute") {
		t.Fatal(l.creates)
	}
}

func TestAdmissionResumeAfterRefusal(t *testing.T) {
	l := newAdmissionLab(t, "elsewhere")
	invoke := l.Invoke
	l.Invoke = func(c context.Context, call Call) Reply {
		if call.Action == stagePreflight {
			return problem("blocked", "missing_grant")
		}
		return invoke(c, call)
	}
	req := l.reserveRequest("first", false)
	if op, err := l.submitWith(ctx, req, submission{workload: "compute"}); err != nil || op.Status != "blocked" {
		t.Fatal(op, err)
	}
	l.Invoke = invoke
	l.occupy("elsewhere")
	if op, err := l.Resume(ctx, req.ID); err != nil || op.Reason != "executor_full" || len(l.creates) != 0 {
		t.Fatal(op, err)
	}
	l.release()
	if op, err := l.Resume(ctx, req.ID); err != nil || op.Status != "completed" || len(l.creates) != 1 {
		t.Fatal(op, err)
	}
}

func TestAdmissionReservationState(t *testing.T) {
	l := newAdmissionLab(t)
	req := l.reserveRequest("first", false)
	if _, err := l.submitWith(ctx, req, submission{queue: true, workload: "compute"}); err != nil {
		t.Fatal(err)
	}
	s := state(t, l.Engine)
	if s.Version != 19 {
		t.Fatal(s.Version)
	}
	raw, _ := json.Marshal(s)
	for _, change := range []func(*State, *Operation){
		func(s *State, o *Operation) { s.Version = 18 },
		func(s *State, o *Operation) { o.Workload = "" },
		func(s *State, o *Operation) { o.Workload = "other" },
		func(s *State, o *Operation) { o.JobID = "changed" },
		func(s *State, o *Operation) { o.JobIntent = "" },
		func(s *State, o *Operation) { o.Action = "health" },
		func(s *State, o *Operation) { o.Profile = "other" },
		func(s *State, o *Operation) { o.ArdiaPolicy = hash("test") },
		func(s *State, o *Operation) { o.Status = "cancelled" },
	} {
		fresh, err := l.decode(raw)
		if err != nil {
			t.Fatal(err)
		}
		change(fresh, fresh.Operations[req.ID])
		broken, _ := json.Marshal(fresh)
		if _, err = l.decode(broken); err != ErrState {
			t.Error("accepted a malformed reservation", err)
		}
	}
	// This request is still queued. A submitted creation is covered by
	// TestExecutorUnresolvedCreationRetainsSlot.
	if _, err := l.Cancel(req.ID); err != nil {
		t.Fatal(err)
	}
	if s := state(t, l.Engine); s.Version >= 19 || l.executorFull(s, "compute") {
		t.Fatal("cancelled reservation retained")
	}
}

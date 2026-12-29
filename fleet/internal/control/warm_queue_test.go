package control

import (
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"
)

func queueLab(t *testing.T) *Engine {
	t.Helper()
	e, _ := warmLab(t)
	warmPool(e)
	e.Policy.Workloads.Compute.Supports = []string{"receipt-v1"}
	return e
}

func enqueueTest(t *testing.T, e *Engine, id string) JobReply {
	t.Helper()
	r, err := e.EnqueueWarm(ctx, id, []string{firstTask}, false, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	return r.(JobReply)
}

func TestWarmQueueFIFO(t *testing.T) {
	e := queueLab(t)
	v, err := e.EnqueueWarm(ctx, "z", []string{firstTask}, true, time.Time{})
	if err != nil || v.(Plan).Action != "enqueue" || len(state(t, e).Jobs) != 0 {
		t.Fatal(v, err)
	}
	for _, id := range []string{"z", "a", "z"} {
		if r := enqueueTest(t, e, id); r.Status != "queued" || r.Name != "" || r.ReceiptID != "" {
			t.Fatal(r)
		}
	}
	s := state(t, e)
	raw, _ := json.Marshal(s)
	if len(s.Jobs) != 2 || s.Version != 15 || strings.Contains(string(raw), firstTask) || s.warmHead().ID != "z" {
		t.Fatal(s)
	}
	if err := e.dispatchWarmQueue(ctx, s.warmHead()); err != nil || len(state(t, e).Operations) != 0 {
		t.Fatal(err)
	}
	fill(t, e)
	for _, id := range []string{"a", "z", "z"} {
		if err := e.dispatchWarmQueue(ctx, s.Jobs[id]); err != nil {
			t.Fatal(err)
		}
	}
	next := state(t, e)
	if next.Jobs["a"].Status != "queued" || next.Jobs["z"].Status != "running" || next.Jobs["z"].ReceiptID == "" || ckptSuccessor(s, next) != nil {
		t.Fatal(next.Jobs)
	}
	if err = e.Tick(ctx, "queue"); err != nil {
		t.Fatal(err)
	}
	final := state(t, e)
	if final.Version != 5 || final.Jobs["a"].Status != "running" || final.Jobs["a"].Name == final.Jobs["z"].Name || final.Jobs["z"].ReceiptID != next.Jobs["z"].ReceiptID {
		t.Fatal(final.Jobs)
	}
	if r := enqueueTest(t, e, "z"); r.ReceiptID != next.Jobs["z"].ReceiptID || r.Status != "running" {
		t.Fatal(r)
	}
	if _, err = e.CancelWarm("z"); err != ErrConflict {
		t.Fatal(err)
	}
}

func TestWarmQueueWithdrawAndCancel(t *testing.T) {
	for _, test := range []string{"drain", "profile", "adapter", "command", "cancel", "checkpoint", "limit", "policy"} {
		t.Run(test, func(t *testing.T) {
			e := queueLab(t)
			fill(t, e)
			enqueueTest(t, e, "wait")
			s := state(t, e)
			switch test {
			case "drain":
				e.Policy.Warm.Drain = true
			case "profile":
				e.Policy.Profiles = map[string]string{"pilot": "revoked"}
			case "adapter":
				e.Policy.Workloads.Compute.SHA = hash("changed")
			case "command":
				e.Policy.CloudPool.Commands = nil
			case "limit":
				e.Policy.Warm.MaxMachines = 2
			case "policy":
				e.Policy.CloudPool = nil
			case "checkpoint":
				e.ckptSanitize(s, e.now())
				if s.Jobs["wait"].Reason != ckptReason || s.warmHead().Queue != nil || !s.validJobs() {
					t.Fatal(s.Jobs)
				}
				return
			case "cancel":
				for range 2 {
					if reply, err := e.CancelWarm("wait"); err != nil || reply.Reason != "queue_cancelled" {
						t.Fatal(reply, err)
					}
				}
			}
			if err := e.dispatchWarmQueue(ctx, s.warmHead()); err != nil {
				t.Fatal(err)
			}
			j := state(t, e).Jobs["wait"]
			if j.Status != "blocked" || j.Name != "" || j.Queue != nil || j.ReceiptID != "" || test != "cancel" && j.Reason != "dispatch_withdrawn" {
				t.Fatal(j)
			}
		})
	}
}

func TestWarmQueueRefusesAmbiguousIdentity(t *testing.T) {
	e := queueLab(t)
	enqueueTest(t, e, "reserved")
	if _, err := e.EnqueueWarm(ctx, "reserved", []string{firstTask, "extra"}, false, time.Time{}); err != ErrInput {
		t.Fatal(err)
	}
	if _, err := e.RunJob(ctx, "compute", "pilot", "", "reserved", []string{firstTask}); err != ErrConflict {
		t.Fatal(err)
	}
	if _, err := e.QueryJob(ctx, "logs", "reserved"); err != ErrInput {
		t.Fatal(err)
	}
	r := create("foreign")
	r.ID = provisionID("reserved")
	if _, err := e.Submit(ctx, r, true); err != ErrConflict {
		t.Fatal(err)
	}
	if err := e.update(func(s *State) error {
		job := s.Jobs["reserved"]
		job.Queue.Order = ^uint64(0)
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := e.EnqueueWarm(ctx, "one-too-many", []string{firstTask}, false, time.Time{}); !errors.Is(err, ErrBusy) {
		t.Fatal(err)
	}
	s := state(t, e)
	job := s.Jobs["reserved"]
	job.ReceiptID = hash("forged")
	s.Jobs[job.ID] = job
	if s.validJobs() {
		t.Fatal("unassigned request with receipt")
	}
}

func TestWarmQueueNoExpiredProofOrUnapprovedFallback(t *testing.T) {
	e, clock := warmLab(t)
	warmPool(e)
	fill(t, e)
	*clock = clock.Add(6 * time.Minute)
	e.Policy.CloudPool.Provision = "anthropic"
	enqueueTest(t, e, "waiting")
	s := state(t, e)
	if err := e.dispatchWarmQueue(ctx, s.warmHead()); err != nil {
		t.Fatal(err)
	}
	after := state(t, e)
	if len(after.Operations) != len(s.Operations) || after.Jobs["waiting"].Queue == nil {
		t.Fatal("bought a verification, or accepted expired observation")
	}
}

func TestWarmQueueManagerFenced(t *testing.T) {
	e := queueLab(t)
	fill(t, e)
	e.Policy.Manager = &Manager{ID: "arbiter", FailoverSeconds: 3}
	enqueueTest(t, e, "fence")
	g, err := e.elect("first", nil)
	if err != nil {
		t.Fatal(err)
	}
	s := state(t, e)
	if _, err = e.elect("second", s); err != nil {
		t.Fatal(err)
	}
	e.leader = &g
	if err := e.dispatchWarmQueue(ctx, s.warmHead()); err != ErrConflict || state(t, e).Jobs["fence"].Queue == nil {
		t.Fatal(err)
	}
}

func TestWarmQueueConcurrentCancel(t *testing.T) {
	e := queueLab(t)
	fill(t, e)
	enqueueTest(t, e, "race")
	head := state(t, e).warmHead()
	start := make(chan struct{})
	done := make(chan error, 1)
	go func() {
		<-start
		done <- e.dispatchWarmQueue(ctx, head)
	}()
	close(start)
	cancelled, err := e.CancelWarm("race")
	if got := <-done; got != nil {
		t.Fatal(got)
	}
	result := state(t, e).Jobs["race"]
	switch {
	case err == ErrConflict:
		if result.Status != "running" || result.ReceiptID == "" {
			t.Fatal(result)
		}
	case err == nil:
		if result.Status != "blocked" || result.Reason != "queue_cancelled" || result.Name != "" || cancelled != result.JobReply {
			t.Fatal(result)
		}
	default:
		t.Fatal(err)
	}
}

func TestWarmQueueAdmissionAfterSubmissionUncertainty(t *testing.T) {
	e := queueLab(t)
	fill(t, e)
	enqueueTest(t, e, "lost")
	old := state(t, e).warmHead()
	if err := e.dispatchWarmQueue(ctx, old); err != nil {
		t.Fatal(err)
	}
	if err := e.update(func(s *State) error {
		j := s.Jobs["lost"]
		j.Status, j.Reason = "uncertain", "submission_pending"
		s.Jobs[j.ID] = j
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	before := state(t, e).Jobs["lost"]
	if err := e.dispatchWarmQueue(ctx, old); err != nil {
		t.Fatal(err)
	}
	if got := enqueueTest(t, e, "lost"); got != before.JobReply || got.ReceiptID == "" {
		t.Fatal(got)
	}
}

func TestWarmQueueLimit(t *testing.T) {
	e := queueLab(t)
	enqueueTest(t, e, "one")
	if err := e.update(func(s *State) error {
		template := s.Jobs["one"]
		for i := 2; i <= warmQueueLimit; i++ {
			j := template
			j.ID = NewID()
			j.Queue = &WarmTicket{Order: uint64(i), Policy: template.Queue.Policy}
			s.Jobs[j.ID] = j
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := e.EnqueueWarm(ctx, "overflow", []string{firstTask}, false, time.Time{}); err != ErrBusy {
		t.Fatal(err)
	}
	if r := enqueueTest(t, e, "one"); r.Status != "queued" {
		t.Fatal(r)
	}
}

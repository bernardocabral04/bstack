package control

import (
	"context"
	"encoding/json"
	"testing"
	"time"
)

func TestExecutorUnresolvedCreationRetainsSlot(t *testing.T) {
	for _, reason := range []string{"duplicate_identity", "missing_identity"} {
		t.Run(reason, func(t *testing.T) {
			l := newAdmissionLab(t, "existing")
			active := state(t, l.Engine).Machines["existing"]
			invoke, calls := l.Invoke, 0
			l.Invoke = func(c context.Context, call Call) Reply {
				calls++
				r := invoke(c, call)
				if call.Action == "create" {
					r.ExternalID = ""
					if reason == "duplicate_identity" {
						r.ExternalID = active.ExternalID
					}
				}
				return r
			}
			req := l.reserveRequest("first", false)
			opts := submission{workload: "compute"}
			op, err := l.submitWith(ctx, req, opts)
			if err != nil || op.Status != "uncertain" || op.Reason != reason || op.Pending == nil ||
				op.Pending.Action != "create" || !op.NeedsReconciliation() || len(l.creates) != 1 {
				t.Fatal(op, err, l.creates)
			}
			// A conflict has no expiry. Neither a client retry nor the passage of
			// time supplies an external identity or authority to destroy one.
			at, before := l.now(), calls
			l.Now = func() time.Time { return at.Add(24 * time.Hour) }
			if again, err := l.submitWith(ctx, req, opts); err != nil || again.Reason != reason {
				t.Fatal("retry", again, err)
			}
			if after, err := l.Resume(ctx, op.ID); err != nil || after.Reason != reason || !after.NeedsReconciliation() {
				t.Fatal("resume", after, err)
			}
			if _, err := l.Cancel(op.ID); err != ErrBusy {
				t.Fatal("cancel", err)
			}
			stop := Request{ID: "stop", Action: "destroy", Name: req.Name, Generation: op.Generation}
			if _, err := l.Submit(ctx, stop, false); err != ErrBusy {
				t.Fatal("destroy", err)
			}
			if v, err := l.provision("second", "true"); err != ErrBusy || v != nil {
				t.Fatal("second purchase", v, err)
			}
			s := state(t, l.Engine)
			pending := s.Operations[op.ID]
			if pending == nil || pending.Pending == nil || pending.Reason != reason || pending.Workload != "compute" ||
				s.Version != 19 || l.executorUsage(s, "compute", nil) != 1 || l.executorFull(s, "thread") ||
				hash(s.Machines["existing"]) != hash(active) || calls != before || len(l.creates) != 1 || len(s.Jobs) != 0 {
				t.Fatal("changed state or repeated an effect", pending, calls, l.creates)
			}
		})
	}
}

func TestExecutorBlockedAfterCreation(t *testing.T) {
	l := newAdmissionLab(t)
	invoke := l.Invoke
	l.Invoke = func(c context.Context, call Call) Reply {
		if call.Action == "verify" {
			return problem("blocked", "missing_proof")
		}
		return invoke(c, call)
	}
	req := l.reserveRequest("first", false)
	op, err := l.submitWith(ctx, req, submission{workload: "compute"})
	if err != nil || op.Status != "blocked" || op.Pending != nil || len(l.creates) != 1 || preflightDone(op) {
		t.Fatal(op, err)
	}
	if v, err := l.provision("second", "true"); err != ErrBusy || v != nil || len(l.creates) != 1 {
		t.Fatal("bought a second machine after a blocked verification", v, err, l.creates)
	}
	l.Invoke = invoke
	if op, err = l.Resume(ctx, op.ID); err != nil || op.Status != "completed" || len(l.creates) != 1 {
		t.Fatal(op, err)
	}
	if s := state(t, l.Engine); s.Version >= 19 || l.executorFull(s, "compute") {
		t.Fatal("unapproved completed job left a reservation")
	}
}

func TestExecutorRestoredReceiptEndsReservation(t *testing.T) {
	l := newAdmissionLab(t)
	req := l.reserveRequest("first", false)
	if _, err := l.submitWith(ctx, req, submission{queue: true, workload: "compute"}); err != nil {
		t.Fatal(err)
	}
	s := state(t, l.Engine)
	o := s.Operations[req.ID]
	if !l.reserve(s, o) {
		t.Fatal(o)
	}
	o.Ticket = "leader"
	o.Until = l.now().Add(-time.Minute)
	o.set("running", "", l.now())
	o.Pending = l.next(s, o)
	if o.Pending == nil || !isPreflight(o.Pending.Action) {
		t.Fatal("bad fixture")
	}
	o.Receipt = &receipt{Action: o.Pending.Action, Result: problem("failed", "preflight_failed")}
	encode := func() error {
		raw, err := json.Marshal(s)
		if err != nil {
			t.Fatal(err)
		}
		_, err = l.decode(raw)
		return err
	}
	if err := encode(); err != nil || s.Version != 19 {
		t.Fatal("invalid source", err)
	}
	l.ckptSanitize(s, l.now())
	if err := encode(); err != nil || o.Status != "failed" || o.Workload != "" || s.Version >= 19 || len(s.Machines) > 0 {
		t.Fatal("unreadable after consuming the receipt", err, o.Status, o.Workload, s.Version)
	}
}

func TestExecutorUpgradeOfQueuedJob(t *testing.T) {
	l := newAdmissionLab(t)
	req := l.reserveRequest("old", false)
	// The old release stored no execution mode. Its fingerprint still binds the command.
	if op, err := l.Submit(ctx, req, true); err != nil || op.Workload != "" {
		t.Fatal(op, err)
	}
	if s := state(t, l.Engine); s.Version >= 19 || !l.executorFull(s, "compute") || !l.executorFull(s, "thread") {
		t.Fatal("legacy work was ignored", s.Version)
	}
	if v, err := l.provision("new", "true"); v != nil || err != ErrBusy {
		t.Fatal(v, err)
	}
	if err := l.Tick(ctx, "owner"); err != nil || len(l.creates) != 0 {
		t.Fatal("guessed a mode", l.creates, err)
	}
	if v, err := l.provision("old", "changed"); v != nil || err != ErrConflict {
		t.Fatal("changed the request", v, err)
	}
	op, err := l.submitWith(ctx, req, submission{workload: "compute"})
	if err != nil || op.Workload != "compute" || len(l.creates) != 0 {
		t.Fatal("did not recover the original mode", op, err)
	}
	if op, err = l.Resume(ctx, req.ID); err != nil || op.Status != "completed" || len(l.creates) != 1 {
		t.Fatal(op, err, l.creates)
	}
}

func TestExecutorUpgradeOfPoolJob(t *testing.T) {
	l := newAdmissionLab(t)
	l.Policy.CloudPool = &CloudPool{Profile: "pilot", File: l.file, Provision: "anthropic", Commands: [][]string{{firstTask}}}
	req := l.reserveRequest("old", true)
	if _, err := l.Submit(ctx, req, true); err != nil {
		t.Fatal(err)
	}
	if s := state(t, l.Engine); s.Version >= 19 || !l.executorFull(s, "compute") || l.executorFull(s, "thread") {
		t.Fatal("fixed pool work lost its mode", s.Version)
	}
	if op, err := l.Resume(ctx, req.ID); err != nil || op.Status != "completed" || op.Workload != "compute" || len(l.creates) != 1 {
		t.Fatal(op, err)
	}
	if v, err := l.CloudRun(ctx, "old", []string{firstTask}, false, time.Time{}); err != nil || v.(JobReply).Status != "running" {
		t.Fatal(v, err)
	}
	l.sent("submit old")
}

func TestExecutorReplicaCountsFutureJobOnce(t *testing.T) {
	l := newAdmissionLab(t)
	a, b, _ := replicated(t)
	for _, e := range []*Engine{a, b} {
		e.Policy.Profiles, e.Policy.Workloads, e.Policy.Providers = l.Policy.Profiles, l.Policy.Workloads, l.Policy.Providers
	}
	seed(t, a)
	req := l.reserveRequest("first", false)
	if op, err := a.submitWith(ctx, req, submission{workload: "compute"}); err != nil || op.Status != "queued" {
		t.Fatal(op, err)
	}
	for _, e := range []*Engine{a, b} {
		s := state(t, e)
		if s.Version != 19 || !e.executorFull(s, "compute") || e.executorFull(s, "thread") {
			t.Fatal("replica reservation", s.Version)
		}
	}
	if _, err := a.Cancel(req.ID); err != nil {
		t.Fatal(err)
	}
	for _, e := range []*Engine{a, b} {
		s := state(t, e)
		if s.Version >= 19 || e.executorFull(s, "compute") {
			t.Fatal("replica retained a cancelled reservation", s.Version)
		}
	}
}

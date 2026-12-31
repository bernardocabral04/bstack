package control

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"

	"fleet/internal/profile"
	"fleet/internal/store"
)

func promotedProjectLab(t *testing.T, mode string, names ...string) (*Engine, func(string)) {
	t.Helper()
	source, reserve, dir := replicated(t)
	seed(t, source)
	writer := elected(t, source, nil)
	path := filepath.Join(dir, "compute")
	const script = `#!/usr/bin/env python3
import json, pathlib, sys, time
q=json.load(sys.stdin)
a=q.pop("action")
i=q["requestId"]
with open("calls","a") as f: f.write(a+" "+i+"\n")
mode=pathlib.Path("mode").read_text()
r=dict(status="running",reason="running")
if a=="submit":
    assert q.pop("argv")[0]=="project-v1"
    with open(i+".once","x") as f: f.write(q["receiptId"])
    if mode=="mixed" and i=="foxtrot": pathlib.Path("offline").touch()
    if mode in ("lost","lost-wrong","lost-active") or (mode=="mixed" and i in ("bravo","golf")): sys.exit(7)
else:
    assert a=="status" and "argv" not in q and q["receiptId"]==pathlib.Path(i+".once").read_text()
    n=pathlib.Path("calls").read_text().count("status "+i+"\n")
    if mode=="starting": r["reason"]="starting"
    if mode in ("wrong","lost-wrong"): q["receiptId"]="c"*64
    if n==2 and mode=="slow" and i=="alpha": time.sleep(20)
    if n==2 and (mode in ("finish","lost","wrong-second") or (mode=="mixed" and i!="alpha")):
        r=dict(status="succeeded",exitCode=0)
        if mode=="wrong-second": q["bootId"]="other"
print(json.dumps(dict(q,**r)))
`
	if err := os.WriteFile(path, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	setProjectReply(t, dir, mode)
	digest, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	w := Workloads{Compute: Driver{Path: path, SHA: digest, Mode: "automatic", Limit: len(names), Supports: []string{projectTask, "receipt-v1"}}, Targets: map[string]WorkTarget{}}
	if err := writer.update(func(s *State) error {
		for _, name := range names {
			w.Targets[name] = WorkTarget{1, "env", "ext", "boot", []string{"compute"}}
			s.Generations[name] = 1
			s.Machines[name] = &Machine{Endpoint: Endpoint{Name: name, Generation: 1, EnvironmentID: "env", ExternalID: "ext"},
				BootID: "boot", Phase: "ready", Profile: profile.Profile{Name: "default", Digest: "digest"}, Observed: writer.now()}
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	for _, e := range []*Engine{writer, reserve} {
		e.Policy.Workloads = w
		e.Policy.Profiles = map[string]string{"default": "digest"}
	}
	for _, name := range names {
		r, err := writer.RunJob(ctx, "compute", "default", name, name, []string{projectTask, "demo", "sha256:" + hash("src"), "build"})
		if mode == "mixed" && name == "foxtrot" {
			// Replication stopped after admission. The executor accepted the
			// command but the standby never received its submit result.
			if !errors.Is(err, store.ErrUncertain) || r.Status != "running" || r.ReceiptID == "" {
				t.Fatal(r, err)
			}
			continue
		}
		lost := mode == "lost" || mode == "lost-wrong" || mode == "lost-active" ||
			mode == "mixed" && (name == "bravo" || name == "golf")
		if err != nil || r.ReceiptID == "" || !lost && r.Status != "running" ||
			lost && (r.Status != "uncertain" || r.Reason != "unconfirmed_job") {
			t.Fatal(r, err)
		}
	}
	before := state(t, reserve)
	now := before.Jobs[names[0]].Updated.Add(-time.Hour)
	reserve.Now = func() time.Time { return now }
	return elected(t, reserve, before), func(want string) {
		t.Helper()
		if got, err := os.ReadFile(filepath.Join(dir, "calls")); err != nil || string(got) != want {
			t.Fatalf("calls %q, want %q (%v)", got, want, err)
		}
	}
}

func TestPromotedProjectReceipt(t *testing.T) {
	e, calls := promotedProjectLab(t, "finish", "beta", "alpha")
	before := state(t, e).Jobs["alpha"]
	for range 2 {
		if err := e.Tick(ctx, e.leader.Writer); err != nil {
			t.Fatal(err)
		}
	}
	calls("submit beta\nsubmit alpha\nstatus alpha\nstatus beta\nstatus alpha\nstatus beta\n")
	s := state(t, e)
	j := s.Jobs["alpha"]
	if j.JobIdentity != before.JobIdentity || j.CheckedEpoch != e.leader.Epoch || j.Status != "succeeded" ||
		j.ExitCode == nil || *j.ExitCode != 0 || s.busy("alpha") || s.busy("beta") || s.Version != 12 {
		t.Fatal(s.Jobs)
	}
}

func TestPromotedProjectLostSubmitReply(t *testing.T) {
	for _, mode := range []string{"lost", "lost-wrong", "lost-active"} {
		t.Run(mode, func(t *testing.T) {
			e, calls := promotedProjectLab(t, mode, "alpha")
			before := state(t, e).Jobs["alpha"]
			if before.Status != "uncertain" || before.Reason != "unconfirmed_job" {
				t.Fatal(before)
			}
			// The first status can establish admission. A second tick of
			// the same writer must never start another fast pass.
			for range 2 {
				if err := e.Tick(ctx, e.leader.Writer); err != nil {
					t.Fatal(err)
				}
			}
			s := state(t, e)
			j := s.Jobs["alpha"]
			if j.JobIdentity != before.JobIdentity || j.Intent != before.Intent ||
				j.ProjectSource != before.ProjectSource || j.CheckedEpoch != e.leader.Epoch {
				t.Fatal(j)
			}
			want := "submit alpha\nstatus alpha\n"
			if mode != "lost-wrong" {
				want += "status alpha\n"
			}
			calls(want)
			switch mode {
			case "lost":
				if j.Status != "succeeded" || j.ExitCode == nil || *j.ExitCode != 0 || s.busy("alpha") {
					t.Fatal(j)
				}
			case "lost-wrong":
				if j.Status != "uncertain" || j.Reason != "unconfirmed_job" || !s.busy("alpha") {
					t.Fatal(j)
				}
			case "lost-active":
				if j.Status != "running" || j.ExitCode != nil || !s.busy("alpha") {
					t.Fatal(j)
				}
			}
		})
	}
}

func TestPromotedProjectAdmissionEvidence(t *testing.T) {
	e, calls := promotedProjectLab(t, "lost", "alpha")
	j := state(t, e).Jobs["alpha"]
	r := JobReply{JobIdentity: j.JobIdentity, Status: "running", Reason: "running"}
	for _, reason := range []string{"unconfirmed_job", "submission_pending"} {
		j.Reason = reason
		if !e.followProject(j, r) {
			t.Fatal("fresh proof rejected", reason)
		}
		for _, change := range []func(*JobReply){
			func(q *JobReply) { q.Status, q.Reason = "uncertain", "unconfirmed_job" },
			func(q *JobReply) { q.Reason = "starting" },
			func(q *JobReply) { q.ReceiptID = hash("another receipt") },
			func(q *JobReply) { q.Boot = "another-boot" },
			func(q *JobReply) { q.Generation++ },
			func(q *JobReply) { q.ExitCode = new(int) },
		} {
			bad := r
			change(&bad)
			if e.followProject(j, bad) {
				t.Fatal("ambiguous response", bad)
			}
		}
		// Even a caller with a prepared job cannot enter the optional
		// path with only the old reservation and no confirmed reply.
		if err := e.confirmPromotedProject(ctx, j); err != ErrPolicy {
			t.Fatal("unconfirmed reservation", err)
		}
	}
	for _, reason := range []string{"", "interrupted", "revocation_pending", "operator_resolved"} {
		j.Reason = reason
		if e.followProject(j, r) {
			t.Fatal("unsupported prior state", reason)
		}
	}
	calls("submit alpha\n")
}

func TestPromotedProjectBatch(t *testing.T) {
	// All seven initial observations are mandatory. Running, unknown and
	// pending submissions share the same six-receipt limit. Send foxtrot
	// last, since its submission breaks the replication channel.
	names := []string{"alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf"}
	order := []string{"alpha", "bravo", "charlie", "delta", "echo", "golf", "foxtrot"}
	e, calls := promotedProjectLab(t, "mixed", order...)
	before := state(t, e)
	for id, reason := range map[string]string{"bravo": "unconfirmed_job", "foxtrot": "submission_pending", "golf": "unconfirmed_job"} {
		if j := before.Jobs[id]; j.Status != "uncertain" || j.Reason != reason || j.CheckedEpoch == e.leader.Epoch {
			t.Fatal(j)
		}
	}
	for range 2 {
		if err := e.Tick(ctx, e.leader.Writer); err != nil {
			t.Fatal(err)
		}
	}
	want := ""
	for _, name := range order {
		want += "submit " + name + "\n"
	}
	for _, name := range names {
		want += "status " + name + "\n"
	}
	s := state(t, e)
	for i, name := range names {
		if i < 6 {
			want += "status " + name + "\n"
		}
		j := s.Jobs[name]
		if j.CheckedEpoch != e.leader.Epoch || j.ReceiptID == "" || j.JobIdentity != before.Jobs[name].JobIdentity {
			t.Fatal(j)
		}
		if i == 0 || i == 6 {
			if j.Status != "running" || !s.busy(name) {
				t.Fatal(j)
			}
		} else if j.Status != "succeeded" || j.ExitCode == nil || *j.ExitCode != 0 || s.busy(name) {
			t.Fatal(j)
		}
	}
	calls(want)
}

func TestPromotedProjectSharedDeadline(t *testing.T) {
	e, calls := promotedProjectLab(t, "slow", "alpha", "bravo")
	// A stalled optional read must not stop the manager or start another
	// adapter with a fresh timeout. The normal minute still applies to both.
	start := time.Now()
	if err := e.Tick(ctx, e.leader.Writer); err != nil {
		t.Fatal(err)
	}
	if elapsed := time.Since(start); elapsed < 2900*time.Millisecond || elapsed > 7*time.Second {
		t.Fatalf("tick with stalled adapter took %s", elapsed)
	}
	if err := e.Tick(ctx, e.leader.Writer); err != nil {
		t.Fatal(err)
	}
	want := "submit alpha\nsubmit bravo\nstatus alpha\nstatus bravo\nstatus alpha\n"
	calls(want)
	for _, j := range state(t, e).Jobs {
		if j.Status != "running" || j.CheckedEpoch != e.leader.Epoch {
			t.Fatal(j)
		}
	}
	now := e.now().Add(time.Minute)
	e.Now = func() time.Time { return now }
	if err := e.Tick(ctx, e.leader.Writer); err != nil {
		t.Fatal(err)
	}
	calls(want + "status alpha\nstatus bravo\n")
}

func TestPromotedProjectApprovalWhileReading(t *testing.T) {
	e, calls := promotedProjectLab(t, "finish", "alpha")
	if _, err := e.QueryJob(ctx, "status", "alpha"); err != nil {
		t.Fatal(err)
	}
	job := state(t, e).Jobs["alpha"]
	// A writer has the database when the manager reads its policy. The
	// writer withdraws permission before allowing that SQLite read.
	locked, approved := make(chan struct{}), make(chan struct{})
	done := make(chan error, 1)
	var revoked atomic.Bool
	run, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	go func() {
		done <- store.UpdateExclusiveContext(run, e.Path, func(raw []byte) ([]byte, error) {
			close(locked)
			select {
			case <-approved:
				revoked.Store(true)
			case <-run.Done():
				return nil, run.Err()
			}
			return raw, nil
		})
	}()
	select {
	case <-locked:
	case err := <-done:
		t.Fatalf("could not hold writer: %v", err)
	}
	e.livePolicy = true
	e.reload = func() (*Engine, error) {
		if !revoked.Load() {
			close(approved)
			return e, nil
		}
		return nil, ErrPolicy
	}
	err := e.confirmPromotedProject(run, job)
	if terr := <-done; terr != nil || err != ErrPolicy || !revoked.Load() {
		t.Fatalf("writer: %v, check: %v, revoked: %v", terr, err, revoked.Load())
	}
	if state(t, e).Jobs["alpha"] != job {
		t.Fatal("job changed after withdrawal")
	}
	calls("submit alpha\nstatus alpha\n")
}

func TestPromotedProjectWaitingForWriter(t *testing.T) {
	for _, mode := range []string{"revoked", "timeout"} {
		t.Run(mode, func(t *testing.T) {
			e, calls := promotedProjectLab(t, "finish", "alpha")
			if _, err := e.QueryJob(ctx, "status", "alpha"); err != nil {
				t.Fatal(err)
			}
			job := state(t, e).Jobs["alpha"]
			locked, approved, release := make(chan struct{}), make(chan struct{}), make(chan struct{})
			done := make(chan error, 1)
			var revoked atomic.Bool
			go func() {
				done <- store.Update(e.Path, func(raw []byte) ([]byte, error) {
					close(locked)
					select {
					case <-approved:
						// The driver replied and the outer policy check passed.
						// Withdraw permission before the manager gets the lock.
						revoked.Store(true)
					case <-release:
					}
					return raw, nil
				})
			}()
			select {
			case <-locked:
			case err := <-done:
				t.Fatalf("could not hold writer: %v", err)
			}
			checks := 0
			e.livePolicy = true
			e.reload = func() (*Engine, error) {
				checks++
				if revoked.Load() {
					current := *e
					current.Policy.Workloads.Targets = nil
					return &current, nil
				}
				if mode == "revoked" && checks == 3 {
					close(approved)
				}
				return e, nil
			}
			start := time.Now()
			err := e.confirmPromotedProjects(ctx, []Job{job}, time.Time{})
			elapsed := time.Since(start)
			close(release)
			if terr := <-done; terr != nil {
				t.Fatal(terr)
			}
			if mode == "revoked" && (err != ErrPolicy || !revoked.Load() || checks < 4) {
				t.Fatalf("approval before write: %v, checks %d", err, checks)
			}
			if mode == "timeout" && (err != nil || elapsed < 1900*time.Millisecond || elapsed > 5*time.Second) {
				t.Fatalf("shared deadline while waiting for SQLite: %s, %v", elapsed, err)
			}
			if after := state(t, e).Jobs["alpha"]; after != job {
				t.Fatal("optional check changed receipt", after)
			}
			calls("submit alpha\nstatus alpha\nstatus alpha\n")
		})
	}
}

func TestPromotedProjectBatchRechecksEachApproval(t *testing.T) {
	for _, mode := range []string{"policy", "cancel", "reconciled"} {
		t.Run(mode, func(t *testing.T) {
			e, calls := promotedProjectLab(t, "finish", "alpha", "bravo")
			for _, name := range []string{"alpha", "bravo"} {
				if _, err := e.QueryJob(ctx, "status", name); err != nil {
					t.Fatal(err)
				}
			}
			jobs := state(t, e).Jobs
			run, cancel := context.WithCancel(ctx)
			defer cancel()
			e.livePolicy = true
			checks := 0
			e.reload = func() (*Engine, error) {
				// Alpha has four checks, including one under the exclusive
				// lock. Change the next job only after that transaction.
				checks++
				if checks == 5 {
					switch mode {
					case "policy":
						current := *e
						current.Policy.Workloads.Targets = nil
						return &current, nil
					case "cancel":
						cancel()
					case "reconciled":
						if err := e.update(func(s *State) error {
							j := s.Jobs["bravo"]
							j.Status, j.Reason = "failed", "operator_resolved"
							s.Jobs[j.ID] = j
							return nil
						}); err != nil {
							t.Fatal(err)
						}
					}
				}
				return e, nil
			}
			err := e.confirmPromotedProjects(run, []Job{jobs["alpha"], jobs["bravo"]}, time.Time{})
			if want := map[string]error{"policy": ErrPolicy, "cancel": context.Canceled}[mode]; err != want {
				t.Fatalf("got %v, want %v", err, want)
			}
			after := state(t, e).Jobs
			if after["alpha"].Status != "succeeded" {
				t.Fatal(after["alpha"])
			}
			if mode == "reconciled" {
				if j := after["bravo"]; j.Status != "failed" || j.Reason != "operator_resolved" {
					t.Fatal(j)
				}
			} else if jobs["bravo"] != after["bravo"] {
				t.Fatal(after["bravo"])
			}
			calls("submit alpha\nsubmit bravo\nstatus alpha\nstatus bravo\nstatus alpha\n")
		})
	}
}

func TestPromotedProjectCadence(t *testing.T) {
	for _, mode := range []string{"long", "wrong-second", "wrong", "starting"} {
		t.Run(mode, func(t *testing.T) {
			e, calls := promotedProjectLab(t, mode, "alpha")
			first := e.now()
			now := first
			e.Now = func() time.Time { return now }
			e.livePolicy = true
			e.reload = func() (*Engine, error) {
				now = first.Add(10 * time.Second)
				return e, nil
			}
			tick := func() {
				t.Helper()
				if err := e.Tick(ctx, e.leader.Writer); err != nil {
					t.Fatal(err)
				}
			}
			tick()
			want := "submit alpha\nstatus alpha\n"
			if mode == "long" || mode == "wrong-second" {
				want += "status alpha\n"
			}
			j := state(t, e).Jobs["alpha"]
			if !j.Updated.Equal(first) || !j.active() || (j.Status == "uncertain") != (mode == "wrong") || j.CheckedEpoch != e.leader.Epoch {
				t.Fatal(j)
			}
			now = first.Add(59 * time.Second)
			tick()
			calls(want)
			now = now.Add(time.Second)
			tick()
			calls(want + "status alpha\n")
		})
	}
}

func TestPromotedProjectGuards(t *testing.T) {
	e, calls := promotedProjectLab(t, "finish", "alpha")
	if _, err := e.QueryJob(ctx, "status", "alpha"); err != nil {
		t.Fatal(err)
	}
	j := state(t, e).Jobs["alpha"]
	for _, change := range []func(*Job){
		func(j *Job) { j.ReceiptID = "" },
		func(j *Job) { j.ProjectSource = "" },
		func(j *Job) { j.ProjectRevocation = j.revocationDigest() },
		func(j *Job) { j.Authority = hash("gate") },
		func(j *Job) { j.Status = "uncertain" },
	} {
		bad := j
		change(&bad)
		if e.followProject(bad, bad.JobReply) {
			t.Fatal("ineligible project", bad)
		}
	}
	for _, change := range []func(*Engine){
		func(c *Engine) { c.Policy.Replica = &Replica{Site: "source"} },
		func(c *Engine) { c.Policy.Protection = &Protection{} },
		func(c *Engine) { c.Simulated = true },
	} {
		other := *e
		change(&other)
		if other.followProject(j, j.JobReply) {
			t.Fatal("optional read outside a local promotion")
		}
	}
	// The requested wait is cancellable even when the work is still active.
	cancelled, cancel := context.WithCancel(ctx)
	cancel()
	if err := e.confirmPromotedProjects(cancelled, []Job{j}, time.Now().Add(time.Hour)); err != context.Canceled {
		t.Fatal(err)
	}
	e.livePolicy = true
	e.reload = func() (*Engine, error) {
		current := *e
		current.Policy.Workloads.Targets = nil
		return &current, nil
	}
	if err := e.confirmPromotedProject(ctx, j); err != ErrPolicy {
		t.Fatal(err)
	}
	e.livePolicy = false
	changed := j
	changed.Status, changed.Reason = "uncertain", "interrupted"
	if err := e.update(func(s *State) error { s.Jobs[j.ID] = changed; return nil }); err != nil {
		t.Fatal(err)
	}
	if err := e.confirmPromotedProject(ctx, j); err != nil || state(t, e).Jobs[j.ID] != changed {
		t.Fatal(err)
	}
	observer := *e
	observer.leader = nil
	elected(t, &observer, state(t, e))
	if err := e.confirmPromotedProject(ctx, j); err != ErrConflict {
		t.Fatal(err)
	}
	calls("submit alpha\nstatus alpha\n")
}

func TestPromotedProjectConcurrentResult(t *testing.T) {
	e, calls := promotedProjectLab(t, "finish", "alpha")
	if _, err := e.QueryJob(ctx, "status", "alpha"); err != nil {
		t.Fatal(err)
	}
	j := state(t, e).Jobs["alpha"]
	other := j
	other.Status, other.Reason = "failed", "operator_resolved"
	e.livePolicy = true
	checks := 0
	e.reload = func() (*Engine, error) {
		checks++
		if checks == 3 {
			// A client recorded a terminal outcome between the executor's
			// reply and the manager's fenced write.
			if err := e.update(func(s *State) error { s.Jobs[j.ID] = other; return nil }); err != nil {
				t.Fatal(err)
			}
		}
		return e, nil
	}
	if err := e.confirmPromotedProject(ctx, j); err != nil || state(t, e).Jobs[j.ID] != other {
		t.Fatal("overwrote a concurrent result", err)
	}
	calls("submit alpha\nstatus alpha\nstatus alpha\n")
}

func TestManagerCancelledDuringUncertainCommit(t *testing.T) {
	for _, tc := range []struct {
		tick, pulse error
		stopped     bool
	}{
		{store.ErrUncertain, nil, false},
		{store.ErrUncertain, ErrConflict, false},
		{context.Canceled, store.ErrUncertain, false},
		{errors.Join(ErrPolicy, store.ErrUncertain), context.Canceled, true},
	} {
		e := elected(t, managedLab(t), nil)
		run, cancel := context.WithCancel(ctx)
		cancel()
		if err := e.finishManager(run, *e.leader, tc.tick, tc.pulse, tc.stopped); err != store.ErrUncertain {
			t.Fatalf("lost unconfirmed commit: %v", err)
		}
		if !e.leader.matches(state(t, e)) {
			t.Fatal("released an unconfirmed grant")
		}
	}
}

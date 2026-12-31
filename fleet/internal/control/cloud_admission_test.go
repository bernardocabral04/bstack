package control

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"fleet/internal/profile"
)

// admissionLab is a live policy with one executor slot and room for several
// machines at the provider. "elsewhere" is a granted machine outside the pool:
// a job on it takes the slot without touching what the pool names.
type admissionLab struct {
	*Engine
	t       *testing.T
	file    string
	log     string
	creates []string // machine names sent to the provider
}

func newAdmissionLab(t *testing.T, machines ...string) *admissionLab {
	t.Helper()
	e := lab(t)
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	l := &admissionLab{Engine: e, t: t, log: filepath.Join(dir, "calls")}
	path := filepath.Join(dir, "adapter")
	if err := os.WriteFile(path, []byte(`#!/usr/bin/env python3
import json,sys
q=json.load(sys.stdin)
a=q.pop("action")
args=q.pop("argv",None)
q.pop("projectSource",None)
with open("calls","a") as f: print(a,q["requestId"],file=f)
r=dict(q,status="running") if a=="submit" else dict(q,status="succeeded",exitCode=0)
if args==["thread"]: r["threadId"]="thread-1"
print(json.dumps(r))
`), 0700); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	if l.file, err = filepath.Abs("../../examples/pilot.yaml"); err != nil {
		t.Fatal(err)
	}
	p, err := profile.Load(l.file, "pilot")
	if err != nil {
		t.Fatal(err)
	}
	zero := 0
	d := Driver{Mode: "automatic", Limit: 5, Path: path, SHA: sha, Supports: []string{"tool:git", "t3", "receipt-v1", projectTask}, Cost: &zero}
	compute, thread := d, d
	compute.Limit, thread.Limit = 1, 1
	e.Simulated = false
	e.Policy = Policy{Version: 1, Profiles: map[string]string{p.Name: p.Digest}, Providers: map[string]Driver{"anthropic": d},
		Workloads: Workloads{Compute: compute, Thread: thread, Targets: map[string]WorkTarget{}}}
	e.Invoke = func(_ context.Context, c Call) Reply {
		switch c.Action {
		case stagePreflight:
			return Reply{Version: 1, Status: "ok"}
		case "create":
			l.creates = append(l.creates, c.Name)
		}
		return e.simulate(c)
	}
	for _, name := range machines {
		r := create(name)
		r.Profile, r.File = "pilot", l.file
		submit(t, e, r, "completed")
		l.grant(name)
	}
	l.creates = nil
	return l
}

func (l *admissionLab) grant(name string) {
	l.t.Helper()
	g := projectQueueGrant(state(l.t, l.Engine).Machines[name])
	g.Modes = []string{"compute", "thread"}
	l.Policy.Workloads.Targets[name] = g
}

func (l *admissionLab) occupy(name string) {
	l.t.Helper()
	if j, err := l.RunJob(ctx, "compute", "pilot", name, "winner", []string{"true"}); err != nil || j.Status != "running" {
		l.t.Fatal(j, err)
	}
}

func (l *admissionLab) release() {
	l.t.Helper()
	if j, err := l.QueryJob(ctx, "status", "winner"); err != nil || j.Status != "succeeded" {
		l.t.Fatal(j, err)
	}
}

// sent returns the exact exchange with the executor since the last call.
func (l *admissionLab) sent(want ...string) {
	l.t.Helper()
	raw, err := os.ReadFile(l.log)
	if err != nil && !os.IsNotExist(err) {
		l.t.Fatal(err)
	}
	if got := strings.FieldsFunc(string(raw), func(r rune) bool { return r == '\n' }); !slices.Equal(got, want) {
		l.t.Fatalf("executor calls %q, want %q", got, want)
	}
	if err := os.WriteFile(l.log, nil, 0600); err != nil {
		l.t.Fatal(err)
	}
}

func (l *admissionLab) provision(id string, args ...string) (any, error) {
	return l.ProvisionJobUntil(ctx, "compute", "pilot", "", id, "anthropic", l.file, args, time.Time{})
}

// A free plan is not a reservation. Another request takes the slot after it,
// and the refusal must neither reach the provider nor spend the request ID.
func TestAdmissionSlotTakenAfterPlan(t *testing.T) {
	l := newAdmissionLab(t, "elsewhere")
	l.Policy.CloudPool = &CloudPool{Profile: "pilot", File: l.file, Provision: "anthropic", Commands: [][]string{{firstTask}}}
	run := func(dry bool) (any, error) {
		return l.CloudRun(ctx, "later", []string{firstTask}, dry, time.Time{})
	}
	v, err := run(true)
	if err != nil {
		t.Fatal(err)
	}
	if p := v.(Plan); p.path(l.Policy.CloudPool) != pathDedicated || len(p.Obstacles) != 0 {
		t.Fatal(p)
	}
	l.occupy("elsewhere")
	before := hash(state(t, l.Engine))
	if v, err := run(false); !errors.Is(err, ErrBusy) || v != nil {
		t.Fatal(v, err)
	}
	if v, err := l.provision("other", "true"); !errors.Is(err, ErrBusy) || v != nil {
		t.Fatal(v, err)
	}
	if hash(state(t, l.Engine)) != before || len(l.creates) != 0 {
		t.Fatal("the refusal left a reservation", l.creates)
	}
	l.release()
	l.sent("submit winner", "status winner")
	if v, err := run(false); err != nil || v.(JobReply).Status != "running" {
		t.Fatal(v, err)
	}
	l.sent("submit later")
	if len(l.creates) != 1 {
		t.Fatal(l.creates)
	}
}

// The slot goes while the same call is between its own reading and the writer
// lock. The first clock reading happens after the snapshot, so it marks that
// moment. The pool must not fall back from a lost target to a new machine.
func TestAdmissionSlotTakenDuringRequest(t *testing.T) {
	for _, path := range []string{pathReuse, pathDedicated} {
		t.Run(path, func(t *testing.T) {
			l := newAdmissionLab(t, "elsewhere", "own")
			l.Policy.CloudPool = &CloudPool{Profile: "pilot", File: l.file, Provision: "anthropic", Targets: []string{"own"}, Commands: [][]string{{firstTask}}}
			if path == pathDedicated {
				delete(l.Policy.Workloads.Targets, "own")
			}
			v, err := l.CloudRun(ctx, "later", []string{firstTask}, true, time.Time{})
			if err != nil || v.(Plan).path(l.Policy.CloudPool) != path || len(v.(Plan).Obstacles) != 0 {
				t.Fatal(v, err)
			}
			client, taken := *l.Engine, false
			client.Now = func() time.Time {
				if !taken {
					taken = true
					l.occupy("elsewhere")
				}
				return l.now()
			}
			if v, err := client.CloudRun(ctx, "later", []string{firstTask}, false, time.Time{}); !taken || !errors.Is(err, ErrBusy) || v != nil {
				t.Fatal(taken, v, err)
			}
			s := state(t, l.Engine)
			if len(s.Jobs) != 1 || len(s.Machines) != 2 || s.Operations[provisionID("later")] != nil || len(l.creates) != 0 {
				t.Fatal("the lost slot left a reservation", l.creates)
			}
			l.sent("submit winner")
		})
	}
}

// A request accepted before the executor filled up is still the caller's.
// Asking again reports it and sends nothing. Only new requests are refused.
func TestAdmissionKnownRequestSurvivesFullExecutor(t *testing.T) {
	l := newAdmissionLab(t, "elsewhere")
	l.Policy.Manager = &Manager{ID: "lab", FailoverSeconds: 30} // It creates later. The client only enqueues.
	queued := func() *Operation {
		t.Helper()
		v, err := l.provision("ask", "true")
		op, ok := v.(*Operation)
		if err != nil || !ok || op.Status != "queued" || op.ID != provisionID("ask") || op.JobID != "ask" {
			t.Fatal(v, err)
		}
		return op
	}
	first := queued()
	if _, err := l.RunJob(ctx, "compute", "pilot", "elsewhere", "winner", []string{"true"}); err != ErrBusy {
		t.Fatal("the queued request already owns the slot", err)
	}
	before := hash(state(t, l.Engine))
	for range 2 {
		if again := queued(); hash(again) != hash(first) {
			t.Fatal("the request changed", first, again)
		}
	}
	if op, err := l.Get(provisionID("ask")); err != nil || hash(op) != hash(first) {
		t.Fatal(op, err)
	}
	if v, err := l.provision("ask", "false"); err != ErrConflict || v != nil {
		t.Fatal(v, err)
	}
	if v, err := l.provision("new", "true"); err != ErrBusy || v != nil {
		t.Fatal(v, err)
	}
	if hash(state(t, l.Engine)) != before || len(l.creates) != 0 {
		t.Fatal("a repeated or refused request wrote state")
	}
	// Each mode has its own limit.
	v, err := l.ProvisionJobUntil(ctx, "thread", "pilot", "", "talk", "anthropic", l.file, []string{"thread"}, time.Time{})
	if op, ok := v.(*Operation); err != nil || !ok || op.Status != "queued" {
		t.Fatal(v, err)
	}
	l.sent()
}

// One request is one machine and one submission, across the approval of the
// new identity, a full executor and repeated calls.
func TestAdmissionProvisionReservesOnce(t *testing.T) {
	l := newAdmissionLab(t, "elsewhere")
	name := DefaultName("job", "ask")
	invoke, nested := l.Invoke, 0
	l.Invoke = func(c context.Context, call Call) Reply {
		if call.Action == "create" {
			nested++
			// The same request arrives while the provider is still answering.
			v, err := l.provision("ask", "true")
			if op, ok := v.(*Operation); err != nil || !ok || op.Status != "running" || op.Name != name {
				t.Error("concurrent request", v, err)
			}
		}
		return invoke(c, call)
	}
	v, err := l.provision("ask", "true")
	if j, ok := v.(JobReply); err != nil || !ok || j.Status != "blocked" || j.Reason != "workload_approval_required" || j.Name != name {
		t.Fatal(v, err)
	}
	if nested != 1 || !slices.Equal(l.creates, []string{name}) || len(state(t, l.Engine).Jobs) != 0 {
		t.Fatal(nested, l.creates)
	}
	l.grant(name)
	l.occupy("elsewhere")
	operations := len(state(t, l.Engine).Operations)
	if _, err := l.provision("ask", "true"); err != ErrBusy {
		t.Fatal(err)
	}
	l.release()
	for _, want := range []string{"running", "succeeded", "succeeded"} {
		if v, err := l.provision("ask", "true"); err != nil || v.(JobReply).Status != want || v.(JobReply).Name != name {
			t.Fatal(want, v, err)
		}
	}
	l.sent("submit winner", "status winner", "submit ask", "status ask")
	if s := state(t, l.Engine); len(l.creates) != 1 || len(s.Operations) != operations || len(s.Jobs) != 2 {
		t.Fatal("reserved twice", l.creates)
	}
}

// An explicit job ID that already has a job cannot buy a machine, whether the
// job is running or finished and whatever the operation is called.
func TestAdmissionExplicitJobAlreadyRecorded(t *testing.T) {
	l := newAdmissionLab(t, "elsewhere")
	l.Policy.Workloads.Compute.Limit = 2 // The refusal is about the job, not about the limit.
	l.occupy("elsewhere")
	check := func() {
		t.Helper()
		before := hash(state(t, l.Engine))
		for _, id := range []string{"another", provisionID("winner")} {
			r := Request{ID: id, Action: "create", Provider: "anthropic", Name: "second", Profile: "pilot", File: l.file, JobID: "winner", JobIntent: hash("intent")}
			if op, err := l.Submit(ctx, r, false); err != ErrConflict || op != nil {
				t.Fatal(id, op, err)
			}
		}
		if v, err := l.provision("winner", "true"); err != ErrConflict || v != nil {
			t.Fatal(v, err)
		}
		if hash(state(t, l.Engine)) != before || len(l.creates) != 0 {
			t.Fatal("reserved a second machine", l.creates)
		}
	}
	check()
	l.release()
	check()
	l.sent("submit winner", "status winner")
}

// Provisioning is approved for the pool, but not for this project. An occupied
// target is worth waiting for. A missing grant or an old proof is not.
func TestAdmissionProjectWaitsForOccupiedTarget(t *testing.T) {
	l := newAdmissionLab(t, "own", "spare")
	project := []string{projectTask, "private-project", "sha256:" + hash("source"), "go", "test", "./private-package"}
	pool := &CloudPool{Profile: "pilot", File: l.file, Provision: "anthropic", Targets: []string{"own"}, Commands: [][]string{project}}
	l.Policy.CloudPool = pool
	preview := func() (Plan, error) {
		t.Helper()
		v, err := l.CloudRun(ctx, "ask", project, true, time.Time{})
		if err != nil {
			if v != nil {
				t.Fatal(v, err)
			}
			return Plan{}, err
		}
		return v.(Plan), nil
	}
	reuse := func() {
		t.Helper()
		if p, err := preview(); err != nil || p.path(pool) != pathReuse || p.Name != "own" || len(p.Obstacles) != 0 || p.Reuse != nil {
			t.Fatal(p, err)
		}
	}
	waits := func(want ReuseExclusions) {
		t.Helper()
		before := hash(state(t, l.Engine))
		p, err := preview()
		if err != nil || p.path(pool) != pathNone || p.Name != "" || p.CostKnown || len(p.Steps) != 0 || p.Reuse == nil || *p.Reuse != want ||
			!slices.Equal(p.Obstacles, []string{"ready_capacity_required", "dedicated_not_approved"}) {
			t.Fatalf("%+v %+v %v", p, p.Reuse, err)
		}
		r := l.poolReport(state(t, l.Engine), state(t, l.Engine).Machines["own"].Profile)
		r.route(t, projectTask).expect(t, pathNone, "dedicated_not_approved", "ready_capacity_required")
		m := state(t, l.Engine).Machines["own"]
		private := []string{"own", "spare", "winner", m.ExternalID, m.EnvironmentID, m.BootID, l.file, l.Policy.Workloads.Compute.Path, l.Policy.Workloads.Compute.SHA}
		for _, v := range []any{p, r} {
			raw, err := json.Marshal(v)
			if err != nil {
				t.Fatal(err)
			}
			for _, v := range append(private, project[1:3]...) {
				if strings.Contains(string(raw), `"`+v) {
					t.Fatal("private value", v, string(raw))
				}
			}
			if strings.Contains(string(raw), "private-") {
				t.Fatal("private argument", string(raw))
			}
		}
		// The advice is not a queue and never turns into a creation.
		if v, err := l.CloudRun(ctx, "ask", project, false, time.Time{}); err != ErrBusy || v != nil {
			t.Fatal(v, err)
		}
		if hash(state(t, l.Engine)) != before || len(l.creates) != 0 {
			t.Fatal("waiting wrote state", l.creates)
		}
	}
	reuse()
	l.occupy("own")
	occupied := ReuseExclusions{Candidates: 1, Occupied: 1, Recommendation: "wait"}
	waits(occupied)
	l.Policy.Workloads.Compute.Limit = 2 // Occupied on its own, not because the executor is full.
	waits(occupied)

	// An unusable second target does not hide the one worth waiting for.
	pool.Targets = []string{"own", "spare"}
	saved := l.Policy.Workloads.Targets["spare"]
	delete(l.Policy.Workloads.Targets, "spare")
	waits(ReuseExclusions{Candidates: 2, Occupied: 1, Unauthorized: 1, Recommendation: "wait"})
	l.Policy.Workloads.Targets["spare"] = saved
	pool.Targets = []string{"own"}

	// Without its grant, the end of the job would not free this target.
	saved = l.Policy.Workloads.Targets["own"]
	delete(l.Policy.Workloads.Targets, "own")
	if p, err := preview(); err != ErrPolicy {
		t.Fatal(p, err)
	}
	l.Policy.Workloads.Targets["own"] = saved
	l.release()
	reuse()
	delete(l.Policy.Workloads.Targets, "own")
	if p, err := preview(); err != ErrPolicy {
		t.Fatal(p, err)
	}
	l.sent("submit winner", "status winner")
}

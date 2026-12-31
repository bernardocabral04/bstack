package control

import (
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"fleet/internal/fleet"
)

// Give a member an explicit project grant and migration destination. Refresh
// presence just before closing so that a stale probe cannot mask the boundary.
func explicitWarmLab(t *testing.T) (*Engine, *time.Time, *Machine, []string, migrationRequest) {
	t.Helper()
	e, now := presenceLab(t)
	s := state(t, e)
	m := s.Machines[e.WarmCandidates(s)[0]]
	w := e.Policy.Warm
	*now = warmBorn(warmMember(s, m)).Add(time.Duration(w.MaxAgeSeconds-w.RetireBeforeSeconds)*time.Second - time.Nanosecond)
	probe := Request{ID: "fresh", Action: "health", Name: m.Name, Generation: m.Generation}
	if o, err := e.submit(ctx, probe, false, true); err != nil || o.Status != "completed" {
		t.Fatal(o, err)
	}
	args := []string{projectTask, "fleet", "sha256:" + hash("revision"), "go", "test"}
	e.Policy.CloudPool = &CloudPool{Profile: w.Profile, Targets: []string{m.Name}, Commands: [][]string{args}}
	grant := projectQueueGrant(m)
	grant.Modes = append(grant.Modes, "thread")
	e.Policy.Workloads.Compute.Supports = []string{projectTask, "receipt-v1"}
	e.Policy.Workloads.Targets = map[string]WorkTarget{m.Name: grant}
	e.Policy.Workloads.MigrationTargets = map[string]string{m.Name: hash("machine-key")}
	q := migrationRequest{Version: 1, ID: hash("request"), Job: "project:1", Generation: 2, Op: "acquire", Profile: w.Profile,
		Attempt: 1, Limits: &migrationLimits{Machines: 1, Seconds: 600}}
	if r, err := e.ReuseCloud(ctx, "build", args, true, time.Time{}); err != nil || r.(Plan).Name != m.Name {
		t.Fatal("explicit target unavailable before closing", r, err)
	}
	return e, now, m, args, q
}

func TestWarmExplicitAdmission(t *testing.T) {
	for _, reason := range []string{"drain", "closing", "withdrawn", "invalid", "missing-profile"} {
		t.Run(reason, func(t *testing.T) {
			e, now, m, args, q := explicitWarmLab(t)
			switch reason {
			case "drain":
				e.Policy.Warm.Drain = true
			case "closing":
				*now = now.Add(time.Nanosecond)
			case "withdrawn":
				e.Policy.Warm = nil
			case "invalid":
				e.Policy.Warm.MinReady = 0
			case "missing-profile":
				e.Policy.Warm.File = e.Path + ".missing"
			}
			s := state(t, e)
			if !s.jobEligible(s.Machines[m.Name], q.Profile, *now) || slices.Contains(e.WarmCandidates(s), m.Name) {
				t.Fatal("expected a fresh machine outside reserve admission")
			}
			if r := e.reuseReport(s, m.Profile); r.Ready != 0 || r.Slots != 0 {
				t.Error("doctor offered closed capacity", r)
			}
			if r, err := e.ReuseCloud(ctx, "build", args, true, time.Time{}); err != nil || !slices.Equal(r.(Plan).Obstacles, []string{"ready_capacity_required"}) {
				t.Error("reuse preview", r, err)
			}
			if _, err := e.ReuseCloud(ctx, "build", args, false, time.Time{}); err != ErrBusy {
				t.Fatal("reuse", err)
			}
			// A positive preview obtained before closing must not authorize dispatch.
			if _, err := e.runJob(ctx, "compute", q.Profile, "", "build", args, true); err != ErrBusy {
				t.Fatal("stale preview", err)
			}
			if _, err := e.RunJob(ctx, "compute", q.Profile, m.Name, "direct", args); err != ErrBusy {
				t.Fatal("direct", err)
			}
			if r, err := e.reserveMigration(q); err != nil || r.State != "refused" || r.Reason != "no_eligible_destination" {
				t.Fatal("migration", r, err)
			}
			if after := state(t, e); len(after.Jobs) != 0 || len(after.Operations) != len(s.Operations) {
				t.Fatal("new work admitted")
			}
		})
	}
}

func TestWarmExplicitHeldMigration(t *testing.T) {
	e, now, _, _, q := explicitWarmLab(t)
	held, err := e.reserveMigration(q)
	if err != nil || held.State != "held" {
		t.Fatal(held, err)
	}
	e.Policy.Warm = nil
	*now = now.Add(time.Minute)
	if r, err := e.reserveMigration(q); err != nil || r != held {
		t.Fatal(r, err)
	}
	commit := migrationRequest{Version: 1, ID: q.ID, Job: q.Job, Generation: q.Generation, Op: "commit"}
	if r, err := e.reserveMigration(commit); err != nil || r.State != "committed" || r.Target != held.Target {
		t.Fatal(r, err)
	}
}

func projectAdmissionLab(t *testing.T) (*Engine, *time.Time, *Machine, []string, string) {
	t.Helper()
	e, now := warmLab(t)
	w := e.Policy.Warm
	w.MinReady = 1
	p, _, err := e.warmProfile(w)
	if err != nil {
		t.Fatal(err)
	}
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", dir)
	home, err := homePolicy(false)
	if err != nil {
		t.Fatal(err)
	}
	e.Path = home.Path
	path := filepath.Join(dir, "compute")
	const script = `#!/usr/bin/env python3
import json, pathlib, sys
q=json.load(sys.stdin)
a=q.pop("action")
with open("calls","a") as out: print(a,file=out)
if a=="submit":
    args=q.pop("argv")
    assert args[0]=="project-v1"
    with open("receipt","x") as f: json.dump([q,args[2][7:]],f)
    sys.exit(5)
receipt,source=json.loads(pathlib.Path("receipt").read_text())
assert q==receipt and q["receiptId"]
r=dict(q,status="succeeded",exitCode=0)
if a=="collect":
    r["result"]=dict(status="collected",sha256="a"*64,path="/lab/result",sourceSha256=source,
        patchSha256="b"*64,revision="c"*40,baseTree="d"*40,tree="e"*40,changes=0,artifacts=0,missing=0,omitted=0)
elif a=="discard": r["result"]=dict(status="discarded",sha256="a"*64)
else: assert a=="status"
print(json.dumps(r))
`
	if err := os.WriteFile(path, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	digest, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	e.Simulated = false
	e.Policy.Profiles = map[string]string{p.Name: p.Digest}
	d := Driver{Mode: "automatic", Limit: 1, Path: path, SHA: digest, Cost: new(int), Supports: []string{"tool:git", "t3", projectTask, "receipt-v1"}}
	e.Policy.Providers["anthropic"] = d
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == stagePreflight {
			return Reply{Version: 1, Status: "ok"}
		}
		return e.simulate(c)
	}
	fill(t, e)
	s := state(t, e)
	m := s.Machines[e.WarmCandidates(s)[0]]
	args := []string{projectTask, "fleet", "sha256:" + hash("revision"), "go", "test"}
	e.Policy.CloudPool = &CloudPool{Profile: p.Name, Targets: []string{m.Name}, Commands: [][]string{args}}
	e.Policy.Workloads = Workloads{Compute: d, Targets: map[string]WorkTarget{m.Name: projectQueueGrant(m)}}
	return e, now, m, args, dir
}

// Exercise the real adapter boundary with a private fixture. The first reply
// is lost. After closing, only the original receipt can finish this project.
func TestWarmExplicitProjectReceipt(t *testing.T) {
	e, now, m, args, dir := projectAdmissionLab(t)
	w := e.Policy.Warm
	w.Drain = true
	if _, err := e.ReuseCloud(ctx, "closed", args, false, time.Time{}); err != ErrBusy {
		t.Fatal("new work admitted while draining", err)
	}
	w.Drain = false
	run := func() JobReply {
		t.Helper()
		r, err := e.ReuseCloud(ctx, "build", args, false, time.Time{})
		if err != nil {
			t.Fatal(err)
		}
		return r.(JobReply)
	}
	j := run()
	if j.Name != m.Name || j.Status != "uncertain" || j.ReceiptID == "" {
		t.Fatal(j)
	}
	w.Drain = true
	*now = now.Add(3 * time.Hour)
	if r := run(); r.Status != "succeeded" || r.JobIdentity != j.JobIdentity {
		t.Fatal(r)
	}
	for _, step := range []struct{ action, want string }{{"collect", "collected"}, {"discard", "discarded"}} {
		r, err := e.QueryJob(ctx, step.action, j.ID)
		if err != nil || r.JobIdentity != j.JobIdentity || r.Result == nil || r.Result.Status != step.want {
			t.Fatal(step.action, r, err)
		}
	}
	if s := state(t, e); len(s.Jobs) != 1 || s.Jobs[j.ID].ProjectClosed == "" || e.warmReusable(s, s.Machines[m.Name]) {
		t.Fatal("discard must close the result without clearing the generation")
	}
	if calls, err := os.ReadFile(filepath.Join(dir, "calls")); err != nil || string(calls) != "submit\nstatus\ncollect\ncollect\ndiscard\n" {
		t.Fatal(string(calls), err)
	}
}

// The live queue requires a native inventory with a dedicated cloud pool.
// The fixture is fully isolated in the temporary project home.
func projectQueueInventory(t *testing.T, dir string) {
	t.Helper()
	for _, k := range []string{"FLEET_INVENTORY", "AGENT_HOME_FLEET_BRIDGE"} {
		t.Setenv(k, "")
	}
	host, err := os.Hostname()
	if err != nil {
		t.Fatal(err)
	}
	def, err := json.Marshal(map[string]any{
		"machines": map[string]fleet.Machine{"station": {
			Host: strings.ToLower(strings.Split(host, ".")[0]), SSH: "local.invalid", Environment: "lab",
			Limits: fleet.Limits{Load: 10, Jobs: 1},
		}},
		"roles": map[string]string{"desktop": "station"},
	})
	if err != nil {
		t.Fatal(err)
	}
	write := func(name string, data []byte) {
		t.Helper()
		if err := os.MkdirAll(filepath.Dir(name), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(name, data, 0600); err != nil {
			t.Fatal(err)
		}
	}
	src := filepath.Join(dir, "test-inventory.json")
	write(src, def)
	write(filepath.Join(dir, ".t3", "userdata", "environment-id"), []byte("lab\n"))
	for _, op := range [][]string{{"init", src}, {"activate"}} {
		if fleet.InventoryCommand(op, io.Discard, io.Discard) != 0 {
			t.Fatal(op)
		}
	}
	write(filepath.Join(filepath.Dir(fleet.NativePath(dir)), "machine-pools.json"),
		[]byte(`{"pools":{"cloud":{"members":[],"strategy":"capacity"}}}`))
}

func projectLivePolicy(t *testing.T, setup *Engine, dir string) (*Engine, func()) {
	t.Helper()
	f := filepath.Join(dir, ".config", "fleet", "policy.json")
	if err := os.MkdirAll(filepath.Dir(f), 0700); err != nil {
		t.Fatal(err)
	}
	save := func() {
		t.Helper()
		b, err := json.Marshal(setup.Policy)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(f, b, 0600); err != nil {
			t.Fatal(err)
		}
	}
	save()
	e, err := Home(false)
	if err != nil {
		t.Fatal(err)
	}
	e.Now = setup.Now
	return e, save
}

// Changing the policy file after a client starts must prevent a new
// reservation even when the process still has its original policy.
func TestWarmExplicitPolicyChangedBeforeAdmission(t *testing.T) {
	for _, path := range []string{"direct", "thread", "pool", "migration", "queue", "dispatch",
		"alternative", "alternative-migration", "dedicated", "create", "verify"} {
		t.Run(path, func(t *testing.T) {
			setup, _, m, args, dir := projectAdmissionLab(t)
			p := setup.Policy.CloudPool
			switch path {
			case "queue", "dispatch":
				projectQueueInventory(t, dir)
				p.Targets, p.UseWarmProjects = nil, true
			case "dedicated", "create", "verify":
				p.UseWarm, p.Provision, p.File = true, "anthropic", setup.Policy.Warm.File
				p.VerifyOnDemand = path == "verify"
				args = []string{firstTask}
				p.Commands = [][]string{args}
				d := setup.Policy.Providers["anthropic"]
				d.Limit = 2
				setup.Policy.Providers["anthropic"] = d
			}
			w := &setup.Policy.Workloads
			target := w.Targets[m.Name]
			target.Modes = append(target.Modes, "thread")
			w.Targets[m.Name] = target
			w.MigrationTargets = map[string]string{m.Name: hash("machine-key")}
			w.Thread = w.Compute
			alternative := strings.HasPrefix(path, "alternative")
			const second = "z-other"
			if alternative {
				other := *m
				other.Name, other.EnvironmentID, other.ExternalID, other.BootID = second, "env-two", "id-two", "boot-two"
				if err := setup.update(func(s *State) error {
					s.Machines[second], s.Generations[second] = &other, other.Generation
					return nil
				}); err != nil {
					t.Fatal(err)
				}
				grant := projectQueueGrant(&other)
				grant.Modes = append(grant.Modes, "thread")
				w.Targets[second], w.MigrationTargets[second] = grant, hash("second-key")
			}
			e, save := projectLivePolicy(t, setup, dir)
			s := state(t, e)
			if !e.jobEligible(s, s.Machines[m.Name], m.Profile.Name) ||
				!e.migrationApproved(s, s.Machines[m.Name], hash("machine-key")) {
				t.Fatal("expected an eligible live target")
			}
			if alternative && (!e.jobEligible(s, s.Machines[second], m.Profile.Name) ||
				!e.migrationApproved(s, s.Machines[second], hash("second-key"))) {
				t.Fatal("expected an eligible alternative")
			}
			if p.UseWarm {
				if v, err := e.CloudRun(ctx, "new", args, true, time.Time{}); err != nil || v.(Plan).Name != m.Name {
					t.Fatal("expected initial warm capacity", v, err)
				}
			}
			if p.UseWarmProjects {
				if _, err := e.EnqueueWarm(ctx, "queue", args, path == "queue", time.Time{}); err != nil {
					t.Fatal("queue unavailable before drain", err)
				}
				s = state(t, e)
			}
			if alternative {
				// The first member is still approved. Never downgrade a stale
				// invocation to a second, now unauthorized, target.
				delete(w.Targets, second)
				delete(w.MigrationTargets, second)
			} else {
				setup.Policy.Warm.Drain = true
				p.Provision = ""
			}
			save()
			if _, err := Home(false); err != nil {
				t.Fatal("invalid replacement policy", err)
			}
			var err error
			switch path {
			case "queue":
				_, err = e.EnqueueWarm(ctx, "queue", args, false, time.Time{})
			case "dispatch":
				_, err = e.admitJob(ctx, "compute", p.Profile, "", "queue", args, true, s.warmHead().Queue)
			case "migration", "alternative-migration":
				q := migrationRequest{Version: 1, ID: hash("request"), Job: "project:1", Generation: 2, Op: "acquire", Profile: m.Profile.Name,
					Attempt: 1, Limits: &migrationLimits{Machines: 1, Seconds: 600}}
				_, err = e.reserveMigration(q)
			case "alternative":
				_, err = e.RunJob(ctx, "thread", p.Profile, "", "thread", []string{"example"})
			case "dedicated":
				_, err = e.CloudRun(ctx, "new", args, false, time.Time{})
			case "create", "verify":
				// A choice made earlier must be checked again after the writer lock.
				r := Request{ID: provisionID("new"), JobID: "new", Action: path,
					Name: DefaultName("cloud", "new"), Provider: "anthropic", Profile: p.Profile, File: p.File}
				if path == "verify" {
					r.Name, r.Generation = m.Name, m.Generation
				}
				r.JobIntent = cloudBinding(cloudIntent(p.Profile, r.Name, args))
				_, err = e.Submit(ctx, r, true)
			case "pool":
				_, err = e.runJob(ctx, "compute", m.Profile.Name, "", "pool", args, true)
			case "thread":
				_, err = e.RunJob(ctx, "thread", m.Profile.Name, m.Name, "thread", []string{"example"})
			default:
				_, err = e.RunJob(ctx, "compute", m.Profile.Name, m.Name, "direct", args)
			}
			if err != ErrPolicy {
				t.Error("wanted policy refusal, got", err)
			}
			after := state(t, e)
			if _, err := os.Stat(filepath.Join(dir, "calls")); !os.IsNotExist(err) || hash(after.Jobs) != hash(s.Jobs) ||
				hash(after.Migrations) != hash(s.Migrations) || hash(after.Operations) != hash(s.Operations) {
				t.Fatal("unexpected adapter call or reservation", err)
			}
		})
	}
}

func TestWarmExplicitLiveReceiptAfterDrain(t *testing.T) {
	setup, _, m, args, dir := projectAdmissionLab(t)
	e, save := projectLivePolicy(t, setup, dir)
	first, err := e.runJob(ctx, "compute", m.Profile.Name, "", "build", args, true)
	if err != nil || first.Status != "uncertain" || first.ReceiptID == "" {
		t.Fatal(first, err)
	}
	setup.Policy.Warm.Drain = true
	save()
	v, err := e.ReuseCloud(ctx, "build", args, false, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	if r := v.(JobReply); r.Status != "succeeded" || r.JobIdentity != first.JobIdentity {
		t.Fatal("existing receipt lost", r)
	}
	if calls, err := os.ReadFile(filepath.Join(dir, "calls")); err != nil || string(calls) != "submit\nstatus\n" {
		t.Fatal("unexpected adapter calls", string(calls), err)
	}
}

func TestWarmExplicitLiveMigrationAfterWithdrawal(t *testing.T) {
	setup, _, m, _, dir := projectAdmissionLab(t)
	w := &setup.Policy.Workloads
	target := w.Targets[m.Name]
	target.Modes = append(target.Modes, "thread")
	w.Targets[m.Name], w.Thread = target, w.Compute
	w.MigrationTargets = map[string]string{m.Name: hash("machine-key")}
	e, save := projectLivePolicy(t, setup, dir)
	q := migrationRequest{Version: 1, ID: hash("request"), Job: "project:1", Generation: 2, Op: "acquire", Profile: m.Profile.Name,
		Attempt: 1, Limits: &migrationLimits{Machines: 1, Seconds: 600}}
	held, err := e.reserveMigration(q)
	if err != nil || held.State != "held" {
		t.Fatal(held, err)
	}
	delete(w.MigrationTargets, m.Name)
	save()
	commit := migrationRequest{Version: 1, ID: q.ID, Job: q.Job, Generation: q.Generation, Op: "commit"}
	if _, err := e.reserveMigration(commit); err != ErrPolicy {
		t.Fatal("stale commit", err)
	}
	if r, err := e.reserveMigration(q); err != nil || r != held {
		t.Fatal("lost prior lease", r, err)
	}
	current, err := Home(false)
	if err != nil {
		t.Fatal(err)
	}
	current.Now = setup.Now
	if r, err := current.reserveMigration(commit); err != nil || r.State != "released" || r.Reason != "approval_withdrawn" {
		t.Fatal("fresh commit must release withdrawn destination", r, err)
	}
}

func TestWarmExplicitIndependentTarget(t *testing.T) {
	e, _, _, args, q := explicitWarmLab(t)
	other := create("independent")
	other.Profile, other.File = q.Profile, e.Policy.Warm.File
	submit(t, e, other, "completed")
	m := state(t, e).Machines[other.Name]
	e.Policy.CloudPool.Targets = append(e.Policy.CloudPool.Targets, other.Name)
	e.Policy.Workloads.Targets[other.Name] = projectQueueGrant(m)
	e.Policy.Warm.Drain = true
	for _, dry := range []bool{true, false} {
		r, err := e.ReuseCloud(ctx, "build", args, dry, time.Time{})
		if err != nil || dry && r.(Plan).Name != other.Name || !dry && r.(JobReply).Name != other.Name {
			t.Fatal("independent target", r, err)
		}
	}
}

// Hold an observation open in the adapter callback. A new
// job must route around the pending health read; only its own valid proof
// lets the probed generation serve again.
func TestWarmPresenceAdmissionDuringRenewal(t *testing.T) {
	e, now := presenceLab(t)
	warmPool(e)
	e.Policy.CloudPool.VerifyOnDemand = false
	names := e.WarmCandidates(state(t, e))
	if len(names) != 2 {
		t.Fatal(names)
	}
	var checked string
	e.Invoke = func(run context.Context, c Call) Reply {
		if c.Action != "observe" || c.Name != names[0] {
			t.Fatalf("unexpected call: %s %s", c.Action, c.Name)
		}
		candidates := e.WarmCandidates(state(t, e))
		if !slices.Equal(candidates, names[1:]) {
			t.Fatal("incorrect candidates", candidates)
		}
		for _, dry := range []bool{true, false} {
			v, err := e.CloudRun(run, "during", []string{firstTask}, dry, time.Time{})
			if err != nil {
				t.Fatal(err)
			}
			if dry && v.(Plan).Name != names[1] || !dry && v.(JobReply).Name != names[1] {
				t.Fatal("selected probing machine", v)
			}
		}
		if _, err := e.CloudRun(run, "second", []string{firstTask}, false, time.Time{}); err != ErrBusy {
			t.Fatal("admitted without another ready machine", err)
		}
		checked = c.ID
		return observed(e, c)
	}
	_, err := e.submit(ctx, Request{ID: "probe-renewing", Action: "health", Name: names[0], Generation: 1}, false, true)
	if err != nil {
		t.Fatal(err)
	}
	s := state(t, e)
	if checked == "" || len(s.Jobs) != 1 || s.Jobs["during"].Name != names[1] || !slices.Equal(e.WarmCandidates(s), names[:1]) {
		t.Fatal("invalid routing after renewal", e.WarmCandidates(s), s.Jobs)
	}
	*now = now.Add(45 * time.Second)
	if _, err := e.CloudRun(ctx, "after", []string{firstTask}, false, time.Time{}); err != ErrBusy {
		t.Fatal("admitted expired proof", err)
	}
}

// A normal successful verify has no short-lived proof. Even an explicit
// workload grant must wait for a fresh observation on an opted-in reserve.
func TestWarmPresenceInitialAdmission(t *testing.T) {
	e, now := warmLab(t)
	warmPool(e)
	e.Policy.CloudPool.VerifyOnDemand = false
	e.Policy.Warm.MinReady = 1
	d := e.Policy.Providers["anthropic"]
	d.Supports = append(d.Supports, warmPresence)
	e.Policy.Providers["anthropic"] = d
	reads := 0
	e.Invoke = func(run context.Context, c Call) Reply {
		if c.Action != "observe" {
			return e.simulate(c)
		}
		reads++
		if reads == 1 {
			return problem("blocked", "observe_unavailable")
		}
		return observed(e, c)
	}
	r := warm(t, e)
	if r.Action == nil || r.Action.Status != "completed" || r.Unproven != 1 || r.Ready != 0 || reads != 1 {
		t.Fatalf("paid creation must survive missing observation: %+v", r)
	}
	name := r.Machines[0].Name
	args := []string{firstTask}
	e.Policy.CloudPool.Targets = []string{name}
	refuse := func(id string) {
		t.Helper()
		for _, dry := range []bool{true, false} {
			if _, err := e.CloudRun(ctx, id, args, dry, time.Time{}); err != ErrBusy {
				t.Fatalf("pool admitted %s, dry=%t: %v", id, dry, err)
			}
		}
		if _, err := e.RunJob(ctx, "compute", "pilot", name, id, args); err != ErrBusy {
			t.Fatalf("direct admission %s: %v", id, err)
		}
		if s := state(t, e); len(s.Jobs) != 0 || len(e.WarmCandidates(s)) != 0 {
			t.Fatal("job reserved without valid proof")
		}
	}
	refuse("silent")
	// Manual verification makes the phase ready but cannot replace health.
	submit(t, e, Request{ID: "manual", Action: "verify", Name: name, Generation: 1}, "completed")
	if m := state(t, e).Machines[name]; m.Phase != "ready" || m.PresenceUntil != nil {
		t.Fatal("unexpected baseline", m)
	}
	refuse("generic")
	if err := e.Tick(ctx, "owner"); err != nil {
		t.Fatal(err)
	}
	if r, err := e.CloudRun(ctx, "fresh", args, true, time.Time{}); err != nil || r.(Plan).Name != name || reads != 2 {
		t.Fatal(r, err, reads)
	}
	*now = now.Add(45 * time.Second)
	refuse("fresh")
	if err := e.update(func(s *State) error {
		unbounded := s.Machines[name].Observed.Add(time.Minute + time.Nanosecond)
		s.Machines[name].PresenceUntil = &unbounded
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	refuse("unbounded")
}

func TestWarmPresencePaidVerifyRequiresSeparateRead(t *testing.T) {
	e, now := presenceLab(t)
	warmPool(e)
	*now = now.Add(time.Minute)
	var calls []string
	e.Invoke = func(_ context.Context, c Call) Reply {
		calls = append(calls, c.Action)
		if c.Action == "observe" {
			r := observed(e, c)
			r.ProbeID = "another-probe"
			return r
		}
		return e.simulate(c)
	}
	for range 2 {
		if _, err := e.CloudRun(ctx, "payer", []string{firstTask}, false, time.Time{}); err != ErrBusy {
			t.Fatal(err)
		}
	}
	if len(state(t, e).Jobs) != 0 || !slices.Equal(calls, []string{"verify", "observe"}) {
		t.Fatal("paid twice or assigned on generic verify", calls)
	}
	s := state(t, e)
	paid := s.Operations[provisionID("payer")].Name
	if q, ok := e.warmCheck(s, "other"); !ok || q.Name == paid {
		t.Fatal("offered a second paid verification on a claimed generation", q)
	}
	e.Invoke = nil
	if err := e.Tick(ctx, "owner"); err != nil {
		t.Fatal(err)
	}
	result, err := e.CloudRun(ctx, "payer", []string{firstTask}, false, time.Time{})
	if err != nil || result.(JobReply).Status != "running" {
		t.Fatal(result, err)
	}
	*now = now.Add(time.Minute)
	result, err = e.CloudRun(ctx, "payer", []string{firstTask}, false, time.Time{})
	if err != nil || result.(JobReply).Status != "succeeded" || len(state(t, e).Jobs) != 1 {
		t.Fatal("lost original receipt after proof expired", result, err)
	}
}

func TestWarmPresenceDeadlineAfterReservation(t *testing.T) {
	e, now := presenceLab(t)
	warmPool(e)
	s := state(t, e)
	m := s.Machines[e.WarmCandidates(s)[0]]
	args := []string{firstTask}
	j := Job{Mode: "compute", Profile: "pilot", Intent: cloudIntent("pilot", m.Name, args), Updated: *now,
		JobReply:      JobReply{JobIdentity: jobIdentity(m, "before-send"), Status: "uncertain", Reason: "submission_pending"},
		dispatchUntil: m.PresenceUntil}
	if err := e.update(func(s *State) error { s.Jobs = map[string]Job{j.ID: j}; return nil }); err != nil {
		t.Fatal(err)
	}
	*now = *m.PresenceUntil
	reply, err := e.exchangeJob(ctx, j, "submit", args)
	if err != nil || reply.Status != "blocked" || reply.Reason != "observation_expired" {
		t.Fatal(reply, err)
	}
	repeat, err := e.CloudRun(ctx, j.ID, args, false, time.Time{})
	if err != nil || repeat.(JobReply).Status != "blocked" || state(t, e).busy(j.Name) {
		t.Fatal(repeat, err)
	}
}

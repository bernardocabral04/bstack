package control

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"fleet/internal/profile"
)

func TestCloudPoolReuseAndCapacity(t *testing.T) {
	e := lab(t)
	submit(t, e, create("existing"), "completed")
	cmd := []string{"bun", "test"}
	e.Policy.CloudPool = &CloudPool{Profile: "default", Commands: [][]string{cmd}, Targets: []string{"existing"}}
	run := func(id string) (any, error) { return e.CloudRun(ctx, id, cmd, false, time.Time{}) }
	if r, err := run("first"); err != nil || r.(JobReply).Name != "existing" {
		t.Fatal(r, err)
	}
	if _, err := run("second"); !errors.Is(err, ErrBusy) {
		t.Fatal(err)
	}
	e.Policy.CloudPool.Provision = "anthropic"
	if r, err := run("second"); err != nil || r.(JobReply).Name != "cloud-"+hash("second")[:12] {
		t.Fatal(r, err)
	}
	if _, err := e.CloudRun(ctx, "first", []string{"bun", "install"}, false, time.Time{}); err != ErrPolicy {
		t.Fatal(err)
	}
	if _, err := e.RunJob(ctx, "compute", "default", "existing", "first", cmd); err != ErrConflict {
		t.Fatal(err)
	}
	if r, err := run("first"); err != nil || r.(JobReply).Status != "succeeded" {
		t.Fatal(r, err)
	}
	if r, err := run("second"); err != nil || r.(CloudResult).Cleanup.Status != "completed" {
		t.Fatal(r, err)
	}
	s := state(t, e)
	if len(s.Machines) != 1 || s.Machines["existing"] == nil || len(s.Jobs) != 2 {
		t.Fatal(s)
	}
}

func TestCloudPoolRestartCleanup(t *testing.T) {
	e := lab(t)
	args := []string{"echo", "do-not-save-this"}
	if _, err := e.CloudRun(ctx, "job", args, false, time.Time{}); err != nil {
		t.Fatal(err)
	}
	if err := e.Tick(ctx, "owner"); err != nil {
		t.Fatal(err)
	}
	s := state(t, e)
	raw, _ := json.Marshal(s)
	if strings.Contains(string(raw), args[1]) || len(s.Machines) != 1 || len(s.Operations) != 1 {
		t.Fatal("premature retirement or raw command")
	}
	if _, err := e.CloudRun(ctx, "job", []string{"different"}, false, time.Time{}); err != ErrConflict {
		t.Fatal(err)
	}
	if _, err := e.QueryJob(ctx, "status", "job"); err != nil {
		t.Fatal(err)
	}
	if _, err := e.RunJob(ctx, "compute", "default", DefaultName("cloud", "job"), "other", args); !errors.Is(err, ErrBusy) {
		t.Fatal("dedicated machine reused before retirement", err)
	}
	for range 2 {
		if err := e.Tick(ctx, "owner"); err != nil {
			t.Fatal(err)
		}
	}
	s = state(t, e)
	if len(s.Machines) != 0 || len(s.Operations) != 2 || s.Jobs["job"].Status != "succeeded" {
		t.Fatal(s)
	}
}

func TestCloudPoolLostCreation(t *testing.T) {
	e := lab(t)
	creates := 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "create" {
			creates++
			return problem("uncertain", "lost_reply")
		}
		return e.simulate(c)
	}
	for range 2 {
		r, err := e.CloudRun(ctx, "test", []string{"bun", "test"}, false, time.Time{})
		if err != nil || r.(*Operation).Status != "uncertain" {
			t.Fatal(r, err)
		}
	}
	if creates != 1 || len(state(t, e).Jobs) != 0 {
		t.Fatal(creates)
	}
}

// Exercise the live policy and subprocess contract with a local fixture.
// The first reply is lost. Only a read may resolve it; archive isn't release.
func TestCloudPoolLiveReceipt(t *testing.T) {
	t.Run("git", func(t *testing.T) { cloudLiveReceipt(t, false, false, false, "succeeded", 0) })
	t.Run("warm", func(t *testing.T) { cloudLiveReceipt(t, false, true, false, "succeeded", 0) })
	t.Run("bun", func(t *testing.T) { cloudLiveReceipt(t, true, false, false, "succeeded", 0) })
	t.Run("bun-failure", func(t *testing.T) { cloudLiveReceipt(t, true, false, false, "failed", 1) })
	t.Run("resume", func(t *testing.T) { cloudLiveReceipt(t, false, false, true, "succeeded", 0) })
	t.Run("resume-bun", func(t *testing.T) { cloudLiveReceipt(t, true, false, true, "succeeded", 0) })
}

func cloudLiveReceipt(t *testing.T, bun, warm, resume bool, want string, exit int) {
	digest := strings.Repeat("a", 64)
	e := lab(t)
	e.Simulated = false
	path := filepath.Join(t.TempDir(), "provider")
	path, _ = filepath.Abs(path)
	dir, _ := filepath.EvalSymlinks(filepath.Dir(path))
	path = filepath.Join(dir, "provider")
	script := `#!/usr/bin/env python3
import json,sys,pathlib
q=json.load(sys.stdin)
a=q.pop("action")
with pathlib.Path("calls").open("a") as f: print(a,file=f)
if a=="submit":
 assert q.pop("argv")==["git-roundtrip-v1"]
 pathlib.Path("receipt").write_text(json.dumps(q))
 sys.exit(5)
assert a=="status" and json.loads(pathlib.Path("receipt").read_text())==q
print(json.dumps(dict(q,status="succeeded",exitCode=0)))
`
	if bun {
		script = strings.Replace(script, `["git-roundtrip-v1"]`, `["bun","test","sha256:`+digest+`"]`, 1)
	}
	if exit != 0 {
		script = strings.Replace(script, `status="succeeded",exitCode=0`, `status="failed",exitCode=1`, 1)
	}
	if err := os.WriteFile(path, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	file, _ := filepath.Abs("../../examples/pilot.yaml")
	name := "pilot"
	if bun {
		name = "bun-pilot"
	}
	pro, err := profile.Load(file, name)
	if err != nil {
		t.Fatal(err)
	}
	zero := 0
	d := Driver{Mode: "automatic", Limit: 1, Path: path, SHA: sha, Supports: []string{"tool:git", "tool:bun", "t3", "receipt-v1"}, Cost: &zero}
	args := []string{firstTask}
	e.Policy = Policy{Version: 1, Profiles: map[string]string{name: pro.Digest}, Providers: map[string]Driver{"anthropic": d}, Workloads: Workloads{Compute: d}, CloudPool: &CloudPool{Profile: name, File: file, Provision: "anthropic", Commands: [][]string{args, {"bun", "test"}}}}
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "destroy" {
			return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
		}
		if c.Action == stagePreflight {
			return Reply{Version: 1, Status: "ok"}
		}
		return e.simulate(c)
	}
	if _, err := e.CloudRun(ctx, "unsafe", []string{"bun", "test"}, false, time.Time{}); err != ErrPolicy {
		t.Fatal(err)
	}
	if bun {
		args = []string{"bun", "test"}
		e.Policy.CloudPool.BunProjectSHA256 = digest
		e.Policy.Workloads.Compute.SHA = ""
		if _, err := e.CloudRun(ctx, "unsafe", args, false, time.Time{}); err != ErrPolicy {
			t.Fatal(err)
		}
		e.Policy.Workloads.Compute = d
		r, err := e.CloudRun(ctx, "proof", args, true, time.Time{})
		if err != nil || r.(Plan).BunProjectSHA256 != digest || len(state(t, e).Operations) > 0 {
			t.Fatal(r, err)
		}
	}
	if warm {
		e.Policy.Warm = &WarmPolicy{Profile: name, File: file, Provider: "anthropic", MinReady: 1, MaxMachines: 1, MaxAgeSeconds: 7200, RetireBeforeSeconds: 600, IdleSeconds: 900}
		e.Policy.CloudPool.UseWarm = true
		e.Policy.CloudPool.Provision = ""
		report, err := e.Warm(ctx, true)
		if err != nil || report.Ready != 1 {
			t.Fatal(report, err)
		}
	}
	run := func() (any, error) { return e.CloudRun(ctx, "proof", args, false, time.Time{}) }
	var r any
	if resume {
		e.Policy.CloudPool.ResumeProvisioned = true
		plan, err := e.CloudRun(ctx, "proof", args, true, time.Time{})
		if err != nil {
			t.Fatal(err)
		}
		req := plan.(Plan).Request
		req.Generation = 0 // The planner assigns the next generation on admission.
		submit(t, e, req, "completed")
		if err := e.Tick(ctx, "scheduler"); err != nil {
			t.Fatal(err)
		}
		r = state(t, e).Jobs["proof"].JobReply
	} else {
		r, err = run()
	}
	if err != nil {
		t.Fatal(err)
	}
	j, ok := r.(JobReply)
	if !ok || j.Status != "uncertain" || j.ReceiptID == "" {
		t.Fatalf("first: %#v", r)
	}
	if bun {
		e.Policy.CloudPool.BunProjectSHA256 = strings.Repeat("b", 64)
		if _, err = run(); err != ErrConflict {
			t.Fatal(err)
		}
		if j, err := e.QueryJob(ctx, "status", "proof"); err != nil || j.Status != "uncertain" {
			t.Fatal(j, err)
		}
		e.Policy.CloudPool.BunProjectSHA256 = digest
	}
	if err = e.Tick(ctx, "scheduler"); err != nil {
		t.Fatal(err)
	}
	if len(state(t, e).Operations) != 1 {
		t.Fatal("uncertain job retired")
	}
	for range 2 {
		r, err = run()
		if err != nil {
			t.Fatal(err)
		}
		if warm {
			got, ok := r.(JobReply)
			if !ok || got.Name != j.Name || got.Status != want || len(e.WarmCandidates(state(t, e))) != 1 || len(state(t, e).Operations) != 1 {
				t.Fatal(r)
			}
			continue
		}
		result := r.(CloudResult)
		if result.Job.Status != want || result.Job.ExitCode == nil || *result.Job.ExitCode != exit || result.Cleanup.Stage != "cleanup_pending" {
			t.Fatal(result)
		}
	}
	calls, _ := os.ReadFile(filepath.Join(dir, "calls"))
	if string(calls) != "submit\nstatus\n" || len(e.Policy.Workloads.Targets) != 0 {
		t.Fatal(string(calls))
	}
}

func TestCloudPoolBunPolicy(t *testing.T) {
	pin := strings.Repeat("a", 64)
	args := []string{"bun", "test"}
	p := CloudPool{Profile: "default", Commands: [][]string{args}, Provision: "anthropic", Targets: []string{"existing"}}
	for _, v := range []string{"abc", strings.ToUpper(pin), pin + "a", "sha256:" + pin} {
		p.BunProjectSHA256 = v
		if p.valid() {
			t.Fatal(v)
		}
	}
	p.BunProjectSHA256 = pin
	if !p.valid() {
		t.Fatal(p)
	}
	p.Provision = ""
	if p.valid() {
		t.Fatal("requires provision")
	}
	p.Provision = "anthropic"
	p.Commands = [][]string{{firstTask}}
	if p.valid() {
		t.Fatal("missing command")
	}
	p.Commands = [][]string{args, {"bun", "test", "sha256:" + pin}}
	if p.valid() {
		t.Fatal("internal command exposed")
	}
	p.Commands = [][]string{args}
	e := lab(t)
	e.Policy.CloudPool = &p
	submit(t, e, create("existing"), "completed")
	r, err := e.CloudRun(ctx, "dedicated", args, true, time.Time{})
	if err != nil || r.(Plan).Name == "existing" || r.(Plan).BunProjectSHA256 != pin {
		t.Fatal(r, err)
	}
	if _, err = e.CloudRun(ctx, "bad", []string{"bun", "test", "sha256:" + pin}, true, time.Time{}); err != ErrPolicy {
		t.Fatal(err)
	}
}

func TestCloudPoolBunCreationConflict(t *testing.T) {
	e := lab(t)
	args := []string{"bun", "test"}
	file, _ := filepath.Abs("../../examples/pilot.yaml")
	p := &CloudPool{Profile: "bun-pilot", File: file, Commands: [][]string{args}, Provision: "anthropic", BunProjectSHA256: strings.Repeat("a", 64)}
	e.Policy.CloudPool = p
	calls := 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "create" {
			calls++
			return problem("uncertain", "lost_reply")
		}
		return e.simulate(c)
	}
	r, err := e.CloudRun(ctx, "once", args, false, time.Time{})
	if err != nil || calls != 1 || r.(*Operation).Status != "uncertain" {
		t.Fatal(r, err, calls)
	}
	p.BunProjectSHA256 = strings.Repeat("b", 64)
	if _, err = e.CloudRun(ctx, "once", args, false, time.Time{}); err != ErrConflict || calls != 1 {
		t.Fatal(err, calls)
	}
}

// Both callers read the same idle pool before either acquires the writer lock.
func TestCloudPoolConcurrentSelection(t *testing.T) {
	e, _ := warmLab(t)
	fill(t, e)
	args := []string{firstTask}
	e.Policy.CloudPool = &CloudPool{UseWarm: true, Profile: "pilot", Commands: [][]string{args}}
	ready, release := make(chan struct{}, 2), make(chan struct{})
	type outcome struct {
		result any
		err    error
	}
	answers := make(chan outcome, 2)
	for _, id := range []string{"a", "b"} {
		go func() {
			client := *e
			first := true
			client.Now = func() time.Time {
				if first {
					first = false
					ready <- struct{}{}
					<-release
				}
				return e.now()
			}
			got, err := client.CloudRun(ctx, id, args, false, time.Time{})
			answers <- outcome{got, err}
		}()
	}
	for range 2 {
		select {
		case <-ready:
		case <-time.After(10 * time.Second):
			close(release)
			t.Fatal("no preview")
		}
	}
	close(release)
	seen := map[string]bool{}
	for range 2 {
		a := <-answers
		job, ok := a.result.(JobReply)
		if a.err != nil || !ok || job.Status != "running" || seen[job.Name] {
			t.Errorf("%v %v", a.result, a.err)
			continue
		}
		seen[job.Name] = true
	}
	s := state(t, e)
	if len(s.Jobs) != 2 || len(s.Machines) != 2 {
		t.Fatal("unexpected provisioning or missing jobs")
	}
	for _, j := range s.Jobs {
		if j.Intent != cloudIntent("pilot", j.Name, args) {
			t.Fatal("wrong target binding")
		}
	}
}

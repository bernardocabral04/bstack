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
	"fleet/internal/store"
)

var turnArgs = []string{firstTask}

func turnPool(t *testing.T) *CloudPool {
	t.Helper()
	file, err := filepath.Abs("../../examples/pilot.yaml")
	if err != nil {
		t.Fatal(err)
	}
	return &CloudPool{Profile: "openai-task", File: file, Provision: "openai", Commands: [][]string{turnArgs}}
}

// turnLab runs the live policy and subprocess contract against the real
// adapter modules. Only the provider page is scripted.
func turnLab(t *testing.T) (*Engine, string) {
	t.Helper()
	e := lab(t)
	e.Simulated = false
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	poll := turnPoll
	turnPoll = time.Millisecond
	t.Cleanup(func() { turnPoll = poll })
	repo, _ := filepath.Abs("../..")
	script, err := os.ReadFile("testdata/cloud_turn.py")
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(home, "provider")
	if err := os.WriteFile(path, []byte(strings.Replace(string(script), "@REPO@", repo, 1)), 0700); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	turnConfig(t, home, true)
	p := turnPool(t)
	pro, err := profile.Load(p.File, p.Profile)
	if err != nil {
		t.Fatal(err)
	}
	cost := 5
	e.Policy = Policy{Version: 1, Budget: 5, Profiles: map[string]string{p.Profile: pro.Digest}, CloudPool: p,
		Providers: map[string]Driver{"openai": {Mode: "automatic", Limit: 1, Path: path, SHA: sha, Cost: &cost, Supports: []string{"tool:git", "t3", firstTask}}}}
	return e, home
}

func turnConfig(t *testing.T, home string, task bool) {
	t.Helper()
	target := map[string]any{"environment": "fleet-dev", "t3Path": "/usr/local/bin/t3", "t3Version": "0.1.16", "archiveTask": true}
	if task {
		target["firstTask"] = firstTask
	}
	raw, _ := json.Marshal(map[string]any{"version": 1, "operator": "Bernardo", "defaultTarget": "dev", "chromeMcp": "/usr/bin/true", "targets": map[string]any{"dev": target}})
	dir := filepath.Join(home, ".config", "fleet")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "openai.json"), raw, 0600); err != nil {
		t.Fatal(err)
	}
}

func turnFault(t *testing.T, home, raw string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(home, "faults.json"), []byte(raw), 0600); err != nil {
		t.Fatal(err)
	}
}

func turnCalls(t *testing.T, home string) []string {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(home, "calls"))
	if err != nil && !os.IsNotExist(err) {
		t.Fatal(err)
	}
	return strings.Fields(string(raw))
}

func turnSent(t *testing.T, home string) int {
	t.Helper()
	var page struct{ Sent int }
	raw, err := os.ReadFile(filepath.Join(home, "page.json"))
	if err != nil || json.Unmarshal(raw, &page) != nil {
		t.Fatal(err, string(raw))
	}
	return page.Sent
}

func turnRun(e *Engine, wait time.Duration) (any, error) {
	until := time.Time{}
	if wait > 0 {
		until = time.Now().Add(wait)
	}
	return e.CloudRun(ctx, "proof", turnArgs, false, until)
}

func TestCloudTurnPolicy(t *testing.T) {
	if !turnPool(t).valid() {
		t.Fatal("documented policy refused")
	}
	for name, change := range map[string]func(*CloudPool){
		"other command": func(p *CloudPool) { p.Commands = [][]string{{"bun", "test"}} },
		"extra command": func(p *CloudPool) { p.Commands = append(p.Commands, []string{"bun", "test"}) },
		"extra argument": func(p *CloudPool) {
			p.Commands = [][]string{{firstTask, "x"}}
		},
		"reuse":       func(p *CloudPool) { p.Targets = []string{"existing"} },
		"bun project": func(p *CloudPool) { p.BunProjectSHA256 = strings.Repeat("a", 64) },
		"auto":        func(p *CloudPool) { p.Provision = "auto" },
	} {
		p := turnPool(t)
		change(p)
		if p.valid() {
			t.Fatal(name)
		}
	}
}

func TestCloudTurnBlobMatchesGit(t *testing.T) {
	// Computed independently by the adapter's tasks.blob.
	r := &turnRecord{Nonce: strings.Repeat("0123456789abcdef", 2), Name: "cloud-abc", Generation: 1}
	if r.blob() != "3fa6d06a81e26da0fb43d2289483be1449f8ccd8" {
		t.Fatal(r.blob())
	}
}

func TestCloudTurnSimulated(t *testing.T) {
	e := lab(t)
	e.Policy.CloudPool = turnPool(t)
	plan, err := e.CloudRun(ctx, "proof", turnArgs, true, time.Time{})
	if err != nil || len(plan.(Plan).Obstacles) != 0 || !slices.Contains(plan.(Plan).Warnings, "task_turn_scoped") {
		t.Fatal(plan, err)
	}
	if _, err := os.Stat(filepath.Dir(e.Path)); !os.IsNotExist(err) {
		t.Fatal("plan wrote state")
	}
	// The client may die between the creation and the record of its task.
	p, name := e.Policy.CloudPool, DefaultName("cloud", "proof")
	req := Request{Action: "create", ID: provisionID("proof"), Name: name, Provider: "openai", Profile: p.Profile, File: p.File,
		JobID: "proof", JobIntent: cloudBinding(cloudIntent(p.Profile, name, turnArgs))}
	submit(t, e, req, "completed")
	s := state(t, e)
	if m := s.Machines[name]; m.Phase != "task_verified" || s.jobEligible(m, p.Profile, e.now()) {
		t.Fatal("a turn is never ready for work", m)
	}
	for range 2 {
		r, err := turnRun(e, 0)
		if err != nil {
			t.Fatal(err)
		}
		got := r.(CloudResult)
		if got.Job.Status != "succeeded" || got.Job.Reason != "task_verified" || got.Job.ExitCode != nil || got.Cleanup.Status != "completed" {
			t.Fatal(got)
		}
	}
	if s := state(t, e); len(s.Machines) != 0 || len(s.Jobs) != 1 || len(s.Operations) != 2 {
		t.Fatal(s)
	}
	// An ordinary simulated creation keeps its historical phase.
	r := create("plain")
	r.Provider = "openai"
	submit(t, e, r, "completed")
	if m := state(t, e).Machines["plain"]; m.Phase != "ready" {
		t.Fatal(m.Phase)
	}
}

func TestCloudTurnRefusesServerProfiles(t *testing.T) {
	for _, sim := range []bool{true, false} {
		e, home := turnLab(t)
		if e.Simulated = sim; sim {
			e.Policy.Providers = Simulation().Providers
		}
		e.Policy.CloudPool.Profile = "pilot"
		r, err := turnRun(e, 0)
		if err != nil || !slices.Contains(r.(Plan).Obstacles, "server_turn_scoped") {
			t.Fatal(r, err)
		}
		if len(state(t, e).Operations) != 0 || len(turnCalls(t, home)) != 0 {
			t.Fatal("refusal had effects")
		}
	}
}

func TestCloudTurnObstaclesBeforeSpending(t *testing.T) {
	for want, change := range map[string]func(*Engine, *Driver){
		"unsupported:" + firstTask: func(_ *Engine, d *Driver) { d.Supports = []string{"tool:git", "t3"} },
		"not_automatic":            func(_ *Engine, d *Driver) { d.Mode = "assisted" },
		"adapter_not_approved":     func(_ *Engine, d *Driver) { d.SHA = strings.Repeat("0", 64) },
		"profile_not_approved":     func(e *Engine, _ *Driver) { e.Policy.Profiles = nil },
		"budget_exceeded":          func(e *Engine, _ *Driver) { e.Policy.Budget = 4 },
		"cost_unknown":             func(_ *Engine, d *Driver) { d.Cost = nil },
	} {
		t.Run(want, func(t *testing.T) {
			e, home := turnLab(t)
			d := e.Policy.Providers["openai"]
			change(e, &d)
			e.Policy.Providers["openai"] = d
			r, err := turnRun(e, 0)
			if err != nil || !slices.Contains(r.(Plan).Obstacles, want) {
				t.Fatal(r, err)
			}
			if len(state(t, e).Operations) != 0 || len(turnCalls(t, home)) != 0 {
				t.Fatal("refusal had effects")
			}
		})
	}
}

func TestCloudTurnLive(t *testing.T) {
	e, home := turnLab(t)
	turnFault(t, home, `{"running":2}`)
	// Without a deadline the answer in progress is only reported.
	r, err := turnRun(e, 0)
	if err != nil || r.(*Operation).Reason != "turn_running" {
		t.Fatal(r, err)
	}
	for range 2 {
		r, err = turnRun(e, time.Minute)
		if err != nil {
			t.Fatal(err)
		}
		got := r.(CloudResult)
		if got.Job.Status != "succeeded" || got.Job.Reason != "task_verified" || got.Job.ReceiptID == "" || got.Job.ExitCode != nil ||
			got.Cleanup.Stage != "cleanup_pending" || got.Cleanup.Reason != "archived" {
			t.Fatal(got)
		}
	}
	want := []string{"preflight", "create", "bootstrap", "bootstrap", "bootstrap", "verify", "destroy"}
	if calls := turnCalls(t, home); !slices.Equal(calls, want) || turnSent(t, home) != 1 {
		t.Fatal(calls)
	}
	// Archived is not released. The reservation still counts.
	s := state(t, e)
	if used(s, "openai") != 1 || spent(s) != 5 {
		t.Fatal(s.Machines)
	}
	r, err = e.CloudRun(ctx, "another", turnArgs, false, time.Time{})
	if err != nil || !slices.Contains(r.(Plan).Obstacles, "budget_exceeded") {
		t.Fatal(r, err)
	}
	e.Policy.Budget = 10
	before := hash(state(t, e))
	r, err = e.CloudRun(ctx, "another", turnArgs, true, time.Time{})
	plan, ok := r.(Plan)
	if err != nil || !ok || !slices.Equal(plan.Obstacles, []string{"capacity"}) ||
		!slices.Contains(plan.Warnings, "capacity_queue") || !slices.Contains(plan.Warnings, "task_turn_scoped") ||
		hash(state(t, e)) != before || !slices.Equal(turnCalls(t, home), want) {
		t.Fatal("preview hid the unreleased generation or sent a request", r, err)
	}
	if _, err = e.CloudRun(ctx, "another", turnArgs, false, time.Time{}); !errors.Is(err, ErrBusy) {
		t.Fatal(err)
	}
	// No executor remains, so even logs only return the stored result.
	if j, err := e.QueryJob(ctx, "logs", "proof"); err != nil || j.Status != "succeeded" || j.Logs != "" {
		t.Fatal(j, err)
	}
	if _, err = e.CloudRun(ctx, "proof", []string{"bun", "test"}, false, time.Time{}); err != ErrPolicy {
		t.Fatal(err)
	}
	if calls := turnCalls(t, home); !slices.Equal(calls, want) {
		t.Fatal(calls)
	}
}

func TestCloudTurnLostRepliesNeverRepeat(t *testing.T) {
	for _, action := range []string{"create", "destroy"} {
		t.Run(action, func(t *testing.T) {
			e, home := turnLab(t)
			turnFault(t, home, `{"drop":"`+action+`"}`)
			key := provisionID("proof")
			for range 2 {
				r, err := turnRun(e, 0)
				if err != nil {
					t.Fatal(err)
				}
				if action == "create" {
					if op, ok := r.(*Operation); !ok || op == nil || op.Status != "uncertain" || len(state(t, e).Jobs) != 0 {
						t.Fatal(r)
					}
				} else {
					key = "release-" + hash("proof")
					if c, ok := r.(CloudResult); !ok || c.Job.Status != "succeeded" || c.Cleanup == nil || c.Cleanup.Status != "uncertain" {
						t.Fatal(r)
					}
				}
			}
			if _, err := e.Resume(ctx, key); err != nil {
				t.Fatal(err)
			}
			r, err := turnRun(e, 0)
			if c, ok := r.(CloudResult); err != nil || !ok || c.Job.Status != "succeeded" || c.Cleanup == nil || c.Cleanup.Reason != "archived" {
				t.Fatal(r, err)
			}
			calls := turnCalls(t, home)
			count := func(name string) (n int) {
				for _, c := range calls {
					if c == name {
						n++
					}
				}
				return n
			}
			if count("create") != 1 || count("destroy") != 1 || turnSent(t, home) != 1 {
				t.Fatal(calls)
			}
		})
	}
}

// A refuted or unproven task never succeeds. Its external task is still closed.
func TestCloudTurnFailureCloses(t *testing.T) {
	for _, tc := range []struct {
		reason string
		task   bool
		fault  string
	}{
		{"first_task_mismatch", true, `{"blob":"` + strings.Repeat("0", 40) + `"}`},
		{"first_task_missing", false, `{}`},
	} {
		t.Run(tc.reason, func(t *testing.T) {
			e, home := turnLab(t)
			turnConfig(t, home, tc.task)
			turnFault(t, home, tc.fault)
			for range 2 {
				r, err := turnRun(e, 0)
				if err != nil {
					t.Fatal(err)
				}
				got := r.(CloudResult)
				if got.Job.Status != "failed" || got.Job.Reason != tc.reason || got.Job.ReceiptID != "" || got.Cleanup.Reason != "archived" {
					t.Fatal(got.Job, got.Cleanup)
				}
			}
			if turnSent(t, home) != 1 {
				t.Fatal("task repeated")
			}
		})
	}
}

func TestCloudTurnPreflightRefusalLeavesNothing(t *testing.T) {
	e, home := turnLab(t)
	if err := os.Remove(filepath.Join(home, ".config/fleet/openai.json")); err != nil {
		t.Fatal(err)
	}
	r, err := turnRun(e, 0)
	if err != nil || r.(*Operation).Reason != "config_missing" {
		t.Fatal(r, err)
	}
	if s := state(t, e); len(s.Machines) != 0 || len(s.Jobs) != 0 || spent(s) != 0 {
		t.Fatal(s)
	}
}

// Evidence that cannot be tied to this identity is neither success nor
// permission to close somebody else's task.
func TestCloudTurnUnprovenIsPreserved(t *testing.T) {
	for want, change := range map[string]func(t *testing.T, path string, doc map[string]any) bool{
		"identity_mismatch": func(_ *testing.T, _ string, doc map[string]any) bool {
			doc["prep"].(map[string]any)["bootId"] = strings.Repeat("c", 64)
			return true
		},
		"first_task_unproven": func(t *testing.T, path string, _ map[string]any) bool {
			if err := os.Chmod(path, 0644); err != nil {
				t.Fatal(err)
			}
			return false
		},
	} {
		t.Run(want, func(t *testing.T) {
			e, home := turnLab(t)
			live := e.Policy
			// Finish the creation only, as a client that died before recording it.
			p, name := e.Policy.CloudPool, DefaultName("cloud", "proof")
			submit(t, e, Request{Action: "create", ID: provisionID("proof"), Name: name, Provider: "openai", Profile: p.Profile, File: p.File,
				JobID: "proof", JobIntent: cloudBinding(cloudIntent(p.Profile, name, turnArgs))}, "completed")
			files, _ := filepath.Glob(filepath.Join(home, ".local/state/fleet/openai/requests/*.json"))
			if len(files) != 1 {
				t.Fatal(files)
			}
			original, _ := os.ReadFile(files[0])
			var doc map[string]any
			if json.Unmarshal(original, &doc) != nil {
				t.Fatal(string(original))
			}
			if change(t, files[0], doc) {
				raw, _ := json.Marshal(doc)
				if err := os.WriteFile(files[0], raw, 0600); err != nil {
					t.Fatal(err)
				}
			}
			if err := e.Tick(ctx, "scheduler"); err != nil {
				t.Fatal(err)
			}
			r, err := turnRun(e, 0)
			if err != nil || r.(CloudResult).Job.Status != "uncertain" || r.(CloudResult).Job.Reason != want || r.(CloudResult).Cleanup != nil {
				t.Fatal(r, err)
			}
			if s := state(t, e); len(s.Jobs) != 0 || len(s.Operations) != 1 || slices.Contains(turnCalls(t, home), "destroy") {
				t.Fatal(s)
			}
			// A withdrawn approval stops the record and the close.
			if err := os.Chmod(files[0], 0600); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(files[0], original, 0600); err != nil {
				t.Fatal(err)
			}
			e.Policy.Profiles = nil
			if err := e.Tick(ctx, "scheduler"); err != nil {
				t.Fatal(err)
			}
			if s := state(t, e); len(s.Jobs) != 0 || len(s.Operations) != 1 {
				t.Fatal("withdrawn approval allowed an automatic close", s)
			}
			if _, err := turnRun(e, 0); err != ErrPolicy {
				t.Fatal(err)
			}
			e.Policy = live
			r, err = turnRun(e, 0)
			if err != nil || r.(CloudResult).Job.Status != "succeeded" || r.(CloudResult).Cleanup.Reason != "archived" {
				t.Fatal(r, err)
			}
			if turnSent(t, home) != 1 {
				t.Fatal("task repeated")
			}
		})
	}
}

func TestCloudTurnManagerChecksJournalBlob(t *testing.T) {
	e, home := turnLab(t)
	p, name := e.Policy.CloudPool, DefaultName("cloud", "proof")
	op := submit(t, e, Request{Action: "create", ID: provisionID("proof"), Name: name, Provider: "openai", Profile: p.Profile, File: p.File,
		JobID: "proof", JobIntent: cloudBinding(cloudIntent(p.Profile, name, turnArgs))}, "completed")
	// Change the journal after the adapter's own check succeeded. The manager
	// must independently validate the Git object before storing a receipt.
	path := filepath.Join(home, ".local/state/fleet/openai/requests", stepID(op, "create")+".json")
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	doc["prep"].(map[string]any)["firstTask"].(map[string]any)["blob"] = strings.Repeat("0", 40)
	raw, err = json.Marshal(doc)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, raw, 0600); err != nil {
		t.Fatal(err)
	}
	if err := e.Tick(ctx, "scheduler"); err != nil {
		t.Fatal(err)
	}
	j := state(t, e).Jobs["proof"]
	if j.Status != "failed" || j.Reason != "first_task_mismatch" || j.ReceiptID != "" || turnSent(t, home) != 1 {
		t.Fatal(j)
	}
}

func TestCloudTurnClientLostBeforeJob(t *testing.T) {
	e, home := turnLab(t)
	p, name := e.Policy.CloudPool, DefaultName("cloud", "proof")
	submit(t, e, Request{Action: "create", ID: provisionID("proof"), Name: name, Provider: "openai", Profile: p.Profile, File: p.File,
		JobID: "proof", JobIntent: cloudBinding(cloudIntent(p.Profile, name, turnArgs))}, "completed")
	if s := state(t, e); len(s.Jobs) != 0 || s.Machines[name].Phase != "task_verified" {
		t.Fatal(s)
	}
	for range 2 {
		if err := e.Tick(ctx, "scheduler"); err != nil {
			t.Fatal(err)
		}
		s := state(t, e)
		j, op := s.Jobs["proof"], s.Operations["release-"+hash("proof")]
		if j.Status != "succeeded" || j.Reason != "task_verified" || j.ReceiptID == "" || op == nil ||
			op.Stage != "cleanup_pending" || op.Reason != "archived" || spent(s) != 5 {
			t.Fatal(j, op, spent(s))
		}
	}
	got, err := turnRun(e, 0)
	if err != nil || got.(CloudResult).Job.Status != "succeeded" {
		t.Fatal(got, err)
	}
	if calls := turnCalls(t, home); !slices.Equal(calls, []string{"preflight", "create", "bootstrap", "verify", "destroy"}) || turnSent(t, home) != 1 {
		t.Fatal(calls)
	}
}

// The manager closes a recorded turn when the client died before asking.
func TestCloudTurnReaped(t *testing.T) {
	e, home := turnLab(t)
	p, name := e.Policy.CloudPool, DefaultName("cloud", "proof")
	submit(t, e, Request{Action: "create", ID: provisionID("proof"), Name: name, Provider: "openai", Profile: p.Profile, File: p.File,
		JobID: "proof", JobIntent: cloudBinding(cloudIntent(p.Profile, name, turnArgs))}, "completed")
	if j, err := e.settleTurn("proof"); err != nil || j.Status != "succeeded" {
		t.Fatal(j, err)
	}
	for range 2 {
		if err := e.Tick(ctx, "scheduler"); err != nil {
			t.Fatal(err)
		}
	}
	calls := turnCalls(t, home)
	if op := state(t, e).Operations["release-"+hash("proof")]; op == nil || op.Reason != "archived" || calls[len(calls)-1] != "destroy" || len(calls) != 5 {
		t.Fatal(op, calls)
	}
}

// turnClock gives a turn lab a clock that only the test moves.
func turnClock(e *Engine) func(time.Duration) {
	now := time.Unix(1600000000, 0)
	e.Now = func() time.Time { return now }
	return func(d time.Duration) { now = now.Add(d) }
}

func turnCount(calls []string, action string) (n int) {
	for _, c := range calls {
		if c == action {
			n++
		}
	}
	return n
}

// The client stops waiting while the turn still runs. The scheduler reads the
// same task at intervals, records the proof and closes it, all of it once.
func TestCloudTurnTickFollowsWithoutClient(t *testing.T) {
	for _, managed := range []bool{false, true} {
		t.Run(map[bool]string{false: "daemon", true: "manager"}[managed], func(t *testing.T) {
			client, home := turnLab(t)
			advance := turnClock(client)
			turnFault(t, home, `{"running":2}`)
			scheduler, owner := client, "scheduler"
			if managed {
				client.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3}
			}
			if _, err := turnRun(client, 0); err != nil {
				t.Fatal(err)
			}
			if managed {
				scheduler = elected(t, client, nil)
				owner = scheduler.leader.Writer
			}
			tick := func(want ...string) {
				t.Helper()
				if err := scheduler.Tick(ctx, owner); err != nil {
					t.Fatal(err)
				}
				if calls := turnCalls(t, home); !slices.Equal(calls, want) {
					t.Fatal(calls)
				}
			}
			want := []string{"preflight", "create", "bootstrap"}
			tick(want...)
			advance(time.Minute - time.Second)
			tick(want...)
			advance(time.Second)
			want = append(want, "bootstrap")
			tick(want...)
			tick(want...)
			if op := state(t, client).Operations[provisionID("proof")]; op.Status != "blocked" || op.Reason != "turn_running" {
				t.Fatal(op)
			}
			advance(time.Minute)
			want = append(want, "bootstrap", "verify")
			tick(want...)
			want = append(want, "destroy")
			for range 2 {
				tick(want...)
				advance(time.Hour)
			}
			s := state(t, client)
			j, op := s.Jobs["proof"], s.Operations["release-"+hash("proof")]
			if j.Status != "succeeded" || j.ReceiptID == "" || op == nil || op.Reason != "archived" || turnSent(t, home) != 1 {
				t.Fatal(j, op)
			}
			if r, err := turnRun(client, 0); err != nil || r.(CloudResult).Job.Status != "succeeded" {
				t.Fatal(r, err)
			}
		})
	}
}

// A withdrawn approval neither reads the turn nor changes why it waits, so
// the same request goes on once the approval is back.
func TestCloudTurnTickRevalidatesPolicy(t *testing.T) {
	e, home := turnLab(t)
	advance := turnClock(e)
	turnFault(t, home, `{"running":1}`)
	if r, err := turnRun(e, 0); err != nil || r.(*Operation).Reason != "turn_running" {
		t.Fatal(r, err)
	}
	advance(time.Hour)
	live, before := e.Policy, turnCalls(t, home)
	events := len(state(t, e).Operations[provisionID("proof")].Events)
	for name, change := range map[string]func(*Policy, *Driver){
		"pool":    func(p *Policy, _ *Driver) { p.CloudPool = nil },
		"other":   func(p *Policy, _ *Driver) { c := *p.CloudPool; c.Profile = "pilot"; p.CloudPool = &c },
		"profile": func(p *Policy, _ *Driver) { p.Profiles = nil },
		"mode":    func(_ *Policy, d *Driver) { d.Mode = "assisted" },
		"task":    func(_ *Policy, d *Driver) { d.Supports = []string{"tool:git", "t3"} },
		"adapter": func(_ *Policy, d *Driver) { d.SHA = strings.Repeat("0", 64) },
		"account": func(_ *Policy, d *Driver) { d.Supports = append(slices.Clone(d.Supports), "account:another") },
	} {
		d := live.Providers["openai"]
		e.Policy = live
		change(&e.Policy, &d)
		e.Policy.Providers = map[string]Driver{"openai": d}
		if err := e.Tick(ctx, "scheduler"); err != nil {
			t.Fatal(name, err)
		}
		op := state(t, e).Operations[provisionID("proof")]
		if !turnWaiting(op) || len(op.Events) != events || !slices.Equal(turnCalls(t, home), before) {
			t.Fatal(name, op)
		}
	}
	e.Policy = live
	for range 2 {
		if err := e.Tick(ctx, "scheduler"); err != nil {
			t.Fatal(err)
		}
	}
	if j := state(t, e).Jobs["proof"]; j.Status != "succeeded" || turnSent(t, home) != 1 {
		t.Fatal(j)
	}
}

func TestCloudTurnTickOnlyResumesWaiting(t *testing.T) {
	e, home := turnLab(t)
	advance := turnClock(e)
	turnFault(t, home, `{"running":1}`)
	if _, err := turnRun(e, 0); err != nil {
		t.Fatal(err)
	}
	advance(time.Minute)
	for name, change := range map[string]func(*Operation, *Machine){
		"waiting":    func(*Operation, *Machine) {},
		"invisible":  func(o *Operation, _ *Machine) { o.Reason = "result_not_visible" },
		"uncertain":  func(o *Operation, _ *Machine) { o.Status, o.Reason = "uncertain", "client_lost" },
		"approval":   func(o *Operation, _ *Machine) { o.Reason = "approval_required" },
		"pending":    func(o *Operation, _ *Machine) { o.Pending = &Call{Action: "bootstrap"} },
		"running":    func(o *Operation, _ *Machine) { o.Status = "running" },
		"cancelled":  func(o *Operation, _ *Machine) { o.Status = "cancelled" },
		"recent":     func(o *Operation, _ *Machine) { o.Events[len(o.Events)-1].At = e.now().Add(-59 * time.Second) },
		"intent":     func(o *Operation, _ *Machine) { o.JobIntent = "other" },
		"generation": func(_ *Operation, m *Machine) { m.Generation++ },
		"digest":     func(_ *Operation, m *Machine) { m.Profile.Digest = "changed" },
		"external":   func(_ *Operation, m *Machine) { m.ExternalID = "" },
	} {
		s := state(t, e)
		op := s.Operations[provisionID("proof")]
		change(op, s.Machines[op.Name])
		if got := e.turnResumable(s, op); got != (name == "waiting" || name == "invisible") {
			t.Fatal(name, got)
		}
	}
	// The wait grows with the age of the request and never passes an hour.
	created := time.Unix(1600000000, 0)
	for age, want := range map[time.Duration]time.Duration{0: time.Minute, 20 * time.Minute: 5 * time.Minute, 24 * time.Hour: time.Hour} {
		op := &Operation{Created: created, Events: []Event{{At: created.Add(age)}}}
		if got := turnDue(op).Sub(created.Add(age)); got != want {
			t.Fatal(age, got)
		}
	}
}

// Nobody waits for a turn that then fails. The manager records the failure and
// asks once to close its task, only while the approval stands.
func TestCloudTurnManagerClosesFailure(t *testing.T) {
	for _, reason := range []string{"turn_cancelled", "turn_timeout"} {
		t.Run(reason, func(t *testing.T) {
			client, _ := turnLab(t)
			advance := turnClock(client)
			client.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3}
			adapter := *client
			var calls []string
			client.Invoke = func(ctx context.Context, c Call) Reply {
				calls = append(calls, c.Action)
				switch {
				case c.Action == "destroy":
					return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
				case c.Action != "bootstrap":
					return adapter.call(ctx, c)
				case turnCount(calls, "bootstrap") == 1:
					return problem("blocked", "turn_running")
				}
				return problem("failed", reason)
			}
			if _, err := turnRun(client, 0); err != nil {
				t.Fatal(err)
			}
			manager := elected(t, client, nil)
			tick := func() *State {
				t.Helper()
				if err := manager.Tick(ctx, manager.leader.Writer); err != nil {
					t.Fatal(err)
				}
				return state(t, client)
			}
			tick()
			advance(time.Minute)
			s := tick()
			if op := s.Operations[provisionID("proof")]; op.Status != "failed" || op.Reason != reason || len(s.Jobs) != 0 {
				t.Fatal(op, s.Jobs)
			}
			approved := manager.Policy.Profiles
			manager.Policy.Profiles = nil
			if s = tick(); len(s.Jobs) != 0 || len(s.Operations) != 1 {
				t.Fatal("withdrawn approval allowed an automatic close", s)
			}
			manager.Policy.Profiles = approved
			for range 3 {
				s = tick()
				advance(time.Hour)
			}
			j, op := s.Jobs["proof"], s.Operations["release-"+hash("proof")]
			if j.Status != "failed" || j.Reason != reason || j.ReceiptID != "" || op == nil || op.Reason != "archived" || spent(s) != 5 {
				t.Fatal(j, op, spent(s))
			}
			if !slices.Equal(calls, []string{"preflight", "create", "bootstrap", "bootstrap", "destroy"}) {
				t.Fatal(calls)
			}
		})
	}
	// Without an external task there is nothing to record or close.
	t.Run("not created", func(t *testing.T) {
		e, _ := turnLab(t)
		var calls []string
		e.Invoke = func(_ context.Context, c Call) Reply {
			calls = append(calls, c.Action)
			if c.Action == "create" {
				return problem("failed", "provider_failure")
			}
			return Reply{Version: 1, Status: "ok", Reason: "preflight_ready"}
		}
		if r, err := turnRun(e, 0); err != nil || r.(*Operation).Status != "failed" {
			t.Fatal(r, err)
		}
		if err := e.Tick(ctx, "scheduler"); err != nil {
			t.Fatal(err)
		}
		if s := state(t, e); len(s.Jobs) != 0 || len(s.Machines) != 0 || len(s.Operations) != 1 || len(calls) != 2 {
			t.Fatal(s, calls)
		}
	})
}

// Only authoritative state can name the turn to interrupt. No refusal reaches
// the adapter, and an accepted request writes nothing.
func TestCloudTurnCancelBoundaries(t *testing.T) {
	source, reserve, dir := replicated(t)
	pool := turnPool(t)
	pro, err := profile.Load(pool.File, pool.Profile)
	if err != nil {
		t.Fatal(err)
	}
	calls := 0
	for _, e := range []*Engine{source, reserve} {
		e.Policy.CloudPool = pool
		e.Policy.Profiles = map[string]string{pool.Profile: pro.Digest}
		e.Policy.Providers = map[string]Driver{"openai": {Mode: "automatic", Limit: 1, Supports: []string{turnCancel}}}
		e.Invoke = func(_ context.Context, c Call) Reply {
			calls++
			if c.Action != "cancel" || c.ExternalID != "task-1" {
				t.Error(c)
			}
			return Reply{Version: 1, Status: "ok", Reason: "cancelled", ExternalID: c.ExternalID}
		}
	}
	seed(t, source)
	primary := elected(t, source, nil)
	name := DefaultName("cloud", "proof")
	if err := primary.update(func(s *State) error {
		m := &Machine{Endpoint: Endpoint{Name: name, Generation: 1, Provider: "openai", ExternalID: "task-1", Port: 19000}, Profile: pro, Phase: "provisioning", Managed: true}
		op := &Operation{Plan: Plan{Request: Request{Action: "create", ID: provisionID("proof"), Name: name, Provider: "openai", Generation: 1, Profile: pool.Profile,
			JobID: "proof", JobIntent: cloudBinding(cloudIntent(pool.Profile, name, turnArgs))}, Resolved: pro, Steps: []string{"create", "bootstrap", "verify", "mesh"}},
			Status: "running", Stage: "bootstrap", Index: 1, Ticket: NewID(), Epoch: 1, Created: primary.now(), Until: primary.now().Add(8 * time.Minute)}
		op.Pending = &Call{Version: 1, ID: stepID(op, "bootstrap"), Action: "bootstrap", Endpoint: &m.Endpoint, Profile: &op.Resolved}
		s.Generations[name], s.Machines[name], s.Operations[op.ID] = 1, m, op
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	check := func(label string, e *Engine, want error) {
		t.Helper()
		before := calls
		r, err := e.CancelTurn(ctx, "proof")
		if want != nil {
			if !errors.Is(err, want) || calls != before {
				t.Fatal(label, r, err, calls)
			}
		} else if err != nil || r.Reason != "cancelled" || calls != before+1 {
			t.Fatal(label, r, err, calls)
		}
	}
	with := func(e *Engine, change func(*Engine)) *Engine {
		other := *e
		change(&other)
		return &other
	}
	was := hash(state(t, source))
	check("client of the source", source, nil)
	check("elected manager", primary, nil)
	if hash(state(t, source)) != was {
		t.Fatal("a cancellation changed the state")
	}
	check("passive reserve", reserve, ErrBusy)
	check("invented grant", with(source, func(e *Engine) { e.leader = &grant{NewID(), 1} }), ErrConflict)
	check("capability", with(source, func(e *Engine) {
		e.Policy.Providers = map[string]Driver{"openai": {Mode: "automatic", Limit: 1}}
	}), ErrPolicy)
	check("profile", with(source, func(e *Engine) { e.Policy.Profiles = nil }), ErrPolicy)
	check("other manager", with(source, func(e *Engine) { e.Policy.Manager = &Manager{ID: "other", FailoverSeconds: 4} }), ErrPolicy)
	check("remote manager", with(source, func(e *Engine) {
		e.Policy.Manager = &Manager{ID: "pool", FailoverSeconds: 4, Path: "/nonexistent"}
	}), ErrPolicy)
	offline := filepath.Join(dir, "offline")
	if err := os.WriteFile(offline, nil, 0600); err != nil {
		t.Fatal(err)
	}
	check("unreachable reserve", source, store.ErrUncertain)
	if err := os.Remove(offline); err != nil {
		t.Fatal(err)
	}
	elected(t, reserve, state(t, reserve))
	check("replaced source", source, ErrConflict)
	check("deposed manager", primary, ErrConflict)
	check("promoted reserve", reserve, nil)
}

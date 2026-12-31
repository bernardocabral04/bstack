package control

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"fleet/internal/profile"
)

func turnPython(t *testing.T) string {
	t.Helper()
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is required")
	}
	return python
}

// The driver uses a restricted PATH. Pin the launcher to the same interpreter
// as the fake client so the fixture identity check also holds on CI.
func putTurnProvider(t *testing.T, home, name, repo string, script []byte) {
	t.Helper()
	_, body, ok := strings.Cut(string(script), "\n")
	if !ok || !strings.HasPrefix(string(script), "#!") {
		t.Fatal("missing test provider shebang")
	}
	put(t, home, name, "#!"+turnPython(t)+" -IBS\n"+strings.Replace(body, "@REPO@", repo, 1), 0700)
}

// Exercise the adapter with the test-only emitter and a fake Codex whose
// Cloud side survives the death of a client. Installed launchers are covered
// separately and cannot start turns.
func turnCLI(t *testing.T, supports ...string) (*Engine, string, map[string]any) {
	t.Helper()
	e := lab(t)
	e.Simulated = false
	e.Now = nil
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(home, ".config"))
	t.Setenv("FLEET_OPENAI_CONFIG", "")
	t.Setenv("XDG_STATE_HOME", "")
	poll := turnPoll
	turnPoll = 50 * time.Millisecond
	t.Cleanup(func() { turnPoll = poll })
	python := turnPython(t)
	repo, err := filepath.EvalSymlinks("../..")
	if err != nil {
		t.Fatal(err)
	}
	repo, _ = filepath.Abs(repo)
	fake, err := os.ReadFile(filepath.Join(repo, "adapters/openai/tests/fake_codex.py"))
	if err != nil {
		t.Fatal(err)
	}
	put(t, home, "bin/codex", "#!"+python+"\n"+string(fake), 0700)
	target := map[string]any{"client": "codex-cli", "envId": "cloudenv0001", "workspace": "11111111-1111-4111-8111-111111111111",
		"t3Path": "/usr/local/bin/t3", "t3Version": "0.1.16", "firstTask": firstTask, "recoverTurn": true}
	raw, _ := json.Marshal(map[string]any{"version": 1, "defaultTarget": "cloud", "targets": map[string]any{"cloud": target},
		"codex": map[string]any{"path": filepath.Join(home, "bin/codex"), "version": "0.177.4"}})
	put(t, home, ".config/fleet/openai.json", string(raw), 0600)
	launcher, err := os.ReadFile(filepath.Join(repo, "adapters/openai/tests/launcher.py"))
	if err != nil {
		t.Fatal(err)
	}
	putTurnProvider(t, home, "test-provider", repo, launcher)
	path := filepath.Join(home, "test-provider")
	var refs map[string]any
	cmd := exec.Command(path)
	cmd.Stdin = strings.NewReader(`{"version":1,"provider":"openai","action":"capabilities","requestId":"c","name":"c","generation":1}`)
	if out, err := cmd.Output(); err != nil || json.Unmarshal(out, &refs) != nil || refs["status"] != "ok" {
		t.Fatal(string(out), err)
	}
	sha, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	p := turnPool(t)
	pro, err := profile.Load(p.File, p.Profile)
	if err != nil {
		t.Fatal(err)
	}
	cost := 5
	e.Policy = Policy{Version: 1, Budget: 5, Profiles: map[string]string{p.Profile: pro.Digest}, CloudPool: p,
		Providers: map[string]Driver{"openai": {Mode: "automatic", Limit: 1, Path: path, SHA: sha, Cost: &cost,
			Supports: append([]string{"tool:git", "t3", firstTask}, supports...)}}}
	return e, home, refs
}

func put(t *testing.T, home, name, body string, mode os.FileMode) {
	t.Helper()
	path := filepath.Join(home, name)
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), mode); err != nil {
		t.Fatal(err)
	}
}

func lines(t *testing.T, home, name string) int {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(home, "bin", name))
	if err != nil && !os.IsNotExist(err) {
		t.Fatal(err)
	}
	return strings.Count(string(raw), "\n")
}

func pin(e *Engine, supports ...string) {
	d := e.Policy.Providers["openai"]
	d.Supports = append(slices.Clone(d.Supports), supports...)
	e.Policy.Providers["openai"] = d
}

// The client dies while Cloud finishes the work. The same request ID gets the
// original result, once, for the approved account and project.
func TestCloudTurnCLIRecoversWithoutRepeating(t *testing.T) {
	e, home, refs := turnCLI(t)
	account, project := "account:"+refs["accountRef"].(string), "project:"+refs["projectRef"].(string)
	pin(e, account, "project:proj-000000000000000000000000")
	put(t, home, "bin/scenario.json", `{"orphan":true}`, 0600)
	r, err := turnRun(e, 0)
	if err != nil {
		t.Fatal(err)
	}
	if op, ok := r.(*Operation); !ok || op.Reason != "turn_running" {
		t.Fatal(r)
	}
	if err := os.Remove(filepath.Join(home, "bin/active")); err != nil {
		t.Fatal(err)
	}
	// Proof of another project is neither a success nor a permission to close.
	r, err = turnRun(e, time.Minute)
	if c, ok := r.(CloudResult); err != nil || !ok || c.Job.Status != "uncertain" || c.Job.Reason != "account_mismatch" || c.Cleanup != nil {
		t.Fatal(r, err)
	}
	if len(state(t, e).Jobs) != 0 {
		t.Fatal("recorded another project's result")
	}
	d := e.Policy.Providers["openai"]
	d.Supports[len(d.Supports)-1] = project
	for range 2 {
		r, err = turnRun(e, time.Minute)
		if err != nil {
			t.Fatal(err)
		}
		got := r.(CloudResult)
		if got.Job.Status != "succeeded" || got.Job.Reason != "task_verified" || got.Job.ReceiptID == "" || got.Cleanup.Reason != "archive_manual" {
			t.Fatal(got.Job, got.Cleanup)
		}
	}
	if n := lines(t, home, "work.jsonl"); n != 1 {
		t.Fatal("work ran", n, "times")
	}
}

func TestCloudTurnCLICancel(t *testing.T) {
	e, home, _ := turnCLI(t)
	if _, err := e.CancelTurn(ctx, "proof"); err != ErrMissing {
		t.Fatal(err)
	}
	put(t, home, "bin/scenario.json", `{"hold":true}`, 0600)
	done := make(chan any, 1)
	go func() {
		r, err := turnRun(e, time.Minute)
		if err != nil {
			r = err
		}
		done <- r
	}()
	other := &Engine{Path: e.Path, Policy: e.Policy}
	for deadline := time.Now().Add(20 * time.Second); ; time.Sleep(50 * time.Millisecond) {
		m := state(t, other).Machines[DefaultName("cloud", "proof")]
		if m != nil && m.ExternalID != "" {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("no task")
		}
	}
	// An untested capability is refused before the adapter is asked.
	if _, err := other.CancelTurn(ctx, "proof"); err != ErrPolicy {
		t.Fatal(err)
	}
	other.Policy.Providers = map[string]Driver{"openai": e.Policy.Providers["openai"]}
	pin(other, turnCancel)
	r, err := other.CancelTurn(ctx, "proof")
	if err != nil || r.Status != "ok" || r.Reason != "cancelled" {
		t.Fatal(r, err)
	}
	got, ok := (<-done).(CloudResult)
	if !ok || got.Job.Status != "failed" || got.Job.Reason != "turn_cancelled" || got.Job.ReceiptID != "" || got.Cleanup.Reason != "archive_manual" {
		t.Fatal(got)
	}
	if _, err := other.CancelTurn(ctx, "proof"); err != ErrConflict {
		t.Fatal(err)
	}
	if lines(t, home, "calls.jsonl") != 1 || lines(t, home, "work.jsonl") != 0 {
		t.Fatal("the cancelled turn was repeated")
	}
}

func TestCloudTurnClientInterruptedStages(t *testing.T) {
	for _, tc := range []struct {
		executable, reason string
		conclusive         bool
	}{
		{"fleet-openai-cli", "not_created", true},
		{"fleet-openai-cli", "not_found", false},
		{"fleet-openai", "not_created", false},
	} {
		t.Run(tc.executable+"-"+tc.reason, func(t *testing.T) {
			e := lab(t)
			e.Policy.Providers["openai"] = Driver{Path: "/test/" + tc.executable}
			o := &Operation{Plan: Plan{Request: Request{Provider: "openai", Action: "create", Name: "sample", Generation: 1}}, Status: "running", Pending: &Call{Action: "bootstrap"}}
			if e.inspectable(o) != (tc.executable == "fleet-openai-cli") {
				t.Fatal("wrong bootstrap recovery")
			}
			o.Pending = &Call{Action: "create"}
			s := &State{Machines: map[string]*Machine{"sample": {}}, Generations: map[string]int{"sample": 1}}
			e.applyReply(s, o, "lookup", problem("failed", tc.reason))
			if tc.conclusive {
				if o.Status != "failed" || o.Reason != "not_created" || o.Pending != nil || len(s.Machines) > 0 || s.Generations["sample"] != 0 {
					t.Fatal(o, s)
				}
			} else if o.Status != "uncertain" || o.Pending == nil || s.Machines["sample"] == nil {
				t.Fatal(o, s)
			}
		})
	}
}

// The operator's CLI is another process: it loads the same approved policy,
// never the grant. It interrupts a turn while the elected manager is still
// inside the long bootstrap, and the manager alone records and closes it.
func TestCloudTurnCLICancelBesideManager(t *testing.T) {
	lab, home, _ := turnCLI(t)
	policy := func(supports ...string) {
		t.Helper()
		p := lab.Policy
		d := p.Providers["openai"]
		d.Supports = append(slices.Clone(d.Supports), supports...)
		p.Providers = map[string]Driver{"openai": d}
		p.Manager = &Manager{ID: "test", FailoverSeconds: 3}
		raw, err := json.Marshal(p)
		if err != nil {
			t.Fatal(err)
		}
		// The manager reloads the policy at every pulse. Never show it half a file.
		put(t, home, ".config/fleet/next.json", string(raw), 0600)
		if err := os.Rename(filepath.Join(home, ".config/fleet/next.json"), filepath.Join(home, ".config/fleet/policy.json")); err != nil {
			t.Fatal(err)
		}
	}
	load := func() *Engine {
		t.Helper()
		e, err := Home(false)
		if err != nil {
			t.Fatal(err)
		}
		return e
	}
	policy(turnCancel)
	put(t, home, "bin/scenario.json", `{"hold":true}`, 0600)
	client, manager := load(), load()
	if r, err := turnRun(client, 0); err != nil || r.(*Operation).Status != "queued" {
		t.Fatal(r, err)
	}
	if _, err := client.CancelTurn(ctx, "proof"); err != ErrConflict {
		t.Fatal("no task exists yet", err)
	}
	done := make(chan error, 1)
	go func() { done <- manager.Daemon(ctx, true) }()
	key := provisionID("proof")
	for deadline := time.Now().Add(30 * time.Second); ; time.Sleep(50 * time.Millisecond) {
		op := state(t, client).Operations[key]
		if op.Status == "running" && op.Pending != nil && op.Pending.Action == "bootstrap" {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal(op)
		}
	}
	// The approval in force counts, not the one this client started with.
	policy()
	if _, err := client.CancelTurn(ctx, "proof"); err != ErrPolicy {
		t.Fatal(err)
	}
	policy(turnCancel, "project:proj-000000000000000000000000")
	if _, err := client.CancelTurn(ctx, "proof"); err != ErrPolicy {
		t.Fatal("cancellation with different project", err)
	}
	policy(turnCancel)
	r, err := client.CancelTurn(ctx, "proof")
	if err != nil || r.Status != "ok" || r.Reason != "cancelled" || client.leader != nil {
		t.Fatal(r, err)
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	s := state(t, client)
	j, op := s.Jobs["proof"], s.Operations["release-"+hash("proof")]
	if j.Status != "failed" || j.Reason != "turn_cancelled" || j.ReceiptID != "" || op == nil || op.Reason != "archive_manual" || s.Leadership.Epoch != 1 {
		t.Fatal(j, op, s.Leadership)
	}
	if err := load().Daemon(ctx, true); err != nil {
		t.Fatal(err)
	}
	got, err := turnRun(client, 0)
	if c, ok := got.(CloudResult); err != nil || !ok || c.Job.Reason != "turn_cancelled" || c.Cleanup.Reason != "archive_manual" {
		t.Fatal(got, err)
	}
	if _, err := client.CancelTurn(ctx, "proof"); err != ErrConflict {
		t.Fatal(err)
	}
	if lines(t, home, "calls.jsonl") != 1 || lines(t, home, "work.jsonl") != 0 {
		t.Fatal("the cancelled turn was repeated")
	}
}

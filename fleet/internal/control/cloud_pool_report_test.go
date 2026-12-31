package control

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"testing"
	"time"

	"fleet/internal/profile"
)

// doctorPool also checks what holds for every report: no route reads as
// permission, nothing private is shown and the doctor's own answer is the same
// as without the block.
func doctorPool(t *testing.T, e *Engine, file, name string, private ...string) CloudReport {
	t.Helper()
	r, err := e.CloudDoctor(file, name)
	if err != nil || r.Pool == nil || len(r.Pool.Routes) == 0 {
		t.Fatal(r, err)
	}
	s := state(t, e)
	p, err := profile.Load(file, name)
	if err != nil {
		t.Fatal(err)
	}
	if alone := e.cloudCandidates(s, p); r.Selected != alone.Selected {
		t.Fatal("the pool changed the selection", r.Selected, alone.Selected)
	}
	for _, route := range r.Pool.Routes {
		if route.Obstacles == nil || route.Unconfirmed == nil || len(route.Obstacles)+len(route.Unconfirmed) == 0 || route.Commands < 1 {
			t.Fatalf("%+v", route)
		}
	}
	raw, err := json.Marshal(r.Pool)
	if err != nil {
		t.Fatal(err)
	}
	for _, m := range s.Machines {
		private = append(private, m.Name, m.ExternalID, m.EnvironmentID, m.BootID, m.Profile.Digest)
	}
	for _, d := range e.Policy.Providers {
		private = append(private, d.Path, d.SHA)
	}
	private = append(private, e.Path, e.Policy.CloudPool.File, `"`+e.Policy.CloudPool.Profile+`"`)
	for _, v := range private {
		if v != "" && strings.Contains(string(raw), v) {
			t.Fatal("private value in the report", v, string(raw))
		}
	}
	return r
}

func (r *CloudPoolReport) route(t *testing.T, task string) CloudRoute {
	t.Helper()
	i := slices.IndexFunc(r.Routes, func(x CloudRoute) bool { return x.Task == task })
	if i < 0 {
		t.Fatalf("no %s in %+v", task, r)
	}
	return r.Routes[i]
}

func (r CloudRoute) expect(t *testing.T, path string, obstacles ...string) {
	t.Helper()
	if r.Path != path || !slices.Equal(r.Obstacles, obstacles) {
		t.Fatalf("got %+v, want %s %v", r, path, obstacles)
	}
}

// quiet checks that explaining an Ardia pool left no trace.
func (l *revisionLab) quiet(t *testing.T) {
	t.Helper()
	if _, err := os.Stat(l.Path); !os.IsNotExist(err) || len(l.actions) != 0 {
		t.Fatal("the diagnostic had effects", err, l.actions)
	}
}

func (l *revisionLab) private() []string {
	return []string{l.home, l.pin, l.account, l.project, l.grant.Project, l.grant.Profile, l.grant.Revision, l.grant.Tree, "Fleet RC97 T3 Lab", "private-operator"}
}

func TestPoolReportArdiaClean(t *testing.T) {
	onMac(t)
	l := revisionFixture(t)
	policy := hash(l.Policy)
	r := doctorPool(t, l.Engine, l.Policy.CloudPool.File, "openai-task", l.private()...)
	raw, err := json.Marshal(r.Pool)
	want := `{"profileRelation":"same","routes":[` +
		`{"task":"git-roundtrip-v1","effect":"git_proof","path":"openai_turn","commands":1,"localObstacles":[],"providerUnconfirmed":["availability","identity","isolation","model","price","quota","release","session"]},` +
		`{"task":"git-revision-v1","effect":"git_proof","path":"openai_turn","commands":1,"localObstacles":[],"providerUnconfirmed":["availability","identity","isolation","model","price","quota","release","revision","session"]}]}`
	if err != nil || string(raw) != want {
		t.Fatal(string(raw), err)
	}
	// The generic creation stays closed: the exit code depends on Selected.
	if r.Selected != "" || r.Reuse != (ReuseReport{State: "turn_scoped"}) || hash(l.Policy) != policy {
		t.Fatal(r)
	}
	l.quiet(t)
}

func TestPoolReportLinux(t *testing.T) {
	if runtime.GOOS == "darwin" {
		t.Skip("the Ardia controller is supported on macOS")
	}
	l := revisionFixture(t)
	r := doctorPool(t, l.Engine, l.Policy.CloudPool.File, "openai-task", l.private()...)
	for _, task := range []string{firstTask, revisionTask} {
		r.Pool.route(t, task).expect(t, pathTurn, "platform_unsupported")
	}
	if r.Selected != "" {
		t.Fatal(r.Selected)
	}
	l.quiet(t)
}

// Each route must repeat what the plan of the same task says.
func TestPoolReportRevisionDiverges(t *testing.T) {
	onMac(t)
	for name, c := range map[string]struct {
		change           func(*testing.T, *revisionLab)
		first, revisions string
	}{
		"target": {func(t *testing.T, l *revisionLab) {
			l.configure(t, func(target map[string]any) { target["revisionCheck"].(map[string]any)["revision"] = labTree })
		}, "ardia_config_not_approved", "ardia_config_not_approved"},
		"policy": {func(_ *testing.T, l *revisionLab) { l.Policy.CloudPool.RevisionCheck.Revision = labTree },
			"ardia_config_not_approved", "ardia_config_not_approved"},
		"capability": {func(_ *testing.T, l *revisionLab) {
			d := l.Policy.Providers["openai"]
			d.Supports = slices.DeleteFunc(d.Supports, func(s string) bool { return s == revisionTask })
			l.Policy.Providers["openai"] = d
		}, "ardia_config_not_approved", "unsupported:" + revisionTask},
		"profile": {func(_ *testing.T, l *revisionLab) {
			l.Policy.CloudPool.RevisionCheck.Profile = "sha256:" + strings.Repeat("a", 64)
		}, "ardia_policy_required", "revision_profile_mismatch"},
	} {
		t.Run(name, func(t *testing.T) {
			l := revisionFixture(t)
			c.change(t, l)
			r := doctorPool(t, l.Engine, l.Policy.CloudPool.File, "openai-task", l.private()...)
			r.Pool.route(t, firstTask).expect(t, pathTurn, c.first)
			r.Pool.route(t, revisionTask).expect(t, pathTurn, c.revisions)
			for _, args := range l.Policy.CloudPool.commands() {
				v, err := l.CloudRun(ctx, "same-task", args, true, time.Time{})
				if err != nil || !slices.Equal(v.(Plan).Obstacles, r.Pool.route(t, args[0]).Obstacles) {
					t.Fatal(v, err)
				}
			}
			l.quiet(t)
		})
	}
}

func TestPoolReportNoVacancy(t *testing.T) {
	l := revisionFixture(t)
	if err := l.update(func(s *State) error {
		s.Machines["archived"] = &Machine{Endpoint: Endpoint{Name: "archived", Generation: 1, Provider: "openai"}, Phase: "cleanup_pending", Managed: true}
		s.Generations["archived"] = 1
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	before, err := os.ReadFile(l.Path)
	if err != nil {
		t.Fatal(err)
	}
	want := []string{"capacity"}
	if runtime.GOOS != "darwin" {
		want = append(want, "platform_unsupported")
	}
	r := doctorPool(t, l.Engine, l.Policy.CloudPool.File, "openai-task", l.private()...)
	for _, task := range []string{firstTask, revisionTask} {
		r.Pool.route(t, task).expect(t, pathTurn, want...)
	}
	if after, err := os.ReadFile(l.Path); err != nil || string(after) != string(before) || len(l.actions) != 0 {
		t.Fatal("the diagnostic had effects", err, l.actions)
	}
}

// Another profile never hides the pool, and the pool never hides that the
// doctor was asked about another profile.
func TestPoolReportOtherProfile(t *testing.T) {
	l := revisionFixture(t)
	file := l.Policy.CloudPool.File
	same := doctorPool(t, l.Engine, file, "openai-task", l.private()...)
	other := doctorPool(t, l.Engine, file, "pilot", l.private()...)
	if same.Pool.Relation != "same" || other.Pool.Relation != "other_name" || other.Reuse.State != "profile_mismatch" ||
		other.Profile != "pilot" || hash(same.Pool.Routes) != hash(other.Pool.Routes) {
		t.Fatal(same.Pool, other)
	}
	changed := filepath.Join(l.home, "changed.yaml")
	writeOwnerTest(t, changed, []byte(strings.Replace(provisionYAML, "  task-cpa:\n", "  openai-task:\n", 1)), 0600)
	r := doctorPool(t, l.Engine, changed, "openai-task", l.private()...)
	if r.Digest == same.Digest {
		t.Fatal("the fixture must change the definition")
	}
	if r.Pool.Relation != "other_definition" || hash(r.Pool.Routes) != hash(same.Pool.Routes) {
		t.Fatal(r.Pool)
	}
	l.quiet(t)
}

func TestPoolReportAnthropic(t *testing.T) {
	e, clock := warmLab(t)
	fill(t, e)
	warmPool(e)
	p := e.Policy.CloudPool
	p.Provision = "anthropic"
	p.Commands = append(p.Commands, []string{"sh", "-c", "private-argument"}, []string{"sh", "-c", "private-other"})
	e.Invoke = func(_ context.Context, c Call) Reply {
		t.Errorf("unexpected provider action %s", c.Action)
		return Reply{}
	}
	before, err := os.ReadFile(e.Path)
	if err != nil {
		t.Fatal(err)
	}
	inspect := func() *CloudPoolReport {
		t.Helper()
		r := doctorPool(t, e, p.File, p.Profile, "private-")
		if len(r.Pool.Routes) != 2 || r.Pool.route(t, "command").Commands != 2 || r.Pool.route(t, "command").Effect != "command_execution" {
			t.Fatalf("%+v", r.Pool)
		}
		return r.Pool
	}
	r := inspect()
	if r.Relation != "same" {
		t.Fatal(r.Relation)
	}
	r.route(t, firstTask).expect(t, pathReuse)
	r.route(t, "command").expect(t, pathDedicated)
	*clock = clock.Add(6 * time.Minute)
	r = inspect()
	r.route(t, firstTask).expect(t, pathVerification)
	r.route(t, "command").expect(t, pathDedicated)
	p.Provision, p.VerifyOnDemand = "", false
	r = inspect()
	if r.Relation != "unconfirmed" {
		t.Fatal("no plan resolved a profile", r.Relation)
	}
	r.route(t, firstTask).expect(t, pathNone, "ready_capacity_required")
	r.route(t, "command").expect(t, pathNone, "ready_capacity_required")
	if after, err := os.ReadFile(e.Path); err != nil || string(after) != string(before) {
		t.Fatal("the diagnostic wrote state", err)
	}
	e.Policy.CloudPool = nil
	plain, err := e.CloudDoctor(p.File, p.Profile)
	raw, _ := json.Marshal(plain)
	if err != nil || strings.Contains(string(raw), "cloudPool") {
		t.Fatal("block without a pool", string(raw), err)
	}
}

func TestPoolReportAnthropicLive(t *testing.T) {
	e := lab(t)
	submit(t, e, create("first"), "completed")
	s := state(t, e)
	m := s.Machines["first"]
	m.Profile.Peers = ""
	adapter := filepath.Join(filepath.Dir(e.Path), "compute-test")
	if err := os.WriteFile(adapter, []byte("#!/bin/sh\nexit 1\n"), 0700); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(adapter)
	if err != nil {
		t.Fatal(err)
	}
	project := []string{projectTask, "fixture", "sha256:" + hash("source"), "go", "test"}
	e.Simulated = false
	e.Policy.Profiles = map[string]string{m.Profile.Name: m.Profile.Digest}
	e.Policy.Revision = m.Profile.Revision
	pool := &CloudPool{Profile: m.Profile.Name, Targets: []string{"first"}, Commands: [][]string{{firstTask}, project}}
	e.Policy.CloudPool = pool
	e.Policy.Workloads = Workloads{
		Compute: Driver{Path: adapter, SHA: sha, Mode: "automatic", Limit: 1, Supports: []string{projectTask, "receipt-v1"}},
		Targets: map[string]WorkTarget{"first": projectQueueGrant(m)},
	}
	e.Invoke = func(_ context.Context, c Call) Reply {
		t.Errorf("unexpected provider action %s", c.Action)
		return Reply{}
	}
	check := func(first, second []string, path string) {
		t.Helper()
		before := hash(s)
		r := e.poolReport(s, m.Profile)
		if hash(s) != before {
			t.Fatal("the diagnostic changed its snapshot")
		}
		r.route(t, firstTask).expect(t, path, first...)
		work := r.route(t, projectTask)
		work.expect(t, path, second...)
		if work.Effect != "project_execution" {
			t.Fatal(work)
		}
		raw, _ := json.Marshal(r)
		for _, v := range append(project[1:], "first", adapter, sha, m.ExternalID, m.EnvironmentID) {
			if strings.Contains(string(raw), `"`+v) {
				t.Fatal("private value in the report", v, string(raw))
			}
		}
	}
	check(nil, nil, pathReuse)
	s.Jobs = map[string]Job{"other": {Mode: "compute", JobReply: JobReply{JobIdentity: JobIdentity{Name: "outside"}, Status: "running"}}}
	check([]string{"compute_full"}, []string{"compute_full"}, pathReuse)
	delete(s.Jobs, "other")
	e.Policy.Workloads.Targets = nil
	busy := []string{"ready_capacity_required"}
	check(busy, busy, pathNone)
	// A dedicated creation is not approved for this policy.
	pool.Provision = "anthropic"
	refused := []string{ErrPolicy.Error()}
	check(refused, refused, pathNone)
	e.Policy.Workloads.Compute.Path = filepath.Join(filepath.Dir(adapter), "fleet-anthropic-cli")
	turn := []string{providerTurnUnconfirmed}
	check(turn, turn, pathNone)
}

func TestPoolReportKinds(t *testing.T) {
	pinned := &CloudPool{Provision: "anthropic", BunProjectSHA256: hash("project")}
	for _, c := range []struct {
		pool         *CloudPool
		args         []string
		task, effect string
	}{
		{pinned, []string{"bun", "test"}, "bun-project", "project_execution"},
		{&CloudPool{}, []string{"bun", "test"}, "command", "command_execution"},
		{&CloudPool{}, []string{revisionTask, "fleet-lab", labCommit}, "command", "command_execution"},
		{&CloudPool{}, nil, "command", "command_execution"},
	} {
		if task, effect := c.pool.kind(c.args); task != c.task || effect != c.effect {
			t.Fatal(c.args, task, effect)
		}
	}
	for code, want := range map[string]string{
		"unsupported:tool:private": "unsupported:tool", "unsupported:cpa:work": "unsupported:cpa", "unsupported:transport:tailscale": "unsupported:transport",
		"unsupported:t3": "unsupported:t3", "unsupported:" + firstTask: "unsupported:" + firstTask, "capacity": "capacity",
		"private-value:detail": "plan_unavailable", "unsupported:private-name": "unsupported",
	} {
		if got := publicObstacle(code); got != want {
			t.Fatal(code, got)
		}
	}
}

// A provider effect is already too late to discover a known full executor.
// The same limit applies to a plan, its diagnostic and a new submission.
func TestPoolReportFullBeforeAnyProviderAction(t *testing.T) {
	for _, path := range []string{pathDedicated, pathVerification, pathReuse} {
		t.Run(path, func(t *testing.T) {
			e, s, names := liveReuse(t)
			p := e.Policy.CloudPool
			p.Provision = "anthropic"
			full := s.Machines[names[0]]
			id := "occupied"
			s.Jobs = map[string]Job{id: {Mode: "compute", Intent: hash("reserved"), JobReply: JobReply{JobIdentity: jobIdentity(full, id), Status: "running"}}}
			e.Policy.Workloads.Compute.Limit = 1
			switch path {
			case pathDedicated:
				p.UseWarm, p.VerifyOnDemand = false, false
			case pathVerification:
				for _, name := range names {
					s.Machines[name].Observed = e.now().Add(-6 * time.Minute)
				}
			}
			e.Path = filepath.Join(filepath.Dir(e.Path), "full.sqlite")
			if err := e.update(func(to *State) error { *to = *s; return nil }); err != nil {
				t.Fatal(err)
			}
			start := hash(state(t, e))
			preview, err := e.CloudRun(ctx, "later", []string{firstTask}, true, time.Time{})
			if err != nil {
				t.Fatal(err)
			}
			plan := preview.(Plan)
			if plan.path(p) != path || !slices.Equal(plan.Obstacles, []string{"compute_full"}) {
				t.Errorf("preview: %s %v", plan.path(p), plan.Obstacles)
			}
			r := e.poolReport(state(t, e), full.Profile)
			r.route(t, firstTask).expect(t, path, "compute_full")
			if _, err := e.CloudRun(ctx, "later", []string{firstTask}, false, time.Time{}); !errors.Is(err, ErrBusy) {
				t.Fatalf("admission: %v", err)
			}
			if hash(state(t, e)) != start {
				t.Fatal("reserved a request despite a full executor")
			}
		})
	}
}

// The state used by the diagnostic cannot be passed to a real execution.
func TestPoolReportSnapshotRefusesWrites(t *testing.T) {
	e := lab(t)
	if _, err := e.cloudRun(ctx, "run", []string{firstTask}, false, time.Time{}, false, state(t, e)); !errors.Is(err, ErrPolicy) {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Dir(e.Path)); !os.IsNotExist(err) {
		t.Fatal("snapshot wrote state", err)
	}
}

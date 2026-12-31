package control

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

// The rules before the plan could explain itself. Keep them literal: they are
// the reference that the shared checks must not widen or narrow.
func previousJobEligible(s *State, m *Machine, profile string, now time.Time) bool {
	if m == nil || m.Phase != "ready" || m.Profile.Name != profile || m.EnvironmentID == "" || m.ExternalID == "" || m.BootID == "" || s.busy(m.Name) || m.Observed.After(now) || now.Sub(m.Observed) > 5*time.Minute ||
		m.PresenceUntil != nil && !now.Before(*m.PresenceUntil) {
		return false
	}
	for _, op := range s.Operations {
		if op.Name == m.Name && !terminal(op) {
			return false
		}
	}
	return true
}

func previousWarmEligible(e *Engine, s *State, m *Machine, profile string, c *Operation) bool {
	if c == nil {
		return true
	}
	p := e.Policy.Warm
	if !p.Valid() || p.Drain || p.Profile != profile {
		return false
	}
	want, bad, err := e.warmProfile(p)
	if err != nil {
		return false
	}
	v, _ := e.warmInspect(s, p, want, len(bad) == 0, c, m)
	return v.State == warmReady
}

func previousProfileApproved(e *Engine, s *State, m *Machine) bool {
	if e.Simulated {
		return true
	}
	p := m.Profile
	if p.Digest == "" || e.Policy.Profiles[p.Name] != p.Digest || p.AgentHomeSync && p.Revision != e.Policy.Revision {
		return false
	}
	if p.Peers == "" {
		return true
	}
	if !e.allowed(m) {
		return false
	}
	for key, link := range e.desired(s) {
		if related(link, m.Name) && !fresh(s.Links[key], link, e.now()) {
			return false
		}
	}
	return true
}

func previousReusable(e *Engine, s *State, p *CloudPool, name, id string, args []string) bool {
	m := s.Machines[name]
	if !(previousJobEligible(s, m, p.Profile, e.now()) && previousWarmEligible(e, s, m, p.Profile, warmMember(s, m))) ||
		!m.Managed || m.Provider != "anthropic" ||
		s.heldForAnotherJob(m, id) || !previousProfileApproved(e, s, m) || !e.warmReusable(s, m) {
		return false
	}
	if claim := e.warmClaim(s, m); claim != "" && claim != id {
		return false
	}
	j := Job{Mode: "compute", Profile: p.Profile, Intent: cloudIntent(p.Profile, name, args),
		Adapter: e.Policy.Workloads.Compute.SHA, JobReply: JobReply{JobIdentity: jobIdentity(m, id)}}
	return e.jobAllowed(j) || e.warmAdmission(s, j)
}

// liveReuse returns a live policy over two recorded reserve members. Both
// drivers are the same pinned file, which no test may start.
func liveReuse(t *testing.T) (*Engine, *State, []string) {
	return liveReuseProfile(t, false)
}

func liveReuseProfile(t *testing.T, recovery bool) (*Engine, *State, []string) {
	t.Helper()
	e, _ := warmLab(t)
	if recovery {
		e.Policy.Warm.File = filepath.Join(t.TempDir(), "repair.yaml")
		if err := os.WriteFile(e.Policy.Warm.File, []byte("version: 1\ndefaultProfile: pilot\nprofiles:\n  pilot:\n    tools: {git: required}\n    t3: {server: required}\n    lifecycle: {autoRecover: true}\n"), 0600); err != nil {
			t.Fatal(err)
		}
	}
	fill(t, e)
	warmPool(e)
	s := state(t, e)
	names := e.WarmCandidates(s)
	dir := filepath.Join(filepath.Dir(e.Path), "adapter")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "compute-test")
	if err := os.WriteFile(path, []byte("#!/bin/sh\nexit 1\n"), 0700); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	m := s.Machines[names[0]]
	d := e.Policy.Providers["anthropic"]
	d.Path, d.SHA = path, sha
	d.Supports = []string{"tool:git", "t3", "recover"}
	e.Policy.Providers["anthropic"] = d
	e.Policy.Workloads.Compute = Driver{Path: path, SHA: sha, Mode: "automatic", Limit: 2, Supports: []string{projectTask, "receipt-v1"}}
	e.Policy.Workloads.Targets = map[string]WorkTarget{}
	e.Policy.Profiles, e.Policy.Trusted = map[string]string{m.Profile.Name: m.Profile.Digest}, map[string]string{}
	if m.Profile.AgentHomeSync {
		e.Policy.Revision = m.Profile.Revision
	}
	e.Simulated, s.Simulated = false, false
	e.Invoke = func(_ context.Context, c Call) Reply {
		t.Errorf("unexpected provider action %s", c.Action)
		return Reply{}
	}
	if got := e.WarmCandidates(s); len(got) != 2 {
		t.Fatal("expected two live members", got)
	}
	return e, s, names
}

func copyOf[T any](t *testing.T, v T) T {
	t.Helper()
	var out T
	b, err := json.Marshal(v)
	if err == nil {
		err = json.Unmarshal(b, &out)
	}
	if err != nil {
		t.Fatal(err)
	}
	return out
}

type reuseChange struct {
	name  string
	apply func(*Engine, *State, *Machine)
}

func addJob(s *State, m *Machine, id, status string) {
	if s.Jobs == nil {
		s.Jobs = map[string]Job{}
	}
	s.Jobs[id] = Job{Mode: "compute", JobReply: JobReply{JobIdentity: jobIdentity(m, id), Status: status}}
}

func addOp(e *Engine, s *State, m *Machine, action, status string) *Operation {
	o := &Operation{Plan: Plan{Request: Request{ID: "x-" + action + status, Action: action, Name: m.Name, Generation: m.Generation}},
		Status: status, Created: e.now()}
	s.Operations[o.ID] = o
	return o
}

func reuseChanges() []reuseChange {
	at := func(d time.Duration) func(*Engine, *State, *Machine) {
		return func(e *Engine, _ *State, m *Machine) { m.Observed = e.now().Add(d) }
	}
	until := func(d time.Duration) func(*Engine, *State, *Machine) {
		return func(e *Engine, _ *State, m *Machine) { v := e.now().Add(d); m.PresenceUntil = &v }
	}
	list := []reuseChange{
		{"none", func(*Engine, *State, *Machine) {}},
		{"limit of age", at(-5 * time.Minute)}, {"old", at(-5*time.Minute - 1)}, {"future", at(1)},
		{"presence", until(1)}, {"presence over", until(0)},
		{"environment", func(_ *Engine, _ *State, m *Machine) { m.EnvironmentID = "" }},
		{"external", func(_ *Engine, _ *State, m *Machine) { m.ExternalID = "" }},
		{"boot", func(_ *Engine, _ *State, m *Machine) { m.BootID = "" }},
		{"rebooted", func(_ *Engine, _ *State, m *Machine) { m.BootID = "other" }},
		{"profile", func(_ *Engine, _ *State, m *Machine) { m.Profile.Name = "other" }},
		{"digest", func(_ *Engine, _ *State, m *Machine) { m.Profile.Digest = "other" }},
		{"peers", func(_ *Engine, _ *State, m *Machine) { m.Profile.Peers = "all" }},
		{"unmanaged", func(_ *Engine, _ *State, m *Machine) { m.Managed = false }},
		{"provider", func(_ *Engine, _ *State, m *Machine) { m.Provider = "openai" }},
		{"generation", func(_ *Engine, _ *State, m *Machine) { m.Generation++ }},
		{"missing", func(_ *Engine, s *State, m *Machine) { delete(s.Machines, m.Name) }},
		{"withdrawn grant", func(e *Engine, _ *State, m *Machine) { delete(e.Policy.Workloads.Targets, m.Name) }},
		{"granted", func(e *Engine, _ *State, m *Machine) { e.Policy.Workloads.Targets[m.Name] = projectQueueGrant(m) }},
		{"adapter", func(e *Engine, _ *State, _ *Machine) { e.Policy.Workloads.Compute.SHA = hash("other") }},
		{"manual", func(e *Engine, _ *State, _ *Machine) { e.Policy.Workloads.Compute.Mode = "manual" }},
		{"unapproved", func(e *Engine, _ *State, _ *Machine) { e.Policy.Profiles = nil }},
		{"no reserve", func(e *Engine, _ *State, _ *Machine) { e.Policy.Warm = nil }},
		{"drain", func(e *Engine, _ *State, _ *Machine) {
			if e.Policy.Warm != nil {
				e.Policy.Warm.Drain = true
			}
		}},
		{"claimed", func(e *Engine, s *State, m *Machine) { addOp(e, s, m, "verify", "completed").JobID = "payer" }},
		{"own claim", func(e *Engine, s *State, m *Machine) { addOp(e, s, m, "verify", "completed").JobID = "ask" }},
		{"held", func(e *Engine, s *State, m *Machine) { addOp(e, s, m, "create", "completed").JobID = "owner" }},
		{"lease", func(_ *Engine, s *State, m *Machine) {
			s.Migrations = map[string]MigrationLease{"lease": {Machine: migrationMachine{Name: m.Name}, State: "held"}}
		}},
	}
	for _, status := range []string{"running", "uncertain", "failed", "blocked"} {
		list = append(list, reuseChange{"job " + status, func(_ *Engine, s *State, m *Machine) { addJob(s, m, "job-"+status, status) }})
	}
	for _, action := range []string{"create", "verify", "health", "drain", "destroy"} {
		for _, status := range []string{"queued", "running", "uncertain", "blocked", "completed"} {
			list = append(list, reuseChange{action + " " + status, func(e *Engine, s *State, m *Machine) { addOp(e, s, m, action, status) }})
		}
	}
	for _, phase := range []string{"reserved", "provisioning", "applying", "linking", "integrating", "verifying", "draining",
		"cleanup_pending", "blocked", "quarantined", "task_verified", "unheard-of"} {
		list = append(list, reuseChange{phase, func(_ *Engine, _ *State, m *Machine) { m.Phase = phase }})
	}
	for _, reason := range []string{"idle", "busy", "observe_unavailable", "boot_changed", "t3_stopped", "archived", "other"} {
		list = append(list, reuseChange{"degraded " + reason, func(_ *Engine, _ *State, m *Machine) { m.Phase, m.Reason = "degraded", reason }})
	}
	return list
}

// Every single change and every pair must leave admission as it was. The
// explanation reads the same checks, so it can never disagree with the gate.
func TestReuseDecisionUnchanged(t *testing.T) {
	base, baseState, names := liveReuse(t)
	delete(baseState.Machines, names[1]) // One candidate, so that the explanation speaks for it alone.
	changes := reuseChanges()
	accepted, refused := 0, 0
	for _, simulated := range []bool{false, true} {
		for _, granted := range []bool{false, true} {
			for i, first := range changes {
				for _, second := range changes[i:] {
					e, s := *base, copyOf(t, baseState)
					e.Policy = copyOf(t, base.Policy)
					e.Simulated, s.Simulated = simulated, simulated
					m := s.Machines[names[0]]
					if granted {
						e.Policy.Workloads.Targets[m.Name] = projectQueueGrant(m)
					}
					first.apply(&e, s, m)
					second.apply(&e, s, m)
					p := e.Policy.CloudPool
					p.Targets = names[:1]
					label := fmt.Sprintf("%s + %s, simulated %t, granted %t", first.name, second.name, simulated, granted)
					want := previousReusable(&e, s, p, m.Name, "ask", p.Commands[0])
					if got := e.reusableTarget(s, p, m.Name, "ask", p.Commands[0]); got != want {
						t.Fatalf("%s: got %t, want %t", label, got, want)
					}
					if live := s.Machines[m.Name]; s.jobEligible(live, p.Profile, e.now()) != previousJobEligible(s, live, p.Profile, e.now()) ||
						e.warmEligible(s, live, p.Profile, warmMember(s, live)) != previousWarmEligible(&e, s, live, p.Profile, warmMember(s, live)) ||
						live != nil && e.profileApproved(s, live) != previousProfileApproved(&e, s, live) {
						t.Fatal("admission changed", label)
					}
					r := e.reuseExclusions(s, p, "ask", p.Commands[0])
					if want && (r != nil) || !want && (r == nil || r.Candidates > 1) {
						t.Fatalf("%s: explained %+v, reusable %t", label, r, want)
					}
					if want {
						accepted++
					} else {
						refused++
					}
				}
			}
		}
	}
	if accepted == 0 || refused == 0 {
		t.Fatal("the matrix proves nothing", accepted, refused)
	}
}

func TestReuseExclusionsByReason(t *testing.T) {
	one := func(r ReuseExclusions, next string) *ReuseExclusions {
		r.Candidates, r.Recommendation = 1, next
		return &r
	}
	wait := one(ReuseExclusions{Occupied: 1}, "wait")
	renew := one(ReuseExclusions{Stale: 1}, "renew_proof")
	ask := one(ReuseExclusions{Unauthorized: 1}, "request_authorization")
	gone := one(ReuseExclusions{Cleanup: 1}, "stop")
	other := one(ReuseExclusions{Other: 1}, "stop")
	none := &ReuseExclusions{Recommendation: "stop"}
	base, baseState, names := liveReuse(t)
	changes := map[string]reuseChange{}
	for _, c := range reuseChanges() {
		changes[c.name] = c
	}
	for _, tc := range []struct {
		changes string
		want    *ReuseExclusions
	}{
		{"none", nil},
		{"job running", wait}, {"lease", wait}, {"claimed", wait}, {"verifying, verify running", wait}, {"degraded busy", wait},
		{"old", renew}, {"presence over", renew}, {"degraded idle", renew},
		{"degraded boot_changed", one(ReuseExclusions{Stale: 1}, "request_authorization")},
		{"withdrawn grant", ask}, {"rebooted", ask}, {"unapproved", ask}, {"adapter", ask},
		{"cleanup_pending", gone}, {"destroy running", gone}, {"destroy blocked", gone},
		{"held", other}, {"verify uncertain", other}, {"verifying", other}, {"quarantined", other}, {"unmanaged", other},
		// Unknown generations and other profiles are not candidates.
		{"missing", none}, {"profile", none},
		// The hardest refusal wins. A wait or a new proof must not look enough.
		{"job running, withdrawn grant", ask}, {"old, withdrawn grant", ask}, {"old, job running", wait},
		{"old, held", other}, {"job running, held", other}, {"cleanup_pending, withdrawn grant, old", gone},
	} {
		t.Run(tc.changes, func(t *testing.T) {
			e, s := *base, copyOf(t, baseState)
			e.Policy = copyOf(t, base.Policy)
			// Without a reserve, the pool names one explicit target.
			e.Policy.Warm = nil
			s.Operations = map[string]*Operation{}
			m := s.Machines[names[0]]
			p := e.Policy.CloudPool
			p.Targets = names[:1]
			e.Policy.Workloads.Targets[m.Name] = projectQueueGrant(m)
			for _, name := range strings.Split(tc.changes, ", ") {
				c, ok := changes[name]
				if !ok {
					t.Fatal("unknown change", name)
				}
				c.apply(&e, s, m)
			}
			if got := e.reuseExclusions(s, p, "ask", p.Commands[0]); !reflect.DeepEqual(got, tc.want) {
				t.Fatalf("got %+v, want %+v", got, tc.want)
			}
		})
	}
}

func TestReuseExclusionsExecutor(t *testing.T) {
	e, s, names := liveReuse(t)
	p := e.Policy.CloudPool
	explain := func(want *ReuseExclusions) {
		t.Helper()
		if got := e.reuseExclusions(s, p, "ask", p.Commands[0]); !reflect.DeepEqual(got, want) {
			t.Fatalf("got %+v, want %+v", got, want)
		}
	}
	e.Policy.Workloads.Compute.Limit = 1
	explain(nil)
	// The job runs on a machine that this pool does not name.
	outside := *s.Machines[names[0]]
	outside.Name = "outside"
	s.Machines["outside"] = &outside
	addJob(s, &outside, "other", "running")
	explain(&ReuseExclusions{Candidates: 2, ExecutorBusy: 2, Recommendation: "wait"})
	for _, name := range names {
		s.Machines[name].Observed = e.now().Add(-6 * time.Minute)
	}
	explain(&ReuseExclusions{Candidates: 2, Stale: 2, Recommendation: "wait"})
	delete(s.Jobs, "other")
	explain(&ReuseExclusions{Candidates: 2, Stale: 2, Recommendation: "renew_proof"})
	// A limit that admits nothing is a policy, not an occupied executor.
	e.Policy.Workloads.Compute.Limit = 0
	explain(&ReuseExclusions{Candidates: 2, Unauthorized: 2, Recommendation: "request_authorization"})
}

// Reserve members leave WarmCandidates when they cannot take work. They must
// still explain the refusal, unlike history and unrelated generations.
func TestReuseExclusionsReserve(t *testing.T) {
	e, s, names := liveReuse(t)
	p := e.Policy.CloudPool
	explain := func(want ReuseExclusions) {
		t.Helper()
		if got := e.reuseExclusions(s, p, "ask", p.Commands[0]); got == nil || *got != want {
			t.Fatalf("got %+v, want %+v", got, want)
		}
	}
	addJob(s, s.Machines[names[0]], "work", "running")
	work := s.Jobs["work"]
	work.Profile, work.Intent, work.ReceiptID, work.Adapter = p.Profile, cloudIntent(p.Profile, names[0], []string{firstTask}),
		hash("receipt"), e.Policy.Providers["anthropic"].SHA
	s.Jobs["work"] = work
	s.Machines[names[1]].Observed = e.now().Add(-6 * time.Minute)
	explain(ReuseExclusions{Candidates: 2, Occupied: 1, Stale: 1, Recommendation: "wait"})
	// A machine named twice by the policy is one candidate.
	p.Targets = names[:1]
	explain(ReuseExclusions{Candidates: 2, Occupied: 1, Stale: 1, Recommendation: "wait"})
	p.Targets = nil
	// Other archives, an unfinished creation and a name reused by a later
	// generation say nothing about this pool.
	archived := *s.Machines[names[1]]
	archived.Name, archived.Phase = "old-archive", "cleanup_pending"
	s.Machines[archived.Name] = &archived
	explain(ReuseExclusions{Candidates: 2, Occupied: 1, Stale: 1, Recommendation: "wait"})
	creation := warmMember(s, s.Machines[names[1]])
	creation.Status = "running"
	explain(ReuseExclusions{Candidates: 1, Occupied: 1, Recommendation: "wait"})
	creation.Status = "completed"
	s.Machines[names[1]].Generation++
	explain(ReuseExclusions{Candidates: 1, Occupied: 1, Recommendation: "wait"})
	s.Machines[names[1]].Generation--
	// A member that ended work without proof never comes back.
	addJob(s, s.Machines[names[0]], "work", "failed")
	s.Machines[names[1]].Phase = "cleanup_pending"
	explain(ReuseExclusions{Candidates: 2, Cleanup: 1, Other: 1, Recommendation: "stop"})
	e.Policy.Warm.Profile = "other"
	explain(ReuseExclusions{Recommendation: "stop"})
}

// The reserve grant also needs a recent proof of the links. Losing only that
// proof is not a missing authorization.
func TestReuseExclusionsReserveLinks(t *testing.T) {
	e, s, names := liveReuse(t)
	for _, name := range names {
		m := s.Machines[name]
		m.Profile.Peers, m.Profile.Scope = "all", "full-access"
	}
	p := e.Policy.CloudPool
	explain := func(want ReuseExclusions) {
		t.Helper()
		if got := e.reuseExclusions(s, p, "ask", p.Commands[0]); got == nil || *got != want {
			t.Fatalf("got %+v, want %+v", got, want)
		}
	}
	explain(ReuseExclusions{Candidates: 2, Unauthorized: 2, Recommendation: "request_authorization"})
	for _, name := range names {
		m := s.Machines[name]
		e.Policy.Trusted[name] = fmt.Sprintf("%d:%s", m.Generation, m.EnvironmentID)
	}
	explain(ReuseExclusions{Candidates: 2, Stale: 2, Recommendation: "request_authorization"})
	e.Policy.Mesh = e.Policy.Workloads.Compute
	explain(ReuseExclusions{Candidates: 2, Stale: 2, Recommendation: "wait"})
	// A mesh tick only refreshes links. It cannot attest to an idle
	// machine, and verify cannot be used with a mesh profile.
	for _, name := range names {
		s.Machines[name].Observed = e.now().Add(-6 * time.Minute)
	}
	stale := ReuseExclusions{Candidates: 2, Stale: 2, Recommendation: "request_authorization"}
	explain(stale)
	for _, name := range names {
		m := s.Machines[name]
		m.Phase, m.Reason, m.Observed = "degraded", "idle", e.now()
	}
	explain(stale)
	d := e.Policy.Providers["anthropic"]
	d.Path = filepath.Join(filepath.Dir(d.Path), "fleet-anthropic-cli")
	e.Policy.Providers["anthropic"] = d
	for _, name := range names {
		e.Policy.Workloads.Targets[name] = projectQueueGrant(s.Machines[name])
	}
	explain(stale)
}

func TestReuseAdviceBootChangedRequiresWakeAndFixedGrant(t *testing.T) {
	e, s, names := liveReuseProfile(t, true)
	p := e.Policy.CloudPool
	for _, name := range names {
		m := s.Machines[name]
		m.Phase, m.Reason = "degraded", "boot_changed"
		m.Profile.AutoRecover = false
	}
	assert := func(want string) {
		t.Helper()
		if got := e.reuseExclusions(s, p, "ask", p.Commands[0]); got == nil || got.Stale != 2 || got.Recommendation != want {
			t.Fatalf("got %+v, want two stale observations and %q", got, want)
		}
	}
	assert("request_authorization")
	p.WakeOnDemand = true
	assert("request_authorization")
	for _, name := range names {
		s.Machines[name].Profile.AutoRecover = true
	}
	assert("renew_proof")
	p.WakeOnDemand = false
	assert("request_authorization")

	// Project grants are bound to the old boot, even on a member of
	// the reserve with a driver that supports the fixed Git task.
	e, args, slots := projectQueueLab(t)
	s = state(t, e)
	m := s.Machines[slots[1].Name]
	m.Phase, m.Reason, m.Profile.AutoRecover = "degraded", "boot_changed", true
	if got := e.reuseExclusions(s, e.Policy.CloudPool, "ask", args); got == nil || got.Stale != 1 ||
		got.Unauthorized != 1 || got.Recommendation != "request_authorization" {
		t.Fatal(got)
	}
}

func TestReuseAdviceRequiresAnAdmissibleVerification(t *testing.T) {
	for _, reason := range []string{"cost", "transport", "adapter", "boot_cost", "boot_wake"} {
		t.Run(reason, func(t *testing.T) {
			e, s, names := liveReuseProfile(t, strings.HasPrefix(reason, "boot_"))
			p := e.Policy.CloudPool
			for _, name := range names {
				m := s.Machines[name]
				m.Observed = e.now().Add(-6 * time.Minute)
				if strings.HasPrefix(reason, "boot_") {
					m.Phase, m.Reason, m.Profile.AutoRecover = "degraded", "boot_changed", true
					p.WakeOnDemand = true
				}
			}
			advice := func(want string) {
				t.Helper()
				r := e.reuseExclusions(s, p, "ask", p.Commands[0])
				if r == nil || r.Recommendation != want {
					t.Fatalf("advice %+v, want %s", r, want)
				}
			}
			advice("renew_proof")
			d := e.Policy.Providers["anthropic"]
			switch reason {
			case "cost", "boot_cost":
				d.Cost = nil
			case "transport":
				for _, name := range names {
					s.Machines[name].Profile.Transport = "unavailable"
				}
			case "adapter":
				d.SHA = hash("changed")
				for _, name := range names {
					e.Policy.Workloads.Targets[name] = projectQueueGrant(s.Machines[name])
				}
			case "boot_wake":
				e.Policy.Warm.File = filepath.Join(t.TempDir(), "missing.yaml")
			}
			e.Policy.Providers["anthropic"] = d
			if reason == "boot_wake" {
				advice("stop")
			} else {
				advice("request_authorization")
			}
		})
	}
}

func TestReuseAdviceFollowsOnlyUncertainWarmHealth(t *testing.T) {
	e, s, names := liveReuse(t)
	p := e.Policy.CloudPool
	m := s.Machines[names[0]]
	s.Machines[names[1]].Phase = "cleanup_pending"
	o := addOp(e, s, m, "health", "uncertain")
	o.Pending = &Call{Action: "observe"}
	assert := func(want string) {
		t.Helper()
		got := e.reuseExclusions(s, p, "ask", p.Commands[0])
		if got == nil || got.Cleanup != 1 || got.Recommendation != want || e.reusableTarget(s, p, m.Name, "ask", p.Commands[0]) {
			t.Fatalf("got %+v, want %q without admitting the probe", got, want)
		}
	}
	assert("wait")
	o.Reason = "identity_mismatch"
	assert("stop")
	o.Reason, o.Generation = "", m.Generation+1
	assert("stop")
	o.Generation, o.Action = m.Generation, "verify"
	assert("stop")
	o.Action = "health"
	for range warmAttempts + 1 {
		o.Events = append(o.Events, Event{At: e.now(), Stage: o.Stage, Status: o.Status})
	}
	assert("stop")
}

func TestReuseAdviceDoesNotBuyAnUnnecessaryTurn(t *testing.T) {
	e, now := presenceLab(t)
	warmPool(e)
	*now = now.Add(46 * time.Second)
	p := e.Policy.CloudPool
	s := state(t, e)
	assert := func(want string) {
		t.Helper()
		if got := e.reuseExclusions(s, p, "ask", p.Commands[0]); got == nil || got.Stale != 2 || got.Recommendation != want {
			t.Fatalf("got %+v, want two stale observations and %q", got, want)
		}
	}
	assert("wait")
	for _, m := range s.Machines {
		m.Phase, m.Reason = "degraded", "observe_unavailable"
	}
	assert("renew_proof")
	e, s, _ = liveReuse(t)
	p = e.Policy.CloudPool
	d := e.Policy.Providers["anthropic"]
	d.Path = filepath.Join(filepath.Dir(d.Path), "fleet-anthropic-cli")
	e.Policy.Providers["anthropic"] = d
	for _, m := range s.Machines {
		// This independent executor has a grant per generation. The official
		// provider can no longer be used to renew its proof.
		e.Policy.Workloads.Targets[m.Name] = projectQueueGrant(m)
		m.Observed = e.now().Add(-6 * time.Minute)
	}
	assert("request_authorization")
}

func TestReuseAdviceDoesNotWaitForAnUnusableMember(t *testing.T) {
	e, args, slots := projectQueueLab(t)
	if _, err := e.ReuseCloud(ctx, "build", args, false, time.Time{}); err != nil {
		t.Fatal(err)
	}
	p := e.Policy.CloudPool
	s := state(t, e)
	m := s.Machines[slots[1].Name]
	assert := func(want ReuseExclusions) {
		t.Helper()
		if got := e.reuseExclusions(s, p, "ask", args); got == nil || *got != want {
			t.Fatalf("got %+v, want %+v", got, want)
		}
	}
	closed := ReuseExclusions{Candidates: 2, Unauthorized: 1, Other: 1, Recommendation: "request_authorization"}
	assert(closed)
	j := s.Jobs["build"]
	j.Status, j.Reason = "uncertain", "unconfirmed_job"
	s.Jobs["build"] = j
	assert(closed)
	j.Reason = "submission_pending"
	s.Jobs["build"] = j
	assert(ReuseExclusions{Candidates: 2, Unauthorized: 1, Occupied: 1, Recommendation: "wait"})
	s.Migrations = map[string]MigrationLease{"move": {Machine: migrationMachine{Name: m.Name}, State: "held"}}
	assert(closed)
	s.Migrations = nil
	m.Profile.Digest = hash("obsolete")
	assert(closed)
	e.Now = func() time.Time { return j.Updated.Add(48 * time.Hour) }
	m.Profile.Digest = slots[1].Profile.Digest
	assert(ReuseExclusions{Candidates: 2, Other: 2, Recommendation: "stop"})
}

func TestReuseExclusionsProjectGrant(t *testing.T) {
	e, args, slots := projectQueueLab(t)
	preview := func() Plan {
		t.Helper()
		v, err := e.ReuseCloud(ctx, "ask", args, true, time.Time{})
		if err != nil {
			t.Fatal(err)
		}
		return v.(Plan)
	}
	if p := preview(); p.Name != slots[1].Name || p.Reuse != nil {
		t.Fatal("explained a ready target", p)
	}
	delete(e.Policy.Workloads.Targets, slots[1].Name)
	if p := preview(); p.Reuse == nil || *p.Reuse != (ReuseExclusions{Candidates: 2, Unauthorized: 2, Recommendation: "request_authorization"}) {
		t.Fatalf("%+v", p.Reuse)
	}
}

// The plan carries counts only, changes nothing and leaves every other answer
// as it was: the refusal, the real run, dedicated tasks and other plans.
func TestReuseExclusionsPlan(t *testing.T) {
	e, clock := warmLab(t)
	fill(t, e)
	warmPool(e)
	args := []string{firstTask}
	names := e.WarmCandidates(state(t, e))
	e.Invoke = func(_ context.Context, c Call) Reply {
		t.Errorf("unexpected provider action %s", c.Action)
		return Reply{}
	}
	*clock = clock.Add(6 * time.Minute)
	before, err := os.ReadFile(e.Path)
	if err != nil {
		t.Fatal(err)
	}
	expectNoReuse(t, e, "ask", args, "ready_capacity_required")
	v, err := e.ReuseCloud(ctx, "ask", args, true, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	raw, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	var got struct {
		Reuse json.RawMessage `json:"reuseExclusions"`
	}
	if json.Unmarshal(raw, &got) != nil || string(got.Reuse) != `{"candidates":2,"staleObservation":2,"recommendation":"renew_proof"}` {
		t.Fatal(string(raw))
	}
	for _, name := range names {
		m := state(t, e).Machines[name]
		for _, private := range []string{m.Name, m.ExternalID, m.EnvironmentID, m.BootID} {
			if private == "" || strings.Contains(string(raw), private) {
				t.Fatal("identity in the plan", string(raw))
			}
		}
	}
	if after, err := os.ReadFile(e.Path); err != nil || string(after) != string(before) {
		t.Fatal("preview wrote state", err)
	}
	// A plan that may verify or create has its own obstacles.
	if v, err := e.CloudRun(ctx, "ask", args, true, time.Time{}); err != nil || v.(Plan).Reuse != nil {
		t.Fatal(v, err)
	}
	// The same request keeps its receipt once it is admitted.
	*clock = clock.Add(-6 * time.Minute)
	if _, err := e.ReuseCloud(ctx, "ask", args, false, time.Time{}); err != nil {
		t.Fatal(err)
	}
	if v, err := e.ReuseCloud(ctx, "ask", args, true, time.Time{}); err != nil || v.(JobReply).ID != "ask" {
		t.Fatal(v, err)
	}

	turn, _ := turnLab(t)
	if v, err := turn.ReuseCloud(ctx, "turn", turnArgs, true, time.Time{}); err != nil || v.(Plan).Reuse != nil {
		t.Fatal("explained a task that never reuses a server", v, err)
	}
	pinned := lab(t)
	bun := []string{"bun", "test"}
	pinned.Policy.CloudPool = &CloudPool{Profile: "default", Provision: "anthropic", Commands: [][]string{bun}, BunProjectSHA256: hash("project")}
	if v, err := pinned.ReuseCloud(ctx, "bun", bun, true, time.Time{}); err != nil || v.(Plan).Reuse != nil {
		t.Fatal("explained a dedicated project", v, err)
	}
}

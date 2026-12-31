package control

import (
	"context"
	"errors"
	"path/filepath"
	"slices"
	"strings"
	"time"
)

// CloudPool is opt-in. The native "cloud" pool must also exist and be empty.
// Existing targets require their own grants and are never retired by this path.
type CloudPool struct {
	// RevisionCheck approves one more finite task for the Ardia terminal. It
	// never widens Commands and has no effect with another driver.
	RevisionCheck *RevisionCheck `json:"revisionCheck,omitempty"`

	ResumeProvisioned bool       `json:"resumeProvisioned,omitempty"`
	VerifyOnDemand    bool       `json:"verifyOnDemand,omitempty"`
	WakeOnDemand      bool       `json:"wakeOnDemand,omitempty"`
	UseWarm           bool       `json:"useWarm,omitempty"`
	UseWarmProjects   bool       `json:"useWarmProjects,omitempty"`
	BunProjectSHA256  string     `json:"bunProjectSha256,omitempty"`
	Profile           string     `json:"profile"`
	File              string     `json:"file,omitempty"`
	Targets           []string   `json:"targets,omitempty"`
	Commands          [][]string `json:"commands"`
	Provision         string     `json:"provision,omitempty"`
}

const firstTask = "git-roundtrip-v1"

func (p *CloudPool) valid() bool {
	if p == nil {
		return true
	}
	if !nameRE.MatchString(p.Profile) || len(p.Commands) == 0 || len(p.Commands) > 128 ||
		p.File != "" && (!filepath.IsAbs(p.File) || filepath.Clean(p.File) != p.File) ||
		p.Provision != "" && p.Provision != "anthropic" && p.Provision != "openai" || p.Provision == "" && len(p.Targets) == 0 && !p.UseWarm && !p.UseWarmProjects {
		return false
	}
	// The project lane never provisions, wakes or bypasses reserve admission.
	if p.UseWarmProjects && (p.UseWarm || p.Provision != "" || len(p.Targets) != 0) {
		return false
	}
	if p.WakeOnDemand && !p.VerifyOnDemand || p.VerifyOnDemand && !p.UseWarm || p.UseWarm && (p.turn() || !p.allows([]string{firstTask})) {
		return false
	}
	if p.ResumeProvisioned && (p.Provision != "anthropic" || !p.allows([]string{firstTask}) && p.BunProjectSHA256 == "") {
		return false
	}
	if p.RevisionCheck != nil && (!p.turn() || !p.RevisionCheck.valid()) {
		return false
	}
	// A turn has no executor to reuse and holds a single fixed task.
	if p.turn() && (len(p.Targets) > 0 || len(p.Commands) != 1 || !slices.Equal(p.Commands[0], []string{firstTask})) {
		return false
	}
	for i, n := range p.Targets {
		if !nameRE.MatchString(n) || slices.Contains(p.Targets[:i], n) {
			return false
		}
	}
	if p.BunProjectSHA256 != "" && (p.Provision != "anthropic" || !journalHash.MatchString(p.BunProjectSHA256) || !p.allows([]string{"bun", "test"})) {
		return false
	}
	for _, args := range p.Commands {
		// Only the coordinator may attach a project pin to the internal task.
		if len(args) >= 3 && args[0] == "bun" && args[1] == "test" && strings.HasPrefix(args[2], "sha256:") {
			return false
		}
		if validateJob("compute", p.Profile, "", "check", args) != nil || p.UseWarmProjects && !projectCommand(args) {
			return false
		}
	}
	return true
}

// Both preview and admission must intersect current readiness with the
// operator's per-generation grants. No project inherits the fixed Git grant.
func (e *Engine) poolTargets(s *State, p *CloudPool, args []string) []string {
	if p.UseWarmProjects {
		var names []string
		for _, name := range e.WarmCandidates(s) {
			if e.projectGranted(s.Machines[name]) {
				names = append(names, name)
			}
		}
		return names
	}
	if p.UseWarm && slices.Equal(args, []string{firstTask}) {
		return append(slices.Clone(p.Targets), e.WarmCandidates(s)...)
	}
	return p.Targets
}

func (e *Engine) projectGranted(m *Machine) bool {
	return e.Policy.Workloads.granted(Job{Mode: "compute", JobReply: JobReply{JobIdentity: jobIdentity(m, "")}})
}

func (p *CloudPool) allows(argv []string) bool {
	return slices.ContainsFunc(p.commands(), func(v []string) bool { return slices.Equal(v, argv) })
}

// Doctor and run share this read-only preview. Admission under the writer
// lock rechecks both the selected generation and the executor's limit.
func (e *Engine) reusableTarget(s *State, p *CloudPool, name, id string, args []string) bool {
	for _, check := range e.reuseChecks(s, p, s.Machines[name], id, args) {
		if check() != notRefused {
			return false
		}
	}
	return true
}

// Bind the project revision before looking up either a creation or a receipt.
// Unpinned commands retain the existing target-only path in live mode.
func (p *CloudPool) task(args []string) (argv []string, fixed, dedicated bool) {
	if p.BunProjectSHA256 != "" && slices.Equal(args, []string{"bun", "test"}) {
		return []string{"bun", "test", "sha256:" + p.BunProjectSHA256}, true, true
	}
	if p.RevisionCheck != nil && slices.Equal(args, p.RevisionCheck.command()) {
		return p.RevisionCheck.bound(), true, false
	}
	return args, slices.Equal(args, []string{firstTask}), false
}

func (p *CloudPool) approves(j Job) bool {
	for _, args := range p.commands() {
		if argv, fixed, _ := p.task(args); fixed && j.Intent == cloudIntent(p.Profile, j.Name, argv) {
			return true
		}
	}
	return false
}

func cloudIntent(profile, name string, argv []string) string {
	return hash([]any{"cloud-v1", profile, name, argv})
}

func cloudBinding(intent string) string { return hash([]string{"dedicated-cloud-v1", intent}) }

// A turn that ended without proof still owns the task it created.
func cloudOwner(s *State, j Job) bool {
	op := s.Operations[provisionID(j.ID)]
	return op != nil && op.Action == "create" && (op.Provider == "anthropic" && op.Status == "completed" ||
		turnOperation(op) && (op.Status == "completed" || op.Status == "failed")) &&
		op.JobID == j.ID && op.JobIntent == cloudBinding(j.Intent) && op.Generation == j.Generation &&
		op.Name == j.Name && j.Name == DefaultName("cloud", j.ID) && j.Profile == op.Resolved.Name && j.Mode == "compute"
}

func (e *Engine) fixedCloudDriver() bool {
	d, provider := e.Policy.Workloads.Compute, e.Policy.Providers["anthropic"]
	return d.Mode == "automatic" && d.Limit > 0 && slices.Contains(d.Supports, "receipt-v1") &&
		d.Path == provider.Path && d.SHA == provider.SHA && provider.Mode == "automatic" && pinned(d)
}

// This narrow grant binds one fixed task to its own completed creation and
// current identity. No wildcard target or lasting policy change is needed.
func (e *Engine) cloudAllowed(s *State, j Job) bool {
	p := e.Policy.CloudPool
	if p == nil || p.Provision != "anthropic" || p.Profile != j.Profile || !p.approves(j) || !cloudOwner(s, j) || !e.fixedCloudDriver() ||
		j.Adapter != e.Policy.Workloads.Compute.SHA {
		return false
	}
	m := s.Machines[j.Name]
	return m != nil && m.Managed && m.Provider == "anthropic" && m.Generation == j.Generation &&
		m.EnvironmentID == j.Environment && m.ExternalID == j.External && m.BootID == j.Boot &&
		m.Profile.Digest == s.Operations[provisionID(j.ID)].Resolved.Digest && e.profileApproved(s, m)
}

type CloudResult struct {
	Job     JobReply         `json:"job"`
	Check   *RevisionReceipt `json:"revisionCheck,omitempty"`
	Cleanup *Operation       `json:"cleanup,omitempty"`
}

func (e *Engine) retireCloud(ctx context.Context, s *State, j Job) (*Operation, error) {
	if j.active() || !cloudOwner(s, j) {
		return nil, nil
	}
	key := "release-" + hash(j.ID)
	if op := s.Operations[key]; op != nil {
		if op.Action != "destroy" || op.Name != j.Name || op.Generation != j.Generation {
			return nil, ErrConflict
		}
		return op, nil
	}
	provider, allowed := "anthropic", e.cloudAllowed
	if turnOperation(s.Operations[provisionID(j.ID)]) {
		provider, allowed = "openai", e.turnAllowed
	}
	m := s.Machines[j.Name]
	if m == nil || m.Generation != j.Generation || !m.Managed || m.Provider != provider ||
		m.BootID != j.Boot || m.ExternalID != j.External || m.EnvironmentID != j.Environment {
		return nil, ErrConflict
	}
	if !e.Simulated && !allowed(s, j) {
		return nil, ErrPolicy
	}
	req := Request{ID: key, Action: "destroy", Name: m.Name, Generation: m.Generation}
	if provider == "openai" {
		src := s.Operations[provisionID(j.ID)]
		req.ArdiaPolicy, req.Task = src.ArdiaPolicy, src.Task
	}
	return e.Submit(ctx, req, false)
}

func (e *Engine) cloudFinish(ctx context.Context, j JobReply, until time.Time) (any, error) {
	var err error
	if j.Status == "running" && !until.IsZero() {
		j, err = e.WaitJob(ctx, j, until)
		if err != nil {
			return nil, err
		}
	}
	if j.Status == "running" || j.Status == "uncertain" {
		return j, nil
	}
	s, err := e.Read()
	if err != nil {
		return nil, err
	}
	entry, ok := s.Jobs[j.ID]
	if !ok || entry.JobIdentity != j.JobIdentity {
		return nil, ErrConflict
	}
	if !cloudOwner(s, entry) {
		return j, nil
	}
	if e.livePolicy {
		current, err := Home(false)
		if err != nil || current.Path != e.Path || current.remoteManager() || !sameReplicaConfig(e, current) {
			return nil, ErrPolicy
		}
		e = current
	}
	op, err := e.retireCloud(ctx, s, entry)
	if err != nil {
		return nil, err
	}
	if !until.IsZero() && e.ardiaRetirement(op) {
		op, err = e.waitArchive(ctx, op, until)
		if err != nil {
			return nil, err
		}
	}
	return CloudResult{Job: j, Check: entry.Check, Cleanup: op}, nil
}

// cloudCurrent reloads the live policy before a new effect. The pool that
// admitted the request must still be the approved one.
func (e *Engine) cloudCurrent(p *CloudPool) (*Engine, error) {
	if !e.livePolicy {
		return e, nil
	}
	current, err := Home(false)
	if err != nil || current.Path != e.Path || current.remoteManager() || !sameReplicaConfig(e, current) ||
		hash(current.Policy.CloudPool) != hash(p) {
		return nil, ErrPolicy
	}
	return current, nil
}

// CloudRun chooses only explicitly listed, approved managed targets. No
// fallback is attempted after a dispatch or an ambiguous provider response.
func (e *Engine) CloudRun(ctx context.Context, id string, args []string, dry bool, until time.Time) (any, error) {
	return e.cloudRun(ctx, id, args, dry, until, false, nil)
}

// ReuseCloud bounds the authority of this request, including when a preview
// goes stale. It cannot reserve new capacity or refresh an expired observation.
func (e *Engine) ReuseCloud(ctx context.Context, id string, args []string, dry bool, until time.Time) (any, error) {
	return e.cloudRun(ctx, id, args, dry, until, true, nil)
}

// A diagnostic can reuse the state it has just read for every approved
// command. No execution can ever use this snapshot to admit work.
func (e *Engine) cloudRun(ctx context.Context, id string, args []string, dry bool, until time.Time, reuseOnly bool, snapshot *State) (any, error) {
	if snapshot != nil && !dry {
		return nil, ErrPolicy
	}
	p := e.Policy.CloudPool
	if e.Simulated && p == nil {
		p = &CloudPool{Profile: "default", Provision: "anthropic", Commands: [][]string{args}}
	}
	if p == nil || !p.valid() || !p.allows(args) {
		return nil, ErrPolicy
	}
	if err := validateJob("compute", p.Profile, "", id, args); err != nil {
		return nil, err
	}
	s := snapshot
	var err error
	if s == nil {
		s, err = e.Read()
		if err != nil {
			return nil, err
		}
	}
	args, fixed, dedicated := p.task(args)
	key := provisionID(id)
	previous := s.Operations[key]
	if reuseOnly && (previous != nil || s.Jobs[id].Queue != nil) {
		return nil, ErrConflict
	}
	if old, ok := s.Jobs[id]; ok {
		if old.Intent != cloudIntent(p.Profile, old.Name, args) {
			return nil, ErrConflict
		}
		if dry {
			return old.JobReply, nil
		}
		j, err := e.QueryJob(ctx, "status", id)
		if err != nil {
			return nil, err
		}
		return e.cloudFinish(ctx, j, until)
	}
	// A withdrawn grant is not a capacity miss. Do not select another
	// target, verify a machine or provision a replacement under stale rules.
	if previous == nil && !e.admissionPolicyCurrent(s) {
		return nil, ErrPolicy
	}
	if previous == nil && !p.turn() && e.unconfirmedTurnDriver(e.Policy.Workloads.Compute) {
		return Plan{Request: Request{ID: id, Action: "run", Profile: p.Profile}, Obstacles: []string{providerTurnUnconfirmed}}, nil
	}
	if previous == nil && !dedicated {
		// Explicit targets and warm projects have the same requirements for
		// pinning and collecting results, including during a dry run.
		if _, err := e.projectSource("compute", args); err != nil {
			return nil, err
		}
		for _, name := range e.poolTargets(s, p, args) {
			if !e.reusableTarget(s, p, name, id, args) {
				continue
			}
			if reuseOnly && e.executorFull(s, "compute") {
				break
			}
			if dry {
				m := s.Machines[name]
				plan := Plan{
					Request:  Request{ID: id, Action: "run", Name: name, Provider: m.Provider, Generation: m.Generation},
					Resolved: m.Profile, Steps: []string{"compute"},
					CostKnown: true, CostBasis: "additional_reservation",
				}
				return e.computePlan(s, plan), nil
			}
			current, err := e.cloudCurrent(p)
			if err != nil {
				return nil, err
			}
			// The preview is not a reservation. Select and bind the actual
			// target under the writer lock, before any submission.
			job, err := current.runJob(ctx, "compute", p.Profile, "", id, args, true)
			if err != nil {
				return nil, err
			}
			return e.cloudFinish(ctx, job, until)
		}
	}
	if reuseOnly {
		if dry {
			plan := Plan{Request: Request{ID: id, Action: "run", Profile: p.Profile},
				Obstacles: []string{"ready_capacity_required"}}
			switch {
			case p.turn():
				plan.Obstacles = []string{"turn_scoped"}
			case dedicated:
				plan.Obstacles = []string{"dedicated_required"}
			default:
				plan.Reuse = e.reuseExclusions(s, p, id, args)
			}
			return plan, nil
		}
		return nil, ErrBusy
	}
	if previous != nil && previous.Action == "verify" {
		return e.followWarmCheck(ctx, p, id, args, previous, dry, until)
	}
	if previous == nil && p.VerifyOnDemand && fixed && !dedicated {
		if req, ok := e.warmCheck(s, id); ok {
			plan, err := e.plan(s, req)
			if err != nil {
				return nil, err
			}
			plan.Warnings = append(plan.Warnings, "verification_consumes_turn")
			if req.WakePolicy != "" {
				plan.Warnings = append(plan.Warnings, "wake_consumes_turn", "recovery_may_consume_turn")
			}
			if dry {
				return e.computePlan(s, plan), nil
			}
			if len(plan.Obstacles) > 0 {
				return plan, nil
			}
			current, err := e.cloudCurrent(p)
			if err != nil {
				return nil, err
			}
			op, err := current.submitWith(ctx, req, submission{workload: "compute"})
			if err != nil {
				return nil, err
			}
			return current.followWarmCheck(ctx, p, id, args, op, false, until)
		}
	}
	if p.Provision == "" {
		return nil, ErrBusy
	}
	if !e.Simulated && (!fixed || !p.turn() && !e.fixedCloudDriver()) {
		// A target-only command cannot turn a temporary lack of capacity
		// into a dedicated creation. Distinguish that case from a bad grant.
		if !fixed && len(p.Targets) > 0 {
			if r := e.reuseExclusions(s, p, id, args); r != nil && r.Occupied > 0 {
				if !dry {
					return nil, ErrBusy
				}
				return Plan{Request: Request{ID: id, Action: "run", Profile: p.Profile}, Reuse: r,
					Obstacles: []string{"ready_capacity_required", "dedicated_not_approved"}}, nil
			}
		}
		return nil, ErrPolicy
	}
	name := DefaultName("cloud", id)
	binding := cloudBinding(cloudIntent(p.Profile, name, args))
	req := Request{Action: "create", ID: key, Name: name, Provider: p.Provision, Profile: p.Profile, File: p.File, JobID: id, JobIntent: binding}
	if p.turn() {
		req.ArdiaPolicy, req.Task = e.ownerPolicy(), p.revision(args)
	}
	if p.ResumeProvisioned && fixed {
		req.DispatchPolicy = e.dispatchPolicy()
	}
	if previous != nil {
		if previous.ArdiaPolicy != req.ArdiaPolicy {
			return dispatchBlocked(previous, "ardia_policy_changed"), nil
		}
		if previous.JobIntent != binding || previous.Name != name || previous.JobID != id || previous.Provider != p.Provision {
			return nil, ErrConflict
		}
		if previous.DispatchPolicy != "" && previous.DispatchPolicy != req.DispatchPolicy {
			return dispatchBlocked(previous, "dispatch_withdrawn"), nil
		}
		if dry {
			return previous, nil
		}
	} else {
		var plan Plan
		if snapshot == nil {
			plan, err = e.ProvisionPreview(req)
		} else {
			plan, err = e.plan(snapshot, req)
			if err == nil {
				plan = e.amend(plan)
			}
		}
		if err != nil {
			return nil, err
		}
		if dedicated {
			plan.BunProjectSHA256 = p.BunProjectSHA256
			if plan.Resolved.Tools["bun"] != "required" {
				plan.Obstacles = append(plan.Obstacles, "bun_required")
			}
		}
		if p.turn() {
			for _, why := range e.turnObstacles(plan.Resolved) {
				if !slices.Contains(plan.Obstacles, why) {
					plan.Obstacles = append(plan.Obstacles, why)
				}
			}
			plan.Warnings = append(plan.Warnings, "task_turn_scoped")
			// A single Codex task cannot queue behind an unreleased generation.
			// Keep the warning for old clients and the live ErrBusy contract.
			if dry && slices.Contains(plan.Warnings, "capacity_queue") && !slices.Contains(plan.Obstacles, "capacity") {
				plan.Obstacles = append(plan.Obstacles, "capacity")
			}
		} else if plan.Resolved.Server != "required" {
			plan.Obstacles = append(plan.Obstacles, "server_required")
		}
		if dry && !p.turn() {
			return e.computePlan(s, plan), nil
		}
		if dry || len(plan.Obstacles) > 0 {
			return plan, nil
		}
		if slices.Contains(plan.Warnings, "capacity_queue") {
			return nil, ErrBusy
		}
		var opts submission
		if !p.turn() {
			opts.workload = "compute"
		}
		previous, err = e.submitWith(ctx, req, opts)
		if err != nil {
			return nil, err
		}
	}
	for previous.Status == "queued" || previous.Status == "running" || turnWaiting(previous) || ardiaWaiting(previous) {
		if ardiaWaiting(previous) {
			if !e.inspectable(previous) || !waitForTurn(ctx, until) {
				return previous, nil
			}
			if e, err = e.cloudCurrent(p); err != nil {
				return nil, err
			}
			last := previous
			previous, err = e.followArdia(ctx, last)
			if err == nil && ardiaWaiting(previous) && len(previous.Events) == len(last.Events) {
				return previous, nil // evidence or approval unavailable
			}
		} else if turnWaiting(previous) {
			if !waitForTurn(ctx, until) {
				return previous, nil
			}
			if e, err = e.cloudCurrent(p); err != nil {
				return nil, err
			}
			previous, err = e.Resume(ctx, key)
		} else {
			if !waitForJobPoll(ctx, until) {
				return previous, nil
			}
			previous, err = e.Get(key)
		}
		if err != nil {
			return nil, err
		}
	}
	if previous.Status != "completed" && !(p.turn() && previous.Status == "failed") {
		return previous, nil
	}
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	if e, err = e.cloudCurrent(p); err != nil {
		return nil, err
	}
	if p.turn() {
		return e.turnFinish(ctx, previous, until)
	}
	if previous.DispatchPolicy != "" {
		if previous.DispatchPolicy != e.dispatchPolicy() {
			return dispatchBlocked(previous, "dispatch_withdrawn"), nil
		}
		fresh, err := e.Read()
		if err != nil {
			return nil, err
		}
		if m := fresh.Machines[name]; m != nil && m.Generation == previous.Generation && e.now().Sub(m.Observed) > 5*time.Minute {
			return dispatchBlocked(previous, "observation_expired"), nil
		}
	}
	job, err := e.runJob(ctx, "compute", p.Profile, name, id, args, true)
	if err != nil {
		return nil, err
	}
	return e.cloudFinish(ctx, job, until)
}

// A dry run diagnoses the same executor limit enforced in the admission
// transaction. OpenAI turns never occupy a separate compute executor.
func (e *Engine) computePlan(s *State, plan Plan) Plan {
	if e.executorFull(s, "compute") {
		plan.Obstacles = append(plan.Obstacles, "compute_full")
	}
	return plan
}

// A client may die after the receipt but before requesting release. Only
// completed, dedicated cloud jobs are eligible. Never reuse their names.
func (e *Engine) reapCloud(ctx context.Context, s *State) error {
	if !e.Simulated && e.Policy.CloudPool == nil {
		return nil
	}
	for _, j := range s.Jobs {
		if j.active() || !cloudOwner(s, j) || s.Operations["release-"+hash(j.ID)] != nil {
			continue
		}
		m := s.Machines[j.Name]
		if m == nil || m.Generation != j.Generation || s.busy(j.Name) {
			continue
		}
		if _, err := e.retireCloud(ctx, s, j); err != nil && !errors.Is(err, ErrBusy) && !errors.Is(err, ErrPolicy) && !errors.Is(err, ErrConflict) {
			return err
		}
	}
	return nil
}

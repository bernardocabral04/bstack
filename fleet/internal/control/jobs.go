package control

import (
	"bytes"
	"context"
	"encoding/json"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"time"
	"unicode/utf8"
)

// A workload grant is separate from T3 mesh trust. It reserves a dedicated
// executor for Fleet jobs and never follows a recycled name or a reboot.
type Workloads struct {
	MigrationTargets map[string]string     `json:"migrationTargets,omitempty"`
	Recovery         *ReceiptRecovery      `json:"receiptRecovery,omitempty"`
	Authority        *Authority            `json:"authority,omitempty"`
	Compute          Driver                `json:"compute"`
	Thread           Driver                `json:"thread"`
	Targets          map[string]WorkTarget `json:"targets"`
}
type WorkTarget struct {
	Generation  int      `json:"generation"`
	Environment string   `json:"environmentId"`
	External    string   `json:"externalId"`
	Boot        string   `json:"bootId"`
	Modes       []string `json:"modes"`
}
type JobIdentity struct {
	Version     int    `json:"version"`
	ID          string `json:"requestId"`
	Name        string `json:"name"`
	Generation  int    `json:"generation"`
	Environment string `json:"environmentId"`
	External    string `json:"externalId"`
	Boot        string `json:"bootId"`
	// Binds a lookup to this admission even if a different manager reused
	// the same user-supplied request ID on the executor.
	ReceiptID string `json:"receiptId,omitempty"`
}
type JobReply struct {
	Result *ProjectResult `json:"result,omitempty"`
	JobIdentity
	Status   string `json:"status"`
	Reason   string `json:"reason,omitempty"`
	ExitCode *int   `json:"exitCode,omitempty"`
	Logs     string `json:"logs,omitempty"`
	ThreadID string `json:"threadId,omitempty"`
}
type Job struct {
	Queue *WarmTicket `json:"queue,omitempty"`
	// Only the process that reserved this job can submit it. The short
	// presence deadline limits that first call, never a later receipt lookup.
	dispatchUntil *time.Time
	ProjectSource string `json:"projectSource,omitempty"`
	ProjectClosed string `json:"projectClosed,omitempty"`
	Authority     string `json:"authority,omitempty"`
	JobReply
	Mode         string    `json:"mode"`
	Profile      string    `json:"profile"`
	Intent       string    `json:"intent"`
	Adapter      string    `json:"adapter"`
	Updated      time.Time `json:"updatedAt"`
	CheckedEpoch uint64    `json:"checkedEpoch,omitempty"`
}
type jobRequest struct {
	JobIdentity
	Action string   `json:"action"`
	Args   []string `json:"argv,omitempty"`
}

func (s State) schemaVersion() int {
	// A queued request must survive rewrites by another coordinator.
	queued := false
	for _, j := range s.Jobs {
		if j.Queue != nil {
			if len(j.Queue.ProjectGrants) > 0 {
				return 16
			}
			queued = true
		}
	}
	if queued {
		return 15
	}
	// Older writers must not erase a reviewed provider statement.
	for _, o := range s.Operations {
		if o != nil && o.Retirement != nil && (o.Retirement.Bill != nil || o.Retirement.Release != nil) {
			return 14
		}
	}
	if len(s.Diagnostics) != 0 {
		return 13
	}
	// Older writers must not erase a lease or the client's dispatch grant.
	protected := len(s.Migrations) != 0
	for _, j := range s.Jobs {
		if j.ProjectSource != "" || j.ProjectClosed != "" {
			if s.Mirror != nil {
				return 12
			}
			return 11
		}
	}
	for _, op := range s.Operations {
		if op != nil && op.DispatchPolicy != "" {
			protected = true
			break
		}
	}
	if protected {
		if s.Mirror != nil {
			return 10
		}
		return 9
	}
	v := 1
	if s.Mirror != nil {
		v++
	}
	if len(s.Jobs) != 0 {
		v += 2
		// Older readers discard the receipt binding during a rewrite.
		for _, j := range s.Jobs {
			if j.Authority != "" {
				if s.Mirror != nil {
					return 8
				}
				return 7
			}
			if j.ReceiptID != "" && v < 5 {
				v += 2
			}
		}
	}
	return v
}
func (s State) validJobs() bool {
	active := map[string]bool{}
	orders := map[uint64]bool{}
	for id, j := range s.Jobs {
		if j.Queue != nil {
			if !j.validWaiting() || j.ID != id || !idRE.MatchString(id) || orders[j.Queue.Order] || len(orders) >= warmQueueLimit || s.Operations[provisionID(id)] != nil {
				return false
			}
			orders[j.Queue.Order] = true
			continue
		}
		if j.Result != nil || j.ProjectSource != "" && (j.ReceiptID == "" || !journalHash.MatchString(j.ProjectSource)) ||
			j.ProjectClosed != "" && (j.active() || j.ProjectSource == "" || !journalHash.MatchString(j.ProjectClosed)) {
			return false
		}
		if j.Authority != "" && (!journalHash.MatchString(j.Authority) || j.ReceiptID == "") {
			return false
		}
		if j.ReceiptID != "" && (j.Mode != "compute" || !journalHash.MatchString(j.ReceiptID)) ||
			j.CheckedEpoch != 0 && (j.ReceiptID == "" || j.CheckedEpoch > s.Leadership.Epoch) {
			return false
		}
		if id != j.ID || j.Version != 1 || !idRE.MatchString(id) || !journalHash.MatchString(j.Intent) || j.Logs != "" || (j.Mode != "compute" && j.Mode != "thread") || !slices.Contains([]string{"running", "uncertain", "succeeded", "failed", "blocked"}, j.Status) {
			return false
		}
		if j.active() {
			m := s.Machines[j.Name]
			if active[j.Name] || m == nil || m.Generation != j.Generation || m.BootID != j.Boot || m.EnvironmentID != j.Environment || m.ExternalID != j.External {
				return false
			}
			active[j.Name] = true
		}
	}
	return true
}
func (j Job) active() bool { return j.Status == "running" || j.Status == "uncertain" }
func (s *State) busy(name string) bool {
	for _, move := range s.Migrations {
		if move.Machine.Name == name && move.active() {
			return true
		}
	}
	for _, j := range s.Jobs {
		if j.Name == name && j.active() {
			return true
		}
	}
	return false
}
func (s *State) jobEligible(m *Machine, profile string, now time.Time) bool {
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

// Explicit workload grants and migrations also select by machine name.
// Check the short probe on acquisition, never when following existing work.
func (e *Engine) jobEligible(s *State, m *Machine, profile string) bool {
	now := e.now()
	return s.jobEligible(m, profile, now) && (e.warmProof(m, now) || warmMember(s, m) == nil)
}

func (s *State) heldForAnotherJob(m *Machine, id string) bool {
	for _, op := range s.Operations {
		if op.Action != "verify" && op.JobID != "" && op.Name == m.Name && op.Generation == m.Generation && op.Status == "completed" && op.JobID != id {
			// A dedicated cloud generation stays reserved through retirement,
			// even after its receipt has freed the normal execution slot.
			if owner, sent := s.Jobs[op.JobID]; !sent || cloudOwner(s, owner) {
				return true
			}
		}
	}
	return false
}

func (w Workloads) valid() bool {
	seen := map[string]bool{}
	for name, identity := range w.MigrationTargets {
		if !journalHash.MatchString(identity) || seen[identity] || !slices.Contains(w.Targets[name].Modes, "thread") {
			return false
		}
		seen[identity] = true
	}
	if r := w.Recovery; r != nil && (!r.valid() || w.Authority != nil || w.Compute.Path != "" || w.Compute.SHA != "" || w.Compute.Mode != "" || w.Compute.Limit != 0) {
		return false
	}
	if a := w.Authority; a != nil && (!filepath.IsAbs(a.Path) || !journalHash.MatchString(a.SHA) || !slices.Contains(w.Compute.Supports, "receipt-v1")) {
		return false
	}
	for name, target := range w.Targets {
		if !nameRE.MatchString(name) || target.Generation < 1 || !idRE.MatchString(target.External) || !idRE.MatchString(target.Environment) || !idRE.MatchString(target.Boot) || len(target.Modes) == 0 || len(target.Modes) > 2 {
			return false
		}
		for i, mode := range target.Modes {
			if mode != "compute" && mode != "thread" || slices.Contains(target.Modes[:i], mode) {
				return false
			}
		}
	}
	for _, d := range []Driver{w.Compute, w.Thread} {
		if d.Path == "" && d.SHA == "" && d.Mode == "" && d.Limit == 0 {
			continue
		}
		if d.Mode != "automatic" || d.Limit < 1 || d.Limit > 1000 || !filepath.IsAbs(d.Path) || !journalHash.MatchString(d.SHA) {
			return false
		}
	}
	return true
}

func (e *Engine) jobDriver(mode string) Driver {
	if mode == "thread" {
		return e.Policy.Workloads.Thread
	}
	return e.Policy.Workloads.Compute
}
func (e *Engine) jobAllowed(j Job) bool {
	if e.Simulated {
		return true
	}
	d := e.jobDriver(j.Mode)
	return e.Policy.Workloads.granted(j) && d.Mode == "automatic" && d.SHA == j.Adapter && pinned(d)
}
func (w Workloads) granted(j Job) bool {
	t, ok := w.Targets[j.Name]
	return ok && t.Generation == j.Generation && t.Environment == j.Environment && t.External == j.External && t.Boot == j.Boot &&
		slices.Contains(t.Modes, j.Mode)
}

func validateJob(mode, profile, name, id string, args []string) error {
	if !idRE.MatchString(id) || !nameRE.MatchString(profile) || name != "" && !nameRE.MatchString(name) || mode != "compute" && mode != "thread" || len(args) == 0 || len(args) > 256 || args[0] == "" || mode == "thread" && (len(args) != 1 || strings.TrimSpace(args[0]) == "") {
		return ErrInput
	}
	size := 0
	for _, arg := range args {
		size += len(arg)
		if mode == "compute" && len(arg) > 4096 || size > 65536 || !utf8.ValidString(arg) || strings.ContainsRune(arg, 0) {
			return ErrInput
		}
	}
	// Leave room for identity fields under the smallest adapter request limit.
	raw, err := json.Marshal(args)
	if err != nil || len(raw) > 126<<10 {
		return ErrInput
	}
	return nil
}

func provisionID(id string) string { return "provision-" + hash(id) }

// ProvisionJob requests a new, dedicated machine. Its operation and job have
// different keys, bound by one immutable intent. Only the caller holds argv.
// A queued or incomplete creation returns the operation without dispatch.
func (e *Engine) ProvisionJob(ctx context.Context, mode, profile, name, id, provider, file string, args []string) (any, error) {
	return e.ProvisionJobUntil(ctx, mode, profile, name, id, provider, file, args, time.Time{})
}

// ProvisionJobUntil may follow an enqueued creation without persisting argv.
// Only Get is allowed while waiting. A lost or ambiguous result is never retried.
func (e *Engine) ProvisionJobUntil(ctx context.Context, mode, profile, name, id, provider, file string, args []string, until time.Time) (any, error) {
	if _, err := e.projectSource(mode, args); err != nil {
		return nil, err
	}
	if name == "" {
		name = DefaultName("job", id)
	}
	if err := validateJob(mode, profile, name, id, args); err != nil {
		return nil, err
	}
	if provider != "auto" && provider != "anthropic" && provider != "openai" {
		return nil, ErrInput
	}
	if !e.Simulated {
		d := e.jobDriver(mode)
		if !pinned(d) || d.Mode != "automatic" || d.Limit < 1 || provider == "openai" {
			return nil, ErrPolicy
		}
	}
	s, err := e.Read()
	if err != nil {
		return nil, err
	}
	intent := hash([]any{mode, profile, name, args})
	key := provisionID(id)
	if j, ok := s.Jobs[id]; ok {
		if op := s.Operations[key]; op == nil || op.JobID != id || j.Intent != intent || op.JobIntent != intent {
			return nil, ErrConflict
		}
		return e.QueryJob(ctx, "status", id)
	}
	r := Request{Action: "create", ID: key, Name: name, Profile: profile, Provider: provider, File: file, JobID: id, JobIntent: intent}
	if !e.Simulated {
		p, err := e.ProvisionPreview(r)
		if err != nil && s.Operations[key] == nil {
			return nil, err
		}
		if err == nil && (p.Provider == "openai" || p.Resolved.Server != "required") {
			return nil, ErrPolicy
		}
	}
	op, err := e.Submit(ctx, r, false)
	if err != nil {
		return nil, err
	}
	for op.Status == "queued" || op.Status == "running" {
		if !waitForJobPoll(ctx, until) {
			return op, nil
		}
		op, err = e.Get(key)
		if err != nil {
			return nil, err
		}
		if op.JobID != id || op.JobIntent != intent || op.Name != name {
			return nil, ErrConflict
		}
	}
	if op.Status != "completed" {
		return op, nil
	}
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	// Policy can change while a manager prepares a target. Never dispatch
	// under a stale grant or cross into a different control store.
	if e.livePolicy {
		current, err := Home(false)
		if err != nil || current.Path != e.Path || current.remoteManager() || !sameReplicaConfig(e, current) {
			return nil, ErrPolicy
		}
		e = current
	}
	// A new identity needs its own grant. Report it to the caller without
	// recording a submission or accidentally choosing a different machine.
	if !e.Simulated {
		current, err := e.Read()
		if err != nil {
			return nil, err
		}
		m := current.Machines[name]
		if m == nil || m.Generation != op.Generation {
			return nil, ErrConflict
		}
		j := Job{Mode: mode, Adapter: e.jobDriver(mode).SHA, JobReply: JobReply{JobIdentity: jobIdentity(m, id), Status: "blocked", Reason: "workload_approval_required"}}
		if !e.jobAllowed(j) {
			return j.JobReply, nil
		}
	}
	return e.RunJob(ctx, mode, profile, name, id, args)
}

func waitForJobPoll(ctx context.Context, until time.Time) bool {
	if time.Until(until) <= 500*time.Millisecond {
		return false
	}
	select {
	case <-ctx.Done():
		return false
	case <-time.After(500 * time.Millisecond):
		return ctx.Err() == nil && time.Now().Before(until)
	}
}

// WaitJob only follows an acknowledged running job. An uncertain reply
// returns immediately so the caller can distinguish it from a timeout.
func (e *Engine) WaitJob(ctx context.Context, reply JobReply, until time.Time) (JobReply, error) {
	for reply.Status == "running" && waitForJobPoll(ctx, until) {
		if e.livePolicy {
			current, err := Home(false)
			if err != nil || current.Path != e.Path || current.remoteManager() || !sameReplicaConfig(e, current) {
				return JobReply{}, ErrPolicy
			}
			e = current
		}
		next, err := e.QueryJob(ctx, "status", reply.ID)
		if err != nil {
			return JobReply{}, err
		}
		if next.JobIdentity != reply.JobIdentity {
			return JobReply{}, ErrConflict
		}
		reply = next
	}
	return reply, nil
}

func jobIdentity(m *Machine, id string) JobIdentity {
	return JobIdentity{Version: 1, ID: id, Name: m.Name, Generation: m.Generation, Environment: m.EnvironmentID, External: m.ExternalID, Boot: m.BootID}
}

func (e *Engine) profileApproved(s *State, m *Machine) bool {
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

// Only the intent digest crosses replication. Neither prompts, argv nor
// output are written to the management database. Re-entry is status-only.
func (e *Engine) RunJob(ctx context.Context, mode, profile, name, id string, args []string) (JobReply, error) {
	return e.runJob(ctx, mode, profile, name, id, args, false)
}

func (e *Engine) runJob(ctx context.Context, mode, profile, name, id string, args []string, pool bool) (JobReply, error) {
	return e.admitJob(ctx, mode, profile, name, id, args, pool, nil)
}

func (e *Engine) admitJob(ctx context.Context, mode, profile, name, id string, args []string, pool bool, ticket *WarmTicket) (JobReply, error) {
	if err := validateJob(mode, profile, name, id, args); err != nil {
		return JobReply{}, err
	}
	source, err := e.projectSource(mode, args)
	if err != nil {
		return JobReply{}, err
	}
	intent := hash([]any{mode, profile, name, args})
	binding := intent
	if pool {
		intent = cloudIntent(profile, name, args)
		binding = cloudBinding(intent)
	}
	var j Job
	submit := false
	choose := pool && name == ""
	err = e.update(func(s *State) error {
		if ticket != nil {
			old := s.Jobs[id]
			if old.Queue == nil || !old.Queue.same(*ticket) || s.warmHead().ID != id {
				return ErrBusy
			}
			if !choose || mode != "compute" || old.Profile != profile || old.Intent != intent {
				return ErrConflict
			}
			valid := e.warmQueuePolicy() == ticket.Policy
			if valid && len(ticket.ProjectGrants) > 0 {
				valid = source != "" && e.Policy.CloudPool.UseWarmProjects &&
					slices.ContainsFunc(e.projectGrants(s, id, profile, args), func(grant string) bool { return slices.Contains(ticket.ProjectGrants, grant) })
			}
			if !valid {
				old.stopWaiting("dispatch_withdrawn", e.now())
				s.Jobs[id] = old
				j = old
				return nil
			}
		} else if old, ok := s.Jobs[id]; ok {
			if choose {
				intent = cloudIntent(profile, old.Name, args)
			}
			if old.Intent != intent {
				return ErrConflict
			}
			j = old
			return nil
		}
		if op := s.Operations[provisionID(id)]; op != nil {
			if op.JobID != id || op.JobIntent != binding || op.Name != name {
				return ErrConflict
			}
			if op.Status != "completed" {
				return ErrBusy
			}
			if m := s.Machines[name]; m == nil || m.Generation != op.Generation {
				return ErrConflict
			}
			if op.WakePolicy != "" && (!pool || op.Action != "verify" || e.wakePolicy() != op.WakePolicy ||
				op.DispatchIdentity != hash(jobIdentity(s.Machines[name], id))) {
				return ErrPolicy
			}
			if op.DispatchPolicy != "" && (!pool || !slices.Equal(args, e.dispatchArgs(s, op))) {
				return ErrPolicy
			}
		}
		d := e.jobDriver(mode)
		if !e.Simulated && (!pinned(d) || d.Mode != "automatic" || d.Limit < 1) {
			return ErrPolicy
		}
		inUse := 0
		for _, other := range s.Jobs {
			if other.active() && other.Mode == mode {
				inUse++
			}
		}
		if !e.Simulated && inUse >= d.Limit {
			return ErrBusy
		}
		keys := slices.Sorted(maps.Keys(s.Machines))
		if choose {
			p := e.Policy.CloudPool
			if p == nil || p.Profile != profile || !p.allows(args) {
				return ErrPolicy
			}
			if ticket != nil && len(ticket.ProjectGrants) == 0 {
				keys = e.WarmCandidates(s)
			} else {
				keys = e.poolTargets(s, p, args)
			}
		}
		for _, key := range keys {
			m := s.Machines[key]
			if name != "" && key != name || !e.jobEligible(s, m, profile) || s.heldForAnotherJob(m, id) {
				continue
			}
			if !e.profileApproved(s, m) || !e.warmReusable(s, m) || (e.warmClaim(s, m) != "" && e.warmClaim(s, m) != id) {
				continue
			}
			identity := jobIdentity(m, id)
			if choose {
				intent = cloudIntent(profile, key, args)
			}
			j = Job{JobReply: JobReply{JobIdentity: identity, Status: "uncertain", Reason: "submission_pending"}, Mode: mode, Profile: profile, Intent: intent, Adapter: d.SHA, Updated: e.now()}
			j.ProjectSource = source
			if ticket != nil && len(ticket.ProjectGrants) > 0 && !slices.Contains(ticket.ProjectGrants, projectGrant(j)) {
				continue
			}
			if pool && (!m.Managed || m.Provider != "anthropic") {
				continue
			}
			// A candidate may have crossed the retirement margin since planning.
			if p := e.Policy.CloudPool; pool && p != nil {
				op := s.Operations[provisionID(id)]
				if op != nil && op.Action == "verify" && (!p.VerifyOnDemand || !slices.Contains(e.WarmCandidates(s), key)) {
					continue
				}
				if !choose && p.UseWarm && op == nil && !slices.Contains(p.Targets, key) && !slices.Contains(e.WarmCandidates(s), key) {
					continue
				}
			}
			if !e.jobAllowed(j) && !(pool && (e.cloudAllowed(s, j) || e.warmAdmission(s, j))) {
				continue
			}
			if mode == "compute" && slices.Contains(d.Supports, "receipt-v1") {
				j.ReceiptID = hash([]any{NewID(), identity, intent, d.SHA})
				j.CheckedEpoch = s.Leadership.Epoch
				if a := e.Policy.Workloads.Authority; a != nil && !e.Simulated {
					if !a.pinned() {
						return ErrPolicy
					}
					j.Authority = hash(a)
				}
			}
			if s.Jobs == nil {
				s.Jobs = map[string]Job{}
			}
			if e.presenceEnabled() && warmMember(s, m) != nil {
				if !e.warmProof(m, e.now()) {
					continue
				}
				j.dispatchUntil = m.PresenceUntil
			}
			s.Jobs[id] = j
			submit = true
			return nil
		}
		return ErrBusy
	})
	if err != nil {
		return JobReply{}, err
	}
	if !submit {
		return e.QueryJob(ctx, "status", id)
	}
	return e.exchangeJob(ctx, j, "submit", args)
}

func (e *Engine) QueryJob(ctx context.Context, action, id string) (JobReply, error) {
	if !slices.Contains([]string{"status", "logs", "reconcile", "collect", "discard"}, action) || !idRE.MatchString(id) {
		return JobReply{}, ErrInput
	}
	s, err := e.Read()
	if err != nil {
		return JobReply{}, err
	}
	j, ok := s.Jobs[id]
	if !ok {
		return JobReply{}, ErrMissing
	}
	if j.Name == "" && (j.Queue != nil || j.Status == "blocked") {
		if action != "status" {
			return JobReply{}, ErrInput
		}
		return j.JobReply, nil
	}
	if action == "reconcile" && j.Authority == "" {
		return JobReply{}, ErrInput
	}
	// A turn leaves no executor behind, so it has no logs to ask for.
	if !j.active() && action != "collect" && action != "discard" && (action != "logs" || turnOperation(s.Operations[provisionID(id)])) {
		return j.JobReply, nil
	}
	// Do not contact an authority (especially to cancel a reservation)
	// before election. Rejecting only the subsequent local write is too late.
	if s.Mirror != nil && s.Mirror.Site == "reserve" && !s.Mirror.Promoted {
		return JobReply{}, ErrBusy
	}
	if action == "collect" || action == "discard" {
		return e.projectResult(ctx, s, j, action)
	}
	return e.exchangeJob(ctx, j, action, nil)
}

func (e *Engine) invokeJob(ctx context.Context, j Job, q jobRequest) JobReply {
	unknown := JobReply{JobIdentity: j.JobIdentity, Status: "uncertain", Reason: "unconfirmed_job"}
	if e.Simulated {
		reply := JobReply{JobIdentity: j.JobIdentity, Status: "running"}
		if q.Action != "submit" {
			zero := 0
			reply.Status = "succeeded"
			reply.ExitCode = &zero
		}
		if j.Mode == "thread" {
			reply.ThreadID = "sim-" + j.ID
		}
		if q.Action == "logs" {
			reply.Logs = "simulated"
		}
		return reply
	}
	if !e.jobAllowed(j) {
		if e.Policy.CloudPool == nil || j.ReceiptID == "" {
			return unknown
		}
		s, err := e.Read()
		if err != nil || !(e.cloudAllowed(s, j) || e.warmReceipt(s, j)) {
			return unknown
		}
	}
	// Pinning the executable or consuming a one-use ticket can take the
	// observation past its deadline. Never send the command in that case.
	if q.Action == "submit" && j.dispatchUntil != nil && !e.now().Before(*j.dispatchUntil) {
		return JobReply{JobIdentity: j.JobIdentity, Status: "blocked", Reason: "observation_expired"}
	}
	return callJob(ctx, j, q, e.jobDriver(j.Mode).Path)
}
func callJob(ctx context.Context, j Job, q jobRequest, path string) JobReply {
	unknown := JobReply{JobIdentity: j.JobIdentity, Status: "uncertain", Reason: "unconfirmed_job"}
	raw, err := json.Marshal(q)
	if err != nil {
		return unknown
	}
	call, cancel := context.WithTimeout(ctx, 90*time.Second)
	defer cancel()
	cmd := exec.CommandContext(call, path)
	cmd.WaitDelay = time.Second
	cmd.Dir = filepath.Dir(path)
	cmd.Env = []string{"HOME=" + os.Getenv("HOME"), "PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8", "PYTHONDONTWRITEBYTECODE=1"}
	cmd.Stdin = bytes.NewReader(append(raw, '\n'))
	var buf jobBuffer
	cmd.Stdout = &buf
	runErr := cmd.Run()
	body := buf.buf.Bytes()
	var reply JobReply
	if strict(body, &reply) != nil || reply.JobIdentity != j.JobIdentity || !jobExitOK(runErr, reply.Status) ||
		!slices.Contains([]string{"running", "succeeded", "failed", "blocked", "uncertain"}, reply.Status) ||
		reply.Reason != "" && !reasonRE.MatchString(reply.Reason) || reply.Logs != "" && q.Action != "logs" ||
		reply.ThreadID != "" && !t3ID.MatchString(reply.ThreadID) || j.ThreadID != "" && reply.ThreadID != j.ThreadID ||
		j.Mode == "compute" && reply.ThreadID != "" ||
		j.Mode == "thread" && reply.ThreadID == "" && (reply.Status == "succeeded" || reply.Status == "running" && reply.Reason != "sending") ||
		reply.Status == "succeeded" && reply.ExitCode != nil && *reply.ExitCode != 0 {
		return unknown
	}
	if q.Action == "collect" || q.Action == "discard" {
		if reply.Status == "blocked" || reply.Status == "uncertain" {
			if reply.Result != nil {
				return unknown
			}
			return reply
		}
		if reply.Status != j.Status || !reply.Result.valid(q.Action, j.ProjectSource) {
			return unknown
		}
	} else if reply.Result != nil {
		return unknown
	}
	// A failed lookup or an admission refusal during a read is not proof of exit.
	if q.Action != "submit" && reply.Status == "blocked" || j.Mode == "compute" && reply.Status == "succeeded" && reply.ExitCode == nil {
		return unknown
	}
	if reply.Status == "failed" && reply.ExitCode == nil && !slices.Contains([]string{"spawn_failed", "operator_resolved", "launch_failed", "t3_unavailable"}, reply.Reason) && !(q.Action == "submit" && (reply.Reason == "unreachable" || reply.Reason == "transport_unavailable")) {
		return unknown
	}
	return reply
}
func jobExitOK(err error, status string) bool {
	if err == nil {
		return true
	}
	exit, ok := err.(*exec.ExitError)
	return ok && (status == "failed" && exit.ExitCode() == 4 || status == "blocked" && exit.ExitCode() == 3 || status == "uncertain" && exit.ExitCode() == 5)
}
func (e *Engine) exchangeJob(ctx context.Context, j Job, action string, args []string) (JobReply, error) {
	var reply JobReply
	if action == "submit" && j.dispatchUntil != nil && !e.now().Before(*j.dispatchUntil) {
		reply = JobReply{JobIdentity: j.JobIdentity, Status: "blocked", Reason: "observation_expired"}
	} else if j.Authority != "" && j.active() {
		reply = e.arbitrate(ctx, j, action, args)
	} else {
		reply = e.invokeJob(ctx, j, jobRequest{JobIdentity: j.JobIdentity, Action: action, Args: args})
	}
	if action == "logs" {
		return reply, nil
	}
	err := e.update(func(s *State) error {
		current, ok := s.Jobs[j.ID]
		if !ok || j.Intent != current.Intent || current.JobIdentity != j.JobIdentity || current.Authority != j.Authority {
			return ErrConflict
		}
		if !current.active() {
			reply = current.JobReply
			return nil
		}
		if current.ThreadID != "" && reply.ThreadID != "" && current.ThreadID != reply.ThreadID {
			return ErrConflict
		}
		if reply.ThreadID == "" {
			reply.ThreadID = current.ThreadID
		}
		current.JobReply = reply
		if current.ReceiptID != "" && e.leader != nil {
			current.CheckedEpoch = e.leader.Epoch
		}
		current.Updated = e.now()
		s.Jobs[j.ID] = current
		return nil
	})
	return reply, err
}

type jobBuffer struct{ buf bytes.Buffer }

func (b *jobBuffer) Write(p []byte) (int, error) {
	if b.buf.Len()+len(p) > 1<<20 {
		return 0, ErrState
	}
	return b.buf.Write(p)
}

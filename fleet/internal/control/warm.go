package control

import (
	"context"
	"errors"
	"path/filepath"
	"slices"
	"time"

	"fleet/internal/profile"
)

// WarmPolicy asks for a small reserve of verified Anthropic servers. It grants
// nothing by itself: the profile, adapter, cost and budget need the approvals
// of any other creation. A Codex turn leaves no server and cannot be kept.
type WarmPolicy struct {
	Profile  string `json:"profile"`
	File     string `json:"file,omitempty"`
	Provider string `json:"provider"`
	// MinReady counts idle machines that can take work now. MaxMachines counts
	// everything not proven gone, including creations and archived sessions.
	MinReady    int `json:"minReady"`
	MaxMachines int `json:"maxMachines"`
	// New work stops RetireBeforeSeconds before MaxAgeSeconds. Replacement
	// starts at least one turnover earlier. Work already running is never cut.
	MaxAgeSeconds       int `json:"maxAgeSeconds"`
	RetireBeforeSeconds int `json:"retireBeforeSeconds"`
	// IdleSeconds is how long a machine above MinReady waits before it goes.
	IdleSeconds int `json:"idleSeconds"`
	// MaxCreationsPerDay bounds creations in 24 hours whatever their price.
	// Without it a price of zero leaves the rotation with no daily limit.
	MaxCreationsPerDay int `json:"maxCreationsPerDay,omitempty"`
	// Drain closes the reserve: no creation, no new work, and every machine
	// goes as soon as its work ends. Withdrawing the policy closes nothing.
	Drain bool `json:"drain,omitempty"`
}

func (p *WarmPolicy) Valid() bool {
	return p != nil && nameRE.MatchString(p.Profile) && p.Provider == "anthropic" &&
		(p.File == "" || filepath.IsAbs(p.File) && filepath.Clean(p.File) == p.File) &&
		p.MinReady > 0 && p.MinReady <= p.MaxMachines && p.MaxMachines <= 100 &&
		p.MaxAgeSeconds <= 30*24*3600 && p.RetireBeforeSeconds >= 60 && p.RetireBeforeSeconds < (p.MaxAgeSeconds+1)/2 &&
		p.IdleSeconds > 0 && p.IdleSeconds <= 30*24*3600 &&
		(p.MaxCreationsPerDay == 0 || p.MaxCreationsPerDay >= p.MinReady && p.MaxCreationsPerDay <= 100000)
}

// Machine states. Only warmReady can take work. The next three keep their
// place in the reserve without counting as ready: replacing them would meet
// the same missing proof or approval and spend another machine.
const (
	warmReady      = "ready"
	warmUnproven   = "unproven"
	warmUnapproved = "unapproved"
	warmUpdating   = "updating"
	warmStarting   = "starting"
	warmWorking    = "working"
	warmRetiring   = "retiring"
	warmCleanup    = "cleanup_pending"
	warmUnresolved = "unresolved"
	warmQuarantine = "quarantined"
	warmDegraded   = "degraded"
	warmHeld       = "held"
	warmBroken     = "broken"
	warmObsolete   = "obsolete"
	warmExpired    = "expired"
)

type WarmMachine struct {
	Name       string `json:"name"`
	Generation int    `json:"generation"`
	State      string `json:"state"`
	Reason     string `json:"reason,omitempty"`
	// Operation is the unfinished operation, or else the creation.
	Operation string    `json:"operationId"`
	Born      time.Time `json:"bornAt"`
	Idle      time.Time `json:"idleSince"`
	Rotates   time.Time `json:"rotatesAt"`
	Closes    time.Time `json:"closesAt"`
	Expires   time.Time `json:"expiresAt"`
}

// WarmAction is the single mutation of a cycle. Without apply it is a proposal.
type WarmAction struct {
	Kind       string `json:"kind"` // create, repair, resume, cancel, reconcile, release or retire
	ID         string `json:"requestId"`
	Name       string `json:"name"`
	Generation int    `json:"generation,omitempty"`
	Why        string `json:"why"`
	Applied    bool   `json:"applied"`
	Status     string `json:"status,omitempty"`
	Reason     string `json:"reason,omitempty"`
}

type WarmReport struct {
	Ready    int      `json:"ready"`
	Target   int      `json:"target"`
	Blockers []string `json:"blockers"`

	Max         int           `json:"maxMachines"`
	Occupied    int           `json:"occupied"`
	Starting    int           `json:"starting"`
	Working     int           `json:"working"`
	Unproven    int           `json:"unproven"`
	Cleanup     int           `json:"cleanupPending"`
	Quarantined int           `json:"quarantined"`
	Machines    []WarmMachine `json:"machines"`
	Action      *WarmAction   `json:"action,omitempty"`
	NextAttempt time.Time     `json:"nextAttemptAt"`
	Cost        WarmCost      `json:"cost"`
	Rotation    WarmRotation  `json:"rotation"`
}

func (r *WarmReport) block(codes ...string) {
	for _, c := range codes {
		if !slices.Contains(r.Blockers, c) {
			r.Blockers = append(r.Blockers, c)
		}
	}
	slices.Sort(r.Blockers)
}

// warmRequest gives the nth creation of the reserve its only possible ID. Two
// controllers that saw the same history ask for the same machine.
func (p *WarmPolicy) warmRequest(n int) Request {
	id := "warm-" + hash([]any{"warm-v1", n})
	name := DefaultName("warm", id)
	return Request{Action: "create", ID: id, Name: name, Provider: "anthropic", Profile: p.Profile, File: p.File, JobIntent: warmIntent(id, name, p.Profile)}
}
func warmIntent(id, name, profile string) string {
	return hash([]string{"warm-v1", id, name, profile})
}
func warmRetirement(m *Machine) string {
	return "warm-retire-" + hash([]any{m.Name, m.Generation})
}

// warmCreations returns the reserve's creations in order and the next free
// number. Operations are never deleted, so the sequence has no gaps. A name
// alone proves nothing: the ID, name, profile and intent must agree.
func (p *WarmPolicy) warmCreations(s *State) (ops []*Operation, next int) {
	for ; ; next++ {
		r := p.warmRequest(next)
		o := s.Operations[r.ID]
		if o == nil {
			return ops, next
		}
		if o.Action == "create" && o.Provider == "anthropic" && o.JobID == "" && o.Name == r.Name && o.JobIntent == warmIntent(r.ID, r.Name, o.Request.Profile) {
			ops = append(ops, o)
		}
	}
}

func warmOwned(s *State, o *Operation) *Machine {
	m := s.Machines[o.Name]
	if m == nil || m.Generation != o.Generation || !m.Managed || m.Provider != "anthropic" {
		return nil
	}
	return m
}

func lastEvent(o *Operation) time.Time {
	if n := len(o.Events); n > 0 {
		return o.Events[n-1].At
	}
	return o.Created
}

// Time spent in a queue does not age a machine that did not exist yet.
func warmBorn(o *Operation) time.Time {
	if at, ok := o.sent("create"); ok {
		return at
	}
	return o.Created
}

func warmBackoff(failures int) time.Duration {
	return min(5*time.Minute<<min(max(failures-1, 0), 4), time.Hour)
}

// warmProfile resolves the approved shape and what forbids any creation now.
func (e *Engine) warmProfile(p *WarmPolicy) (profile.Profile, []string, error) {
	want, err := profile.Load(p.File, p.Profile)
	if err != nil {
		return want, nil, err
	}
	if want.Revision == "approved" {
		want.Revision = e.Policy.Revision
	}
	bad, _ := e.obstacles(want, "anthropic")
	if want.Server != "required" {
		bad = append(bad, "server_required")
	}
	if e.Policy.Providers["anthropic"].Mode != "automatic" {
		bad = append(bad, "not_automatic")
	}
	if p.Drain {
		bad = append(bad, "draining")
	}
	return want, bad, nil
}

// turnover is the time reserved to replace one machine. It shrinks when the age
// limit is too short for a full margin per place, or rotation would never rest.
func (p *WarmPolicy) turnover() time.Duration {
	margin := time.Duration(p.RetireBeforeSeconds) * time.Second
	return min(margin, (time.Duration(p.MaxAgeSeconds)*time.Second-margin)/time.Duration(p.MaxMachines+1))
}

type warmView struct {
	WarmMachine
	open, creation *Operation
}

// warmSchedule spreads the rotation of machines that would close together.
// Steps run one at a time, so the last to close starts one turnover before its
// end and each earlier one leaves room for those after it.
func (p *WarmPolicy) warmSchedule(views []*warmView) {
	var next time.Time
	for _, v := range slices.Backward(views) {
		if !slices.Contains([]string{warmReady, warmUnproven, warmUnapproved, warmUpdating, warmStarting}, v.State) {
			continue
		}
		end := v.Closes
		if !next.IsZero() && next.Before(end) {
			end = next
		}
		v.Rotates = end.Add(-p.turnover())
		next = v.Rotates
	}
}

func outdated(p, want profile.Profile) bool {
	return p.Digest != want.Digest || want.AgentHomeSync && p.Revision != want.Revision
}

// warmInspect classifies one machine from recorded evidence. It calls nothing.
func (e *Engine) warmInspect(s *State, p *WarmPolicy, want profile.Profile, replaceable bool, c *Operation, m *Machine) (WarmMachine, *Operation) {
	now := e.now()
	born := warmBorn(c)
	margin := time.Duration(p.RetireBeforeSeconds) * time.Second
	end := born.Add(time.Duration(p.MaxAgeSeconds) * time.Second)
	v := WarmMachine{Name: m.Name, Generation: m.Generation, Reason: m.Reason, Operation: c.ID, Born: born, Rotates: end.Add(-margin - p.turnover()), Closes: end.Add(-margin), Expires: end}
	var open *Operation
	for _, o := range s.Operations {
		if o.Name == m.Name && !terminal(o) && !isMesh(o.Action) && (open == nil || o.ID < open.ID) {
			open = o
		}
	}
	if open != nil {
		v.Operation, v.Reason = open.ID, open.Reason
	}
	switch {
	case m.Phase == "cleanup_pending":
		v.State = warmCleanup
	case m.Phase == "quarantined":
		v.State = warmQuarantine
	case s.busy(m.Name):
		v.State = warmWorking
	case open != nil && open.Action == "destroy" && open.Stage == "admission" && s.projectResultPending(m.Name, m.Generation):
		// Retirement lost the race to a project. Its result still lives here.
		v.State, v.Reason = warmQuarantine, warmDirty
	case open != nil && open.Action == "health" && open.Status == "uncertain" && e.warmFollows(s, open):
		// Only the reading is missing. A substitute would cost a machine.
		v.State = warmUpdating
	case open != nil && (open.Status != "queued" && open.Status != "running" || e.abandoned(s, open)):
		v.State = warmUnresolved
	case open == c:
		v.State = warmStarting
	case open != nil && slices.Contains([]string{"drain", "remove", "destroy"}, open.Action):
		v.State = warmRetiring
	case open != nil:
		v.State = warmUpdating
	}
	if v.State != "" {
		return v, open
	}
	v.Idle = lastEvent(c)
	for _, j := range s.Jobs {
		if j.Name == m.Name && j.Generation == m.Generation && j.Updated.After(v.Idle) {
			v.Idle = j.Updated
		}
	}
	taint := e.warmTaint(s, m)
	switch {
	case m.Phase == "degraded" && m.Reason == "busy":
		// Something other than a Fleet job is using the session.
		v.State = warmWorking
		return v, nil
	case taint != "":
		v.State, v.Reason = warmQuarantine, taint
	case m.Phase == "degraded" && m.Reason == "t3_stopped" && m.PresenceUntil != nil && !now.Before(*m.PresenceUntil):
		// A later reconcile needs a new observation before buying or retiring.
		v.State, v.Reason = warmUnproven, "observation_stale"
	case m.Phase == "blocked" || m.Phase == "degraded" && (m.Reason == "t3_stopped" || m.Reason == "archived"):
		v.State = warmBroken
	case p.Drain || !now.Before(v.Closes):
		v.State = warmExpired
	case replaceable && outdated(m.Profile, want):
		v.State = warmObsolete
	case m.Phase == "degraded" && (m.Reason == "idle" || m.Reason == "observe_unavailable" || m.Reason == "boot_changed"):
		// The Anthropic adapter can read the session, not prove the server.
		v.State = warmUnproven
	case m.Phase == "degraded":
		v.State = warmDegraded
	case m.Phase != "ready" || s.heldForAnotherJob(m, ""):
		v.State = warmHeld
	case !e.profileApproved(s, m):
		v.State, v.Reason = warmUnapproved, "profile_not_approved"
		if e.Policy.Profiles[m.Profile.Name] == m.Profile.Digest {
			v.Reason = "mesh_unverified"
		}
	case !s.jobEligible(m, p.Profile, now) || !e.warmProof(m, now):
		v.State, v.Reason = warmUnproven, "observation_stale"
	default:
		v.State = warmReady
	}
	return v, nil
}

// WarmCandidates lists the reserve machines that may take work now: approved,
// idle, recently verified and with at least the retirement margin left. The
// oldest comes first. Admission must still check them in its own transaction.
func (e *Engine) WarmCandidates(s *State) []string {
	p := e.Policy.Warm
	if s == nil || !p.Valid() {
		return nil
	}
	want, bad, err := e.warmProfile(p)
	if err != nil {
		return nil
	}
	var ready []WarmMachine
	ops, _ := p.warmCreations(s)
	for _, c := range ops {
		if m := warmOwned(s, c); m != nil {
			if v, _ := e.warmInspect(s, p, want, len(bad) == 0, c, m); v.State == warmReady {
				ready = append(ready, v)
			}
		}
	}
	slices.SortFunc(ready, olderWarm)
	var names []string
	for _, v := range ready {
		names = append(names, v.Name)
	}
	return names
}

func olderWarm(a, b WarmMachine) int {
	if n := a.Born.Compare(b.Born); n != 0 {
		return n
	}
	if a.Name < b.Name {
		return -1
	}
	return 1
}

// warmPaused lists conditions of the whole store under which this process must
// not start anything. They never change the classification of the machines.
func (e *Engine) warmPaused(s *State) (codes []string) {
	if s.Mirror != nil && s.Mirror.Site == "reserve" && !s.Mirror.Promoted {
		codes = append(codes, "replica_passive")
	}
	// Do not queue for a manager that may return hours later.
	if m := e.Policy.Manager; m != nil && e.leader == nil &&
		(s.Owner == "" || e.now().Sub(s.Heartbeat) >= time.Duration(m.FailoverSeconds)*time.Second) {
		codes = append(codes, "manager_inactive")
	}
	for _, o := range s.Operations {
		if o.Status == "running" && !e.abandoned(s, o) {
			return append(codes, "operation_in_progress")
		}
	}
	return codes
}

type warmStep struct {
	WarmAction
	request Request
}

func (e *Engine) warmAssess(s *State, p *WarmPolicy) (WarmReport, *warmStep) {
	if p.Drain {
		none := *p
		none.MinReady = 0
		p = &none
	}
	r := WarmReport{Target: p.MinReady, Max: p.MaxMachines, Blockers: []string{}, Machines: []WarmMachine{}}
	want, bad, err := e.warmProfile(p)
	if err != nil {
		bad = []string{"profile_unavailable"}
	}
	if !p.Drain { // What forbids a creation does not matter when none is wanted.
		r.block(bad...)
	}
	now := e.now()
	ops, next := p.warmCreations(s)
	// planned will still be in the reserve after the coming rotation. serving
	// is in place today. Only the second can justify letting a machine go.
	planned, serving := 0, 0
	var draft *Operation // no remote effect yet: can be resumed or cancelled
	pending, stuck := false, false
	closable, own := map[string]bool{}, map[string]bool{}
	var views []*warmView
	for _, c := range ops {
		m := warmOwned(s, c)
		if m == nil {
			if terminal(c) {
				continue
			}
			r.Occupied++
			if c.Pending == nil && preflightDone(c) && (c.Status == "queued" || c.Status == "blocked") {
				draft = c
			} else if c.Status == "queued" || c.Status == "running" {
				pending = true
			} else {
				stuck = true
			}
			if c.Status == "queued" || c.Status == "running" {
				r.Starting++
			}
			continue
		}
		r.Occupied++
		own[m.Name] = true
		v, open := e.warmInspect(s, p, want, len(bad) == 0, c, m)
		views = append(views, &warmView{v, open, c})
	}
	slices.SortFunc(views, func(a, b *warmView) int { return olderWarm(a.WarmMachine, b.WarmMachine) })
	p.warmSchedule(views)
	for _, view := range views {
		v, open, c := view.WarmMachine, view.open, view.creation
		closed := p.Drain || !now.Before(v.Closes)
		switch v.State {
		case warmReady, warmUnproven, warmUnapproved:
			serving++
			if now.Before(v.Rotates) {
				planned++
			}
			if v.State == warmReady {
				r.Ready++
			} else if v.State == warmUnproven {
				r.Unproven++
			} else {
				r.block(v.Reason)
			}
		case warmUpdating:
			if now.Before(v.Rotates) {
				planned++
			}
			if open.Status == "uncertain" {
				r.block("operation_unresolved")
			}
		case warmStarting:
			r.Starting++
			planned++
		case warmWorking:
			r.Working++
			if !now.Before(v.Expires) {
				r.block("work_past_deadline")
			}
		case warmCleanup:
			r.Cleanup++
		case warmQuarantine:
			r.Quarantined++
			if s.projectResultPending(v.Name, v.Generation) {
				r.block(projectPending)
			}
			if v.Reason == warmDirty || v.Reason == warmForeign {
				r.block(v.Reason)
			} else {
				r.block("machine_quarantined")
			}
		case warmUnresolved:
			if open == c {
				stuck = true
				// Submit cancels a blocked setup and removes what it left.
				closable[v.Name] = closed && c.Status == "blocked" && c.Pending == nil
			} else {
				r.block("operation_unresolved")
				closable[v.Name] = closed && open.Action == "verify" && open.Status == "blocked" && open.Pending == nil
			}
		}
		// A retirement that lost the race to a job waits for it in the queue.
		if open != nil && !e.abandoned(s, open) && (open.Status == "running" || open.Status == "queued" && open.Reason != "workload_active") {
			pending = true
		}
		r.Machines = append(r.Machines, v)
	}
	if stuck {
		r.block("creation_unresolved")
	}
	if p.Drain && r.Occupied > 0 {
		r.block("draining")
	}
	if r.Unproven > 0 && r.Ready < r.Target {
		r.block("proof_expired")
	}
	if r.Cleanup > 0 && (r.Occupied >= p.MaxMachines || r.Ready < r.Target) {
		r.block("cleanup_pending")
	}
	r.Cost, r.Rotation = e.warmForecast(s, p, own)
	paused := e.warmPaused(s)
	r.block(paused...)
	halted := pending || len(paused) > 0 || err != nil && !p.Drain

	// Until an unknown outcome is settled nothing else can be decided on it.
	if step := e.warmReconcileStep(s, &r, ops, closable, len(bad) == 0); step != nil && !halted {
		return r, step
	}
	if draft != nil {
		cost := e.Policy.Providers["anthropic"].Cost
		stale := draft.Request.Profile != p.Profile || len(bad) == 0 && outdated(draft.Resolved, want) ||
			draft.CostKnown && (cost == nil || *cost != draft.Cost)
		if stale || planned >= p.MinReady || r.Occupied > p.MaxMachines || draft.Status == "queued" && draft.Reason == "capacity" {
			if halted {
				return r, nil
			}
			return r, &warmStep{WarmAction: WarmAction{Kind: "cancel", ID: draft.ID, Name: draft.Name, Generation: draft.Generation, Why: "not_needed"}}
		}
		if draft.Status == "queued" && !e.abandoned(s, draft) {
			return r, nil // The scheduler owns the queue.
		}
		r.block("creation_blocked")
	}
	if planned < p.MinReady {
		// Prefer a verified repair to another purchase, even at the ceiling.
		if !halted && !stuck && draft == nil && len(bad) == 0 && r.Ready < p.MinReady {
			if step := e.warmRepairStep(s, &r); step != nil {
				return r, step
			}
		}
		if step := e.warmCreate(s, p, &r, ops, next, draft, stuck, bad); step != nil && !halted {
			return r, step
		}
	}
	// A confirmed release is the only step that gives back a place.
	if step := e.warmReleaseStep(s, ops); step != nil && !halted {
		return r, step
	}
	if step := e.warmRetire(s, p, &r, serving, closable, len(bad) == 0); step != nil && !halted {
		// This step makes the room that the creation was missing.
		r.Blockers = slices.DeleteFunc(r.Blockers, func(c string) bool { return c == "max_machines" || c == "capacity" })
		return r, step
	}
	return r, nil
}

// warmCreate returns a creation only if nothing known would stop or queue it.
func (e *Engine) warmCreate(s *State, p *WarmPolicy, r *WarmReport, ops []*Operation, next int, draft *Operation, stuck bool, bad []string) *warmStep {
	if stuck || len(bad) > 0 {
		return nil
	}
	req, kind, failures := p.warmRequest(next), "create", 0
	var last time.Time
	if draft != nil {
		req, kind = draft.Request, "resume"
		req.Generation = 0
		req.File = p.File
		last = lastEvent(draft)
		for _, v := range draft.Events {
			if v.Status == "blocked" {
				failures++
			}
		}
	} else {
		if r.Occupied >= p.MaxMachines {
			r.block("max_machines")
			return nil
		}
		for _, o := range slices.Backward(ops) {
			if o.Status == "cancelled" {
				continue
			}
			if o.Status != "failed" {
				break
			}
			if failures == 0 {
				last = lastEvent(o)
			}
			failures++
		}
	}
	// Wait for the money first. An attempt that is sure to be refused is not one.
	if d := e.Policy.Providers["anthropic"]; d.Cost != nil {
		if ok, at := e.warmAfford(s, *d.Cost); !ok {
			r.NextAttempt = at
			if n := p.MaxCreationsPerDay; n > 0 && r.Cost.CloudCreated >= n {
				r.block("daily_creations_exceeded")
			}
			if *d.Cost > 0 && r.Cost.Day+*d.Cost > e.Policy.Budget {
				r.block("daily_budget_exceeded")
			}
			if spent(s)+*d.Cost > e.Policy.Budget {
				r.block("budget_exceeded")
			}
			return nil
		}
	}
	if failures > 0 {
		if due := last.Add(warmBackoff(failures)); e.now().Before(due) {
			r.NextAttempt = due
			r.block("creation_cooldown")
			return nil
		}
	}
	plan, err := e.plan(s, req)
	if err != nil {
		r.block("name_conflict")
		return nil
	}
	plan = e.amend(plan)
	r.block(plan.Obstacles...)
	if slices.Contains(plan.Warnings, "capacity_queue") {
		r.block("capacity")
		return nil
	}
	if len(plan.Obstacles) > 0 {
		return nil
	}
	return &warmStep{WarmAction{Kind: kind, ID: req.ID, Name: req.Name, Generation: plan.Generation, Why: "below_target"}, req}
}

// warmRetire picks one machine without work. Those that can no longer serve go
// first. A usable one goes only while MinReady others stay in place.
func (e *Engine) warmRetire(s *State, p *WarmPolicy, r *WarmReport, serving int, closable map[string]bool, replaceable bool) *warmStep {
	now := e.now()
	var best *WarmMachine
	var why string
	rank := 100
	for i := range r.Machines {
		v := &r.Machines[i]
		n, reason := 100, ""
		switch {
		case v.State == warmBroken:
			n, reason = 0, "broken"
		case v.State == warmQuarantine && v.Reason == warmDirty:
			n, reason = 0, warmDirty
		case v.State == warmObsolete && replaceable:
			n, reason = 1, "outdated_profile"
		case v.State == warmExpired || closable[v.Name] || p.Drain && (v.State == warmDegraded || v.State == warmHeld) ||
			(v.State == warmDegraded || v.State == warmHeld || v.Reason == warmForeign && v.State == warmQuarantine) && !now.Before(v.Closes):
			n, reason = 2, "age"
		case serving <= p.MinReady || v.State != warmReady && v.State != warmUnproven || e.warmClaim(s, s.Machines[v.Name]) != "":
		case !now.Before(v.Rotates):
			n, reason = 3, "rotation"
		case now.Sub(v.Idle) >= time.Duration(p.IdleSeconds)*time.Second:
			n, reason = 5, "surplus"
			if v.State == warmUnproven {
				n = 4
			}
		}
		if n >= rank {
			continue
		}
		// Keep the executor even on drain or expiry. reserve checks again
		// inside the transaction in case a job won the race.
		if s.projectResultPending(v.Name, v.Generation) {
			continue
		}
		// One retirement per generation. An old answer is not a new request.
		if s.Operations[warmRetirement(s.Machines[v.Name])] != nil {
			r.block("retirement_unresolved")
			continue
		}
		if p.Drain {
			reason = "draining"
		}
		best, why, rank = v, reason, n
	}
	if best == nil {
		return nil
	}
	if !e.Simulated && !pinned(e.Policy.Providers["anthropic"]) {
		r.block("adapter_not_approved")
		return nil
	}
	req := Request{ID: warmRetirement(s.Machines[best.Name]), Action: "destroy", Name: best.Name, Generation: best.Generation}
	return &warmStep{WarmAction{Kind: "retire", ID: req.ID, Name: req.Name, Generation: req.Generation, Why: why}, req}
}

// Warm compares the reserve with its policy and, with apply, performs at most
// one step. The others wait for the next cycle, which reads the evidence again.
// It never wakes or verifies a machine to keep it alive.
func (e *Engine) Warm(ctx context.Context, apply bool) (WarmReport, error) {
	if apply && e.livePolicy {
		current, err := Home(false)
		if err != nil || current.Path != e.Path || current.remoteManager() || !sameReplicaConfig(e, current) {
			return WarmReport{}, ErrPolicy
		}
		fresh := *e // keep the scheduler's grant
		fresh.Policy = current.Policy
		e = &fresh
	}
	p := e.Policy.Warm
	if !p.Valid() {
		return WarmReport{}, ErrPolicy
	}
	s, err := e.Read()
	if err != nil {
		return WarmReport{}, err
	}
	if e.leader != nil && !e.leader.matches(s) {
		return WarmReport{}, ErrConflict
	}
	r, step := e.warmAssess(s, p)
	if step == nil {
		return r, nil
	}
	r.Action = &step.WarmAction
	if !apply {
		return r, nil
	}
	if err = ctx.Err(); err != nil {
		return r, err
	}
	var op *Operation
	switch step.Kind {
	case "cancel":
		op, err = e.Cancel(step.ID)
	case "release":
		op, err = e.warmRelease(ctx, step.ID)
	case "resume", "reconcile":
		op, err = e.Resume(ctx, step.ID)
	default:
		op, err = e.Submit(ctx, step.request, false)
	}
	if err == nil {
		if err = e.afterWarmVerify(ctx, op); err != nil {
			return r, err
		}
	}
	why := ""
	switch {
	case errors.Is(err, ErrBusy):
		why = "operation_in_progress"
	case errors.Is(err, ErrConflict), errors.Is(err, ErrMissing):
		why = "state_changed"
	case errors.Is(err, ErrInput):
		why = "profile_unavailable"
	case err != nil:
		return r, err
	}
	if s, err = e.Read(); err != nil {
		return r, err
	}
	// The same error reports a lost grant. That one must stop the scheduler.
	if e.leader != nil && !e.leader.matches(s) {
		return r, ErrConflict
	}
	after, _ := e.warmAssess(s, p)
	after.Action = &step.WarmAction
	if why != "" {
		after.block(why)
		after.Action.Reason = why
	} else {
		after.Action.Applied = true
		after.Action.Status, after.Action.Reason = op.Status, op.Reason
		if step.Kind == "release" && op.Status != "completed" {
			after.Action.Reason = "release_unconfirmed"
		}
	}
	return after, nil
}

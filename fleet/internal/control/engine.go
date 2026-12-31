package control

import (
	"context"
	"maps"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"fleet/internal/profile"
)

func terminal(o *Operation) bool {
	return o.Status == "completed" || o.Status == "failed" || o.Status == "cancelled"
}
func (e *Engine) Get(id string) (*Operation, error) {
	s, err := e.Read()
	if err != nil {
		return nil, err
	}
	o := s.Operations[id]
	if o == nil {
		return nil, ErrMissing
	}
	return o, nil
}
func (e *Engine) Submit(ctx context.Context, r Request, queue bool) (*Operation, error) {
	return e.submit(ctx, r, queue, false)
}

func (e *Engine) submit(ctx context.Context, r Request, queue, automaticProbe bool) (*Operation, error) {
	return e.submitWith(ctx, r, submission{queue: queue, automaticProbe: automaticProbe})
}

type submission struct {
	queue, automaticProbe bool
	workload              string // only for a new operation bought to execute a specific job
}

func (e *Engine) submitWith(ctx context.Context, r Request, opts submission) (*Operation, error) {
	if !idRE.MatchString(r.ID) {
		return nil, ErrInput
	}
	var fp string
	var err error
	if r.Action == "create" || r.Action == "add" || r.Action == "apply" {
		var p profile.Profile
		p, err = profile.Load(r.File, r.Profile)
		if err != nil {
			return nil, ErrInput
		}
		fp = p.Digest
	}
	key := hash([]any{r, fp})
	if r.ArdiaPolicy != "" || opts.workload != "" {
		release, err := e.holdInstallation(r.ID, true)
		if err != nil {
			return nil, err
		}
		defer release()
	}
	var old bool
	err = e.update(func(s *State) error {
		if strings.HasPrefix(r.ID, "provision-") {
			for id, j := range s.Jobs {
				if j.Queue != nil && r.ID == provisionID(id) {
					return ErrConflict
				}
			}
		}
		if o := s.Operations[r.ID]; o != nil {
			if o.Fingerprint != key || o.Workload != "" && opts.workload != "" && o.Workload != opts.workload {
				return ErrConflict
			}
			// A pre-19 direct request can recover its mode only from the same
			// intent. This records the binding without resuming or sending it.
			if opts.workload != "" && o.Workload == "" && !terminal(o) && e.reservationMode(o) != "" {
				o.Workload = opts.workload
				if !s.validReservation(o) {
					return ErrConflict
				}
			}
			old = true
			return nil
		}
		if r.JobID != "" {
			if _, ok := s.Jobs[r.JobID]; ok {
				return ErrConflict
			}
		}
		p, err := e.plan(s, r)
		if err != nil {
			return err
		}
		p = e.amend(p)
		if why := e.ownerRestriction(s, &Operation{Plan: p}); why != "" {
			return ErrPolicy
		}
		if fp != "" && p.Resolved.Digest != fp {
			return ErrConflict
		}
		if !isMesh(r.Action) {
			for _, other := range s.Operations {
				if other.Name == r.Name && !terminal(other) && !isMesh(other.Action) {
					// A known resource blocked during setup must still be removable.
					if (r.Action == "remove" || r.Action == "destroy") && other.Action != "destroy" && other.Action != "remove" && other.Status == "blocked" && other.Pending == nil && s.Machines[r.Name] != nil {
						other.set("cancelled", "cleanup_requested", e.now())
						continue
					}
					return ErrBusy
				}
			}
		}
		// A preview cannot authorize a new paid request after a policy
		// change. Existing operation IDs above remain status-only.
		if (r.Action == "create" || r.Action == "verify") && !e.admissionPolicyCurrent(s) {
			return ErrPolicy
		}
		// The last slot may have gone since the preview. Check under the
		// writer lock, after matching any existing ID and before reservation.
		if opts.workload != "" && e.executorFull(s, opts.workload) {
			return ErrBusy
		}
		o := &Operation{Plan: p, Fingerprint: key, Created: e.now(), Stage: "admission", AutomaticProbe: opts.automaticProbe}
		o.set("queued", "", e.now())
		if !e.Simulated && opts.workload != "" {
			o.Workload = opts.workload
			if !s.validReservation(o) {
				return ErrInput
			}
		}
		s.Operations[r.ID] = o
		return nil
	})
	if err != nil {
		return nil, err
	}
	if old || opts.queue || e.Policy.Manager != nil && e.leader == nil {
		return e.Get(r.ID)
	}
	return e.drive(ctx, r.ID, false)
}
func (e *Engine) Resume(ctx context.Context, id string) (*Operation, error) {
	if e.Policy.Manager != nil && e.leader == nil {
		err := e.update(func(s *State) error {
			o := s.Operations[id]
			if o == nil {
				return ErrMissing
			}
			if (o.Status == "blocked" || o.Status == "uncertain") && o.Stage != "cleanup_pending" && !identityConflict(o) {
				o.set("queued", "resume_requested", e.now())
			}
			return nil
		})
		if err != nil {
			return nil, err
		}
		return e.Get(id)
	}
	return e.drive(ctx, id, true)
}
func (e *Engine) Cancel(id string) (*Operation, error) {
	err := e.update(func(s *State) error {
		o := s.Operations[id]
		if o == nil {
			return ErrMissing
		}
		if terminal(o) {
			return nil
		}
		// Completed read-only checks leave nothing to reconcile.
		if o.Pending != nil || o.Status == "running" || o.Index != 0 && !preflightDone(o) {
			return ErrBusy
		}
		if m := s.Machines[o.Name]; m != nil && m.Phase == "reserved" && m.Generation == o.Generation && (o.Action == "create" || o.Action == "add") {
			delete(s.Machines, o.Name)
		}
		o.set("cancelled", "operator_cancelled", e.now())
		return nil
	})
	if err != nil {
		return nil, err
	}
	return e.Get(id)
}
func allocate(s *State) int {
	used := map[int]bool{}
	for _, m := range s.Machines {
		used[m.Port] = true
	}
	for p := 19000; p < 29000; p++ {
		if !used[p] {
			return p
		}
	}
	return 0
}

const projectPending = "project_result_pending"

func (s *State) projectResultPending(name string, generation int) bool {
	for _, j := range s.Jobs {
		if j.Name == name && j.Generation == generation && j.ProjectSource != "" && j.ProjectClosed == "" && j.Status != "blocked" {
			return true
		}
	}
	return false
}

func (e *Engine) reserve(s *State, o *Operation) bool {
	now := e.now()
	m := s.Machines[o.Name]
	if why := e.ownerRestriction(s, o); why != "" {
		o.set("blocked", why, now)
		return false
	}
	if isMesh(o.Action) {
		return true
	}
	if s.busy(o.Name) {
		o.set("queued", "workload_active", now)
		return false
	}
	if (o.Action == "remove" || o.Action == "destroy") && s.projectResultPending(o.Name, o.Generation) {
		o.set("blocked", projectPending, now)
		return false
	}
	if m != nil && m.Generation != o.Generation {
		o.set("failed", "generation_mismatch", now)
		return false
	}
	if e.withdrawDispatch(s, o) {
		return false
	}
	if e.waitForExecutor(s, o) {
		return false
	}
	if o.Action == "verify" && o.JobID != "" && o.Index == 0 && o.Pending == nil && !e.checkStillApproved(s, m, o) {
		o.set("failed", "warm_check_withdrawn", now)
		return false
	}
	if o.Action == "remove" || o.Action == "destroy" || o.Action == "drain" || o.Action == "health" {
		if m == nil {
			o.set("failed", "not_found", now)
			return false
		}
		return true
	}
	if o.Provider == "auto" {
		// Only resolve again before any effect. Never switch provider on uncertainty.
		report := e.cloudCandidates(s, o.Resolved)
		o.Excluded = report.exclusions()
		if selected := report.Selected; selected != "" {
			// A generic executor job cannot become an OpenAI task when a
			// previously unresolved provider becomes available on Resume.
			if o.Workload != "" && selected == "openai" {
				o.set("blocked", "server_required", now)
				return false
			}
			o.Provider = selected
			o.Cost = *e.Policy.Providers[selected].Cost
			o.CostKnown = true
		}
		if o.Provider == "auto" {
			o.set("blocked", "no_eligible_provider", now)
			return false
		}
	}
	if m == nil && o.Resolved.AgentHomeSync && o.Resolved.Revision == "" {
		o.Resolved.Revision = e.Policy.Revision
	}
	bad, warn := e.obstacles(o.Resolved, o.Provider)
	if extra := e.turnScoped(o.Resolved, o.Provider); len(extra) > 0 {
		bad = append(bad, extra...)
		slices.Sort(bad)
	}
	if o.Action == "recover" && o.Provider == "openai" && !e.Simulated {
		if !slices.Contains(e.Policy.Providers["openai"].Supports, "recover") {
			bad = append(bad, "unsupported:recover")
		}
		if o.Index == 0 && !recoverable(m, o.Generation) {
			bad = append(bad, "task_not_recoverable")
		}
	}
	host := e.Policy.Hosts[o.Name]
	if o.Action == "add" && !e.Simulated && !validHost(host) {
		bad = append(bad, "host_identity_required")
	}
	o.Obstacles = bad
	o.Warnings = warn
	if len(bad) > 0 {
		o.set("blocked", bad[0], now)
		return false
	}
	if m == nil {
		if o.Action != "create" && o.Action != "add" || s.Generations[o.Name]+1 != o.Generation {
			o.set("failed", "generation_mismatch", now)
			return false
		}
		d := e.Policy.Providers[o.Provider]
		if used(s, o.Provider) >= d.Limit {
			o.set("queued", "capacity", now)
			return false
		}
		if !o.CostKnown {
			o.Cost = *d.Cost
			o.CostKnown = true
		}
		if *d.Cost != o.Cost || spent(s)+o.Cost > e.Policy.Budget {
			o.set("blocked", "budget_exceeded", now)
			return false
		}
		if isWarmCreation(o) {
			if ok, _ := e.warmAfford(s, o.Cost); !ok {
				o.set("blocked", "daily_budget_exceeded", now)
				return false
			}
		}
		port := allocate(s)
		if o.Action == "add" && !e.Simulated {
			for _, other := range s.Machines {
				if other.EnvironmentID == host.EnvironmentID || other.ExternalID == host.ExternalID {
					o.set("blocked", "duplicate_host", now)
					return false
				}
			}
			port = host.Port
		}
		if port == 0 {
			o.set("queued", "ports_exhausted", now)
			return false
		}
		s.Generations[o.Name] = o.Generation
		m = &Machine{Endpoint: Endpoint{Name: o.Name, Generation: o.Generation, Provider: o.Provider, Port: port}, Target: o.Target, Profile: o.Resolved, Phase: "reserved", Cost: o.Cost, Managed: o.Action == "create"}
		if o.Action == "add" && !e.Simulated {
			m.ExternalID = host.ExternalID
			m.EnvironmentID = host.EnvironmentID
		}
		s.Machines[o.Name] = m
	}
	return true
}

func identityConflict(o *Operation) bool {
	return o.Status == "uncertain" && (o.Reason == "identity_mismatch" || o.Reason == "duplicate_environment" || o.Reason == "duplicate_identity" || o.Reason == "missing_identity")
}

// NeedsReconciliation identifies operations for which an immediate resume
// cannot supply the missing evidence, even when the pending step is create.
func (o *Operation) NeedsReconciliation() bool {
	return identityConflict(o) || o.Status == "uncertain" && o.Reason == "manual_reconciliation_required" ||
		o.Status == "blocked" && o.Reason == "workload_mode_required" && o.Workload == ""
}

func (e *Engine) inspectTurn(o *Operation) bool {
	return o.Pending != nil && o.Pending.Source == nil && o.Provider == "anthropic" &&
		filepath.Base(e.Policy.Providers[o.Provider].Path) == "fleet-anthropic-cli" &&
		slices.Contains([]string{"bootstrap", "verify", "wake", "recover"}, o.Pending.Action)
}

func (e *Engine) codexClient(o *Operation) bool {
	return o.Provider == "openai" && filepath.Base(e.Policy.Providers[o.Provider].Path) == "fleet-openai-cli"
}

func (e *Engine) inspectable(o *Operation) bool {
	if ardiaArchivePending(o) {
		return e.ardiaRetirement(o) && o.Pending.Action == "destroy" && o.Pending.Source == nil
	}
	if ardiaPending(o) {
		return e.ardiaBound(o, o.Pending)
	}
	return canInspect(o) || e.inspectTurn(o) || o.Pending != nil && o.Pending.Source == nil &&
		o.Pending.Action == "bootstrap" && e.codexClient(o)
}

func canInspect(o *Operation) bool {
	if o.Pending == nil || o.Pending.Source != nil {
		return false
	}
	switch o.Pending.Action {
	case "create", "adopt", "observe", stagePreflight, stageIntegrationsPreflight:
		// A preflight is read-only: repeating it is its own inspection.
		return true
	case "integrations":
		// The verifier keys its receipt by request ID and probes again before
		// any configuration. Its only effects, the Agent Home worker and
		// `harness add`, compare with the target before changing it.
		return true
	case "recover", "verify":
		return o.Provider == "openai"
	case "destroy":
		return o.Provider == "anthropic" || o.Provider == "openai"
	default:
		return false
	}
}

// claim serializes transitions across CLI and daemon clients. Expiry never
// grants another attempt at an external action with an unknown outcome.
func (e *Engine) claim(id, ticket string, resume bool) (bool, error) {
	if e.Policy.Manager != nil && e.leader == nil {
		return false, ErrBusy
	}
	acquired := false
	err := e.update(func(s *State) error {
		o := s.Operations[id]
		if o == nil {
			return ErrMissing
		}
		now := e.now()
		for _, other := range s.Operations {
			if other.Status != "running" {
				continue
			}
			if !resume && e.parallelPresence(s, o, other, now) {
				continue
			}
			if other.Until.After(now) || e.leader != nil {
				return nil
			}
			if other.Pending != nil {
				other.set("uncertain", "interrupted", now)
			} else {
				other.set("queued", "interrupted", now)
			}
		}
		for _, other := range s.Operations {
			// A provider receipt does not own the mesh. Its absence cannot
			// extend a grant or block a cut on an unrelated participant.
			if other != o && other.Pending != nil && other.Pending.Source != nil {
				return nil
			}
		}
		if terminal(o) || o.Status != "queued" && !resume || o.Stage == "cleanup_pending" {
			return nil
		}
		if identityConflict(o) {
			return nil
		}
		if e.withdrawDispatch(s, o) {
			return nil
		}
		if e.stopNewTurn(s, o) {
			return nil
		}
		if o.Pending != nil {
			if !e.inspectable(o) || ardiaPending(o) && !e.ardiaApproved(s, o, o.Pending) {
				o.set("uncertain", "manual_reconciliation_required", now)
				return nil
			}
		} else if !e.reserve(s, o) {
			return nil
		}
		o.Epoch = s.Leadership.Epoch
		o.Ticket = ticket
		o.Until = now.Add(8 * time.Minute)
		o.set("running", "", now)
		acquired = true
		return nil
	})
	return acquired, err
}

func (e *Engine) drive(ctx context.Context, id string, resume bool) (*Operation, error) {
	release, err := e.holdInstallation(id, false)
	if err == errInstalling && !resume {
		return e.Get(id) // still queued for the next pass
	}
	if err != nil {
		return nil, err
	}
	defer release()
	ticket := NewID()
	ok, err := e.claim(id, ticket, resume)
	if err != nil {
		return nil, err
	}
	if !ok {
		return e.Get(id)
	}
	var refresh *time.Ticker
	for {
		var call *Call
		var owner string
		var startRefresh bool
		err = e.update(func(s *State) error {
			o := s.Operations[id]
			if o == nil || o.Ticket != ticket {
				return ErrBusy
			}
			now := e.now()
			if !o.Until.After(now) {
				return ErrBusy
			}
			if e.withdrawDispatch(s, o) {
				return nil
			}
			if why := e.ownerRestriction(s, o); why != "" {
				if o.Pending != nil {
					o.set("uncertain", why, now)
				} else {
					o.set("blocked", why, now)
				}
				return nil
			}
			if ctx.Err() != nil && o.Pending == nil {
				o.set("queued", "interrupted", now)
				return nil
			}
			if o.Pending != nil {
				c := *o.Pending
				if ardiaPending(o) {
					if !e.ardiaApproved(s, o, o.Pending) {
						o.set("uncertain", "manual_reconciliation_required", now)
						return nil
					}
					if ardiaArchivePending(o) {
						c.Action = "check_archive"
					} else {
						c.Action = attachmentAction(o)
						if c.Action == continueWait && ctx.Err() != nil {
							o.set("uncertain", "interrupted", now)
							return nil
						}
						if c.Action != "check_bootstrap" && (o.ArdiaPolicy == "" || ctx.Err() != nil) {
							o.set("uncertain", "attachment_unconfirmed", now)
							return nil
						}
					}
				} else if e.inspectTurn(o) {
					c.Action = "check_" + c.Action
				} else if c.Action == "create" || c.Action == "adopt" {
					c.Action = "lookup"
				} else if c.Action == "recover" && o.Provider == "openai" {
					c.Action = "check_recovery"
				} else if c.Action == "destroy" && (o.Provider == "anthropic" || o.Provider == "openai") {
					c.Action = "check_archive"
				}
				call = &c
			} else {
				call = e.next(s, o)
				if call == nil {
					return nil
				}
				o.Pending = call
			}
			if o.ArdiaPolicy != "" {
				if !e.ownerCall(s, o, call) {
					o.set("uncertain", "ardia_request_unconfirmed", now)
					call = nil
					return nil
				}
				owner = o.ArdiaPolicy
			}
			o.Until = now.Add(8 * time.Minute)
			switch call.Action {
			case continueWait:
				o.set("running", waitIssued, now)
			case inspectAttachment:
				o.set("running", checkStarted, now)
			case startAttached:
				o.set("running", startIssued, now)
			default:
				o.set("running", "", now)
			}
			startRefresh = refresh == nil && e.leader != nil && isWarmCreation(o) && len(e.presenceMembers(s)) > 1
			return nil
		})
		if err != nil {
			return nil, err
		}
		if call == nil {
			return e.Get(id)
		}
		// Invoke after committing the request, never inside Update.
		if startRefresh {
			refresh = time.NewTicker(min(time.Duration(e.Policy.Manager.FailoverSeconds)*time.Second/3, 10*time.Second))
			defer refresh.Stop()
		}
		join := e.watchCreation(ctx, *call, refresh)
		reply := e.callAuthorized(ctx, *call, owner)
		if e.leader != nil {
			// Persist the provider's answer before waiting for a slow read.
			err = e.saveReceipt(id, ticket, *call, reply)
		}
		join()
		if err != nil {
			return nil, err
		}
		stop := false
		err = e.update(func(s *State) error {
			o := s.Operations[id]
			if o == nil || o.Ticket != ticket || o.Pending == nil {
				return ErrBusy
			}
			if e.leader != nil {
				if o.Receipt == nil {
					return ErrConflict
				}
				e.consume(s, o)
				stop = o.Status != "running"
				return nil
			}
			if !o.Until.After(e.now()) {
				o.set("uncertain", "lease_expired", e.now())
				stop = true
				return nil
			}
			e.applyReply(s, o, call.Action, reply)
			stop = o.Status != "running"
			return nil
		})
		if err != nil {
			return nil, err
		}
		if stop {
			return e.Get(id)
		}
	}
}

func (e *Engine) applyReply(s *State, o *Operation, action string, reply Reply) {
	if !valid(reply) {
		reply = problem("uncertain", "invalid_receipt")
	}
	if o.ArdiaPolicy != "" {
		if why := e.ownerRestriction(s, o); why != "" {
			o.set("uncertain", why, e.now())
			return
		}
		if o.Stage == "create" && !e.ownerCreation(o, reply) {
			o.set("uncertain", "create_unconfirmed", e.now())
			return
		}
	}
	if ardiaArchivePending(o) {
		if !e.archiveConfirmed(s, o, action, reply) {
			o.set("uncertain", "archive_unconfirmed", e.now())
			return
		}
	} else if ardiaPending(o) && !e.ardiaPrepared(s, o, action, reply) {
		if e.advanceAttachment(s, o, action, reply) {
			return
		}
		// A refused Git probe names the missing proof, not a result of the
		// requested command. Keep the pending turn, including across reads.
		if o.Task != nil && reply.Status == "failed" && reply.Reason == "probe_revision" {
			reply = problem("uncertain", "probe_revision")
		} else if reply.Status != "uncertain" || reply.Reason == "" {
			reply = problem("uncertain", "turn_unconfirmed")
		}
		o.set("uncertain", reply.Reason, e.now())
		return
	}
	if action == "check_recovery" && reply.Status != "ok" &&
		!(reply.Status == "blocked" && reply.Reason == "interrupted_run" &&
			reply.ExternalID == o.Pending.ExternalID && reply.EnvironmentID == o.Pending.EnvironmentID &&
			reply.BootID == s.Machines[o.Name].BootID) {
		reply = problem("uncertain", "followup_unconfirmed")
	}
	if strings.HasPrefix(action, "check_") && action != "check_archive" && action != "check_recovery" &&
		(reply.Status != "ok" || reply.ExternalID == "" || reply.ExternalID != o.Pending.ExternalID) {
		reply = problem("uncertain", "turn_unconfirmed")
	}
	if action == "check_archive" && (reply.ExternalID == "" || reply.ExternalID != o.Pending.ExternalID ||
		!(reply.Status == "ok" && reply.Reason == "archived" ||
			o.Provider == "anthropic" && reply.Status == "blocked" && reply.Reason == "archive_manual")) {
		reply = problem("uncertain", "archive_unconfirmed")
	}
	unsent := action == "lookup" && o.Pending.Action == "create" && (e.codexClient(o) || o.ArdiaPolicy != "" && o.Stage == "create") &&
		reply.Status == "failed" && reply.Reason == "not_created" && reply.ExternalID == "" &&
		reply.EnvironmentID == "" && reply.BootID == "" && !reply.Verified
	if action == "lookup" && !unsent && (reply.Reason == "archived" || reply.Status != "ok" || reply.ExternalID == "" || o.Pending.Action == "adopt" && !e.Simulated && reply.Reason != "adopted") {
		reply = problem("uncertain", "lookup_inconclusive")
	}
	// The terminal has already received the revision task. A verification
	// failure cannot decide its outcome or clear the intent needed to resume.
	if o.Task != nil && action == "verify" {
		m := s.Machines[o.Name]
		switch {
		case reply.Status != "ok":
			reply = problem("uncertain", reply.Reason)
		case !reply.Verified || reply.ExternalID == "" || reply.EnvironmentID == "" || reply.BootID == "":
			reply = problem("uncertain", "invalid_receipt")
		case m == nil || reply.BootID != m.BootID:
			reply = problem("uncertain", "identity_mismatch")
		}
	}
	e.accept(s, o, reply)
	if m := s.Machines[o.Name]; action == "check_verify" && m != nil && o.Pending == nil && o.Status == "running" {
		// The proof was found by reading an earlier turn. It is no newer than that.
		if at, ok := o.sent("verify"); ok {
			m.Observed = at
		}
	}
	if action == "lookup" && o.Status == "running" {
		e.reserve(s, o)
	}
}

func stepID(o *Operation, stage string) string {
	return "step-" + hash([]any{o.ID, stage, o.Generation})
}

func (e *Engine) next(s *State, o *Operation) *Call {
	now := e.now()
	m := s.Machines[o.Name]
	for o.Index < len(o.Steps) {
		stage := o.Steps[o.Index]
		if !isPreflight(stage) && e.waitForExecutor(s, o) {
			return nil
		}
		o.Stage = stage
		switch stage {
		case recoverIfRebooted:
			// Only the transaction accepting wake can authorize a repair.
			o.set("blocked", "wake_proof_required", now)
			return nil
		case "drain":
			m.Phase = "draining"
		case "mesh", "mesh-reconcile", "mesh-verify", "mesh-expire", "revoke":
			if c := e.nextEdge(s, o); c != nil {
				return c
			}
			e.closeMesh(s, o)
			if o.Status != "running" {
				return nil
			}
			if stage == "mesh" {
				m.Phase = "ready"
				if m.Provider == "openai" && (!e.Simulated || turnOperation(o)) {
					m.Phase = "task_verified"
				}
				m.Reason = ""
			}
		default:
			// The Anthropic journal keys effects by request ID, including across stages.
			c := &Call{Task: o.Task.wire(), Version: 1, ID: stepID(o, stage), Action: stage, Endpoint: &m.Endpoint, Target: m.Target, Profile: &o.Resolved}
			if stage == "destroy" && e.ardiaRetirement(o) {
				if j, ok := archiveJob(s, o); ok {
					c.ID = e.archiveID(o, *c, j)
					if r := e.archiveRecord(s, o, c); r == nil || r.Archive != "" || r.ArchiveProof != "" {
						o.set("blocked", "archive_not_approved", now)
						return nil
					}
				}
			}
			if stage == "bootstrap" && e.ardiaTurn(o) {
				c.ID = e.ardiaID(o, *c)
				if !e.ardiaApproved(s, o, c) {
					o.set("blocked", "terminal_not_approved", now)
					return nil
				}
			}
			if isWarmRepair(o) {
				c.BootID = m.BootID
			}
			if stage == "integrations" {
				if m.BootID == "" && !e.Simulated {
					o.set("blocked", "boot_identity_required", now)
					return nil
				}
				c.BootID = m.BootID
			}
			if !o.FaultUsed && o.Fault != "" && !isPreflight(stage) && (o.Fault != "identity" || stage == "verify" || stage == "observe") {
				o.FaultUsed = true
				c.Fault = o.Fault
			}
			return c
		}
		o.Index++
	}
	o.complete(m, now)
	return nil
}

func (o *Operation) complete(m *Machine, now time.Time) {
	o.Stage = "done"
	if (o.DispatchPolicy != "" && o.Action == "create" || o.WakePolicy != "" && o.Action == "verify") && m != nil && m.Phase == "ready" {
		o.DispatchIdentity = hash(jobIdentity(m, o.JobID))
	}
	o.set("completed", "", now)
}

func (e *Engine) nextEdge(s *State, o *Operation) *Call {
	m := s.Machines[o.Name]
	if o.Stage == "mesh" && m.Profile.Peers != "" && !e.allowed(m) {
		o.set("blocked", "identity_approval_required", e.now())
		return nil
	}
	desired := e.desired(s)
	now := e.now()
	if o.Stage != "mesh-verify" {
		for _, k := range cutOrder(s, o.Name) {
			l := s.Links[k]
			if !isMesh(o.Action) && !related(l, o.Name) {
				continue
			}
			if o.DeferredCuts[k] || l.CancellationPending && e.waits(s, o, l) {
				continue
			}
			want, ok := desired[k]
			// The grant is a hard upper bound. Never let a quiet peer or a
			// failed refresh extend it, and never manufacture a new grant.
			if l.CancellationPending || !l.Expires.After(now.Add(time.Minute)) {
				c := edgeCall(o, "revoke", l)
				return &c
			}
			if o.Stage == "mesh-expire" {
				continue
			}
			if !ok && o.Stage != "revoke" && e.hold(s, l) {
				continue
			}
			if o.Stage == "revoke" || !ok || l.Source != want.Source || l.Destination != want.Destination {
				c := edgeCall(o, "revoke", l)
				return &c
			}
		}
	}
	if len(o.DeferredCuts) > 0 && !isMesh(o.Action) {
		// All other cuts have been attempted. Retry pending cancellations
		// only on a new pass, before relinking or destroying the machine.
		o.DeferredCuts = nil
		o.set("blocked", "cancellation_unconfirmed", now)
		return nil
	}
	if o.Stage == "revoke" || o.Stage == "mesh-expire" {
		return nil
	}
	for _, k := range slices.Sorted(maps.Keys(desired)) {
		want := desired[k]
		if !isMesh(o.Action) && !related(want, o.Name) {
			continue
		}
		l := s.Links[k]
		if o.DeferredCuts[k] || e.waits(s, o, l) {
			continue
		}
		if l.CancellationPending {
			o.set("blocked", "cancellation_unconfirmed", now)
			return nil
		}
		action := e.repairAction(l, now)
		if o.Stage == "mesh-verify" || o.BootChanged && !l.Verified && l.Scope != "" && l.Expires.After(now.Add(time.Minute)) {
			if o.Checked[k] && fresh(l, want, now) {
				continue
			}
			action = "verify"
		} else if fresh(l, want, now) {
			if o.Checked[k] || !e.renewSoon(l, now) {
				continue
			}
			action = "renew"
		}
		c := edgeCall(o, action, want)
		return &c
	}
	return nil
}

func (e *Engine) accept(s *State, o *Operation, r Reply) {
	c := o.Pending
	now := e.now()
	m := s.Machines[o.Name]
	presence := c.Action == "observe" && e.presenceMembers(s)[m.Name] == m.Generation
	if presence {
		r = presenceReply(c, m, r, now)
	}
	if isPreflight(c.Action) {
		e.acceptPreflight(s, o, r)
		return
	}
	if c.Action == "destroy" && m.Managed && r.ExternalID != "" && r.ExternalID == m.ExternalID &&
		(m.Provider == "anthropic" || m.Provider == "openai") &&
		(r.Reason == "archived" && r.Status == "ok" || r.Status == "blocked" && r.Reason == "archive_manual") {
		m.Phase = "cleanup_pending"
		m.Reason = r.Reason
		o.Stage = "cleanup_pending"
		o.Pending = nil
		o.set("blocked", r.Reason, now)
		return
	}
	if c.Source != nil && e.isolateEdge(s, o, r) {
		return
	}
	if r.Status == "uncertain" {
		o.set("uncertain", r.Reason, now)
		return
	}
	if r.Status != "ok" {
		o.Pending = nil
		if c.Source != nil {
			if c.Action == "renew" && r.Status == "blocked" && r.Reason == "grant_limits_renewal" {
				// The adapter performed no rotation. Keep the existing proof only
				// until the recorded cutoff. Other directions still need attention.
				key := edgeKey(*c.Source, *c.Destination)
				l := s.Links[key]
				l.RenewalLimited = true
				s.Links[key] = l
				o.Warnings = append(o.Warnings, "grant_limits_renewal:"+key)
				return
			}
			if c.Action == "verify" || c.Action == "renew" {
				l := s.Links[edgeKey(*c.Source, *c.Destination)]
				if l.Scope != "" {
					l.Verified = false
					s.Links[edgeKey(l.Source, l.Destination)] = l
				}
			}
		} else if c.Action == "create" || c.Action == "adopt" {
			if r.ExternalID != "" && c.Action == "create" {
				o.Pending = c
				o.set("uncertain", "partial_creation", now)
				return
			}
			delete(s.Machines, o.Name)
			s.Generations[o.Name]--
		} else if c.Action == "observe" {
			if r.Reason == "t3_stopped" && (r.EnvironmentID != m.EnvironmentID || r.ExternalID != m.ExternalID || m.EnvironmentID == "") {
				r.Reason = "unverified_environment"
			}
			if m.Phase == "ready" {
				m.Phase = "degraded"
			}
			m.Reason = r.Reason
			m.Observed = now
			m.PresenceUntil = nil
			if presence && r.Reason == "t3_stopped" {
				m.PresenceUntil = &r.Expires
			}
			// A completed observation can report an unhealthy machine.
			o.set("failed", r.Reason, now)
			return
		} else {
			m.Phase = "blocked"
			m.Reason = r.Reason
		}
		if r.Reason == "" {
			r.Reason = "adapter_" + r.Status
		}
		o.set(r.Status, r.Reason, now)
		return
	}
	if c.Source != nil {
		key := edgeKey(*c.Source, *c.Destination)
		if !r.Verified || r.Reason == "verified_untracked_session" {
			o.set("uncertain", "unverified_link", now)
			return
		}
		if c.Action == "revoke" {
			if r.Reason == "revoked_work_finished" {
				o.Warnings = append(o.Warnings, r.Reason+":"+key)
			}
			delete(s.Links, key)
		} else {
			if c.Action == "renew" && !r.Expires.After(s.Links[key].Expires) {
				o.Pending = nil
				o.set("blocked", "renewal_not_extended", now)
				return
			}
			if !r.Expires.After(now.Add(time.Minute)) {
				s.Links[key] = Link{Source: *c.Source, Destination: *c.Destination, Scope: c.Scope, Checked: now, Expires: r.Expires}
				o.Pending = nil
				o.set("failed", "stale_link", now)
				return
			}
			if o.Checked == nil {
				o.Checked = map[string]bool{}
			}
			o.Checked[key] = true
			s.Links[key] = Link{Source: *c.Source, Destination: *c.Destination, Scope: c.Scope, Verified: true, Checked: now, Expires: r.Expires}
		}
		o.Pending = nil
		return
	}
	if c.Action == "create" || c.Action == "adopt" {
		if r.ExternalID == "" || m.ExternalID != "" && m.ExternalID != r.ExternalID {
			o.set("uncertain", "missing_identity", now)
			return
		}
		for name, other := range s.Machines {
			if name != m.Name && other.Provider == m.Provider && other.ExternalID == r.ExternalID {
				o.set("uncertain", "duplicate_identity", now)
				return
			}
		}
		m.ExternalID = r.ExternalID
		m.Phase = "provisioning"
	}
	if isWarmRepair(o) && (c.Action == "recover" || c.Action == "verify") &&
		(c.BootID != m.BootID || !presenceBound(c, m, r, now) ||
			c.Action == "recover" && r.Reason != "restarted" || c.Action == "verify" && r.Reason != "verified") {
		m.Phase = "quarantined"
		o.set("uncertain", "identity_mismatch", now)
		return
	}
	if !e.Simulated && m.Provider == "openai" && o.Action == "recover" && (c.Action == "recover" || c.Action == "verify") &&
		(r.ExternalID != m.ExternalID || r.EnvironmentID != m.EnvironmentID || r.BootID != m.BootID ||
			c.Action == "recover" && r.Reason != "alive" && r.Reason != "restarted") {
		m.Phase = "quarantined"
		o.set("uncertain", "identity_mismatch", now)
		return
	}
	if c.Action == "integrations" && (r.BootID != m.BootID || c.BootID != m.BootID) || r.ExternalID != "" && r.ExternalID != m.ExternalID || r.EnvironmentID != "" && m.EnvironmentID != "" && m.EnvironmentID != r.EnvironmentID {
		m.Phase = "quarantined"
		o.set("uncertain", "identity_mismatch", now)
		return
	}
	if m.Provider == "anthropic" && !e.acceptBoot(s, o, m, c.Action, r) {
		return
	}
	if r.EnvironmentID != "" {
		for name, other := range s.Machines {
			if name != m.Name && other.EnvironmentID == r.EnvironmentID {
				m.Phase = "quarantined"
				o.set("uncertain", "duplicate_environment", now)
				return
			}
		}
		m.EnvironmentID = r.EnvironmentID
	}
	if r.BootID != "" {
		m.BootID = r.BootID
	}
	switch c.Action {
	case "integrations":
		if !r.Verified || r.EnvironmentID == "" || r.EnvironmentID != m.EnvironmentID || r.ExternalID != m.ExternalID {
			m.Phase = "blocked"
			o.Pending = nil
			o.set("blocked", "integration_proof_required", now)
			return
		}
		// The integration verifier probes the live identity again, including
		// the boot. An operator may have spent minutes opening the channel
		// since the provider's earlier verify. Never refresh on a refusal.
		if r.BootID != "" && r.Reason == "verified" {
			m.Observed = now
		}
		m.Phase = "linking"
	case "verify", "observe":
		if !r.Verified || r.EnvironmentID == "" || r.ExternalID != m.ExternalID {
			if c.Action == "observe" {
				m.Observed = now
				if m.Phase == "ready" {
					m.Phase = "degraded"
				}
				m.Reason = r.Reason
				if m.Reason == "" {
					m.Reason = "unverified_environment"
				}
				o.Pending = nil
				o.set("failed", m.Reason, now)
				return
			}
			m.Phase = "blocked"
			o.Pending = nil
			o.set("blocked", "unverified_environment", now)
			return
		}
		m.Observed = now
		m.PresenceUntil = nil
		if presence || isWarmRepair(o) {
			m.PresenceUntil = &r.Expires
		}
		m.Reason = ""
		if c.Action == "verify" {
			m.Profile = o.Resolved
			m.Phase = "linking"
			if needsIntegration(m.Profile, m.Provider) {
				m.Phase = "integrating"
			}
		} else if m.Phase == "degraded" {
			m.Phase = "ready"
		}
	case "destroy", "remove":
		// Closing a cloud session never proves its release, whatever the reply
		// claims. That takes the operator or a separate check_release.
		if c.Action == "destroy" && cloud(m.Provider) && (!e.Simulated || r.Reason == "archived") {
			o.set("uncertain", "cleanup_unconfirmed", now)
			return
		}
		if !r.Verified && !(c.Action == "remove" && r.ExternalID == m.ExternalID && (r.Reason == "removed" || r.Reason == "not_adopted")) {
			o.set("uncertain", "cleanup_unconfirmed", now)
			return
		}
		delete(s.Machines, o.Name)
	case "bootstrap", "wake", "recover":
		m.Phase = "verifying"
	}
	o.Pending = nil
	o.Index++
}

// ConfirmRelease records a human observation, never a provider receipt. An
// uncertain destroy, an active link or a different generation cannot use it.
func (e *Engine) ConfirmRelease(id, external string, generation int) (*Operation, error) {
	if !idRE.MatchString(external) || generation < 1 {
		return nil, ErrInput
	}
	err := e.update(func(s *State) error {
		o := s.Operations[id]
		if o == nil {
			return ErrMissing
		}
		m := s.Machines[o.Name]
		if m == nil || !m.Managed || m.Phase != "cleanup_pending" || m.ExternalID != external ||
			m.Generation != generation || !idRE.MatchString(m.EnvironmentID) ||
			retirement(s, m) != o || duplicateResource(s, m) {
			return ErrConflict
		}
		if s.busy(m.Name) || hasRelatedLink(s, m.Name) {
			return ErrBusy
		}
		settleRetirement(s, o, m, "operator_confirmed_release", e.now())
		return nil
	})
	if err != nil {
		return nil, err
	}
	return e.Get(id)
}

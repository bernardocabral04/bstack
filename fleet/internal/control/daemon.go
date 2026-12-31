package control

import (
	"context"
	"errors"
	"maps"
	"slices"
	"time"

	"fleet/internal/store"
)

// Cover a six-machine reserve without scaling the optional work with the
// size of the inventory. All other receipts still get the normal first read.
const promotedProjectLimit = 6

// Only daemon observations can expire. Never infer ownership from a request
// ID: even a user-supplied "probe-..." has a durable idempotency guarantee.
func (s *State) supersededProbe(o *Operation) bool {
	if !o.AutomaticProbe || o.Action != "health" || o.JobID != "" || !slices.Equal(o.Steps, []string{"observe"}) {
		return false
	}
	m := s.Machines[o.Name]
	if m == nil || m.Generation != o.Generation {
		return true
	}
	// A later successful observation cannot clear evidence of foreign use.
	return o.Reason != "busy" && m.Observed.After(o.Created)
}

func (s *State) pruneProbes(now time.Time) {
	for id, o := range s.Operations {
		if terminal(o) && o.Pending == nil && o.Receipt == nil && s.supersededProbe(o) && now.Sub(lastEvent(o)) >= time.Hour {
			delete(s.Operations, id)
		}
	}
}

// A tick never retries an uncertain call. Only affirmative evidence of a
// stopped T3 can trigger an automatic repair of an existing instance.
func (e *Engine) Tick(ctx context.Context, owner string) error {
	err := e.update(func(s *State) error {
		now := e.now()
		s.pruneProbes(now)
		if e.Policy.Manager != nil {
			if e.leader == nil || owner != s.Owner {
				return ErrConflict
			}
			e.recoverQueue(s, now)
			return nil
		}
		if s.Owner != "" && s.Owner != owner && now.Sub(s.Heartbeat) < 90*time.Second {
			return ErrBusy
		}
		s.Owner = owner
		s.Heartbeat = now
		for _, o := range s.Operations {
			if o.Status == "running" && !o.Until.After(now) {
				if o.Pending != nil {
					o.set("uncertain", "interrupted", now)
				} else {
					o.set("queued", "interrupted", now)
				}
			}
		}
		return nil
	})
	if err != nil {
		return err
	}
	if e.Policy.Diagnostics != nil {
		return e.diagnosticPass(ctx)
	}
	s, err := e.Read()
	if err != nil {
		return err
	}
	// Recover prior admissions before unrelated pending operations can
	// stall the queue. The promoted scheduler must not rely on the previous
	// host's wall clock or need the original command to query a receipt.
	var follow []Job
	var due time.Time
	if e.leader != nil {
		for _, id := range slices.Sorted(maps.Keys(s.Jobs)) {
			j := s.Jobs[id]
			if j.active() && j.ReceiptID != "" && j.CheckedEpoch != e.leader.Epoch {
				r, err := e.QueryJob(ctx, "status", id)
				if err != nil {
					return err
				}
				// CheckedEpoch consumes the opportunity even if this pass
				// is interrupted. Allow each selected receipt a full second
				// to settle without adding one wait per job.
				if len(follow) < promotedProjectLimit && s.Leadership.Role == "standby" && e.followProject(j, r) {
					j.JobReply, j.CheckedEpoch = r, e.leader.Epoch
					follow = append(follow, j)
					due = time.Now().Add(time.Second)
				}
			}
		}
	}
	var queue []*Operation
	for _, o := range s.Operations {
		if o.Status == "queued" {
			queue = append(queue, o)
		}
		if o.Status == "running" {
			return nil
		}
	}
	slices.SortFunc(queue, func(a, b *Operation) int { return a.Created.Compare(b.Created) })
	for _, o := range queue {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		if _, err = e.drive(ctx, o.ID, false); err != nil {
			return err
		}
	}
	s, err = e.Read()
	if err != nil {
		return err
	}
	for i := range follow {
		follow[i].Updated = s.Jobs[follow[i].ID].Updated
	}
	head := s.warmHead()
	for _, id := range slices.Sorted(maps.Keys(s.Jobs)) {
		j := s.Jobs[id]
		interval := time.Minute
		if head.Queue != nil && j.Mode == "compute" && j.Status == "running" && warmMember(s, s.Machines[j.Name]) != nil {
			interval = 5 * time.Second
		}
		if j.active() && e.now().Sub(j.Updated) >= interval {
			if _, err = e.QueryJob(ctx, "status", id); err != nil {
				return err
			}
		}
	}
	// A pool client can disappear after verification but before recording a
	// job. Recover that local receipt even when the jobs table is empty.
	reap := len(s.Jobs) > 0 && (e.Simulated || e.Policy.CloudPool != nil)
	if p := e.Policy.CloudPool; p != nil && p.ResumeProvisioned {
		changed, err := e.dispatchProvisioned(ctx, s)
		if err != nil {
			return err
		}
		reap = reap || changed
	}
	if p := e.Policy.CloudPool; p != nil && p.turn() {
		changed, err := e.reconcileTurns(ctx, s)
		if err != nil {
			return err
		}
		reap = reap || changed
	}
	if reap {
		// Receipts may just have become terminal. Refresh again after
		// retirement so a stale health probe cannot target a removed VM.
		s, err = e.Read()
		if err != nil {
			return err
		}
		if err := e.reapCloud(ctx, s); err != nil {
			return err
		}
		s, err = e.Read()
		if err != nil {
			return err
		}
	}
	presence := e.presenceMembers(s)
	for _, name := range slices.Sorted(maps.Keys(s.Machines)) {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		m := s.Machines[name]
		if s.busy(name) || m.Phase != "ready" && m.Phase != "degraded" ||
			presence[name] != m.Generation && e.now().Sub(m.Observed) < 5*time.Minute {
			continue
		}
		op, err := e.submit(ctx, Request{ID: "probe-" + NewID(), Action: "health", Name: name, Generation: m.Generation}, false, true)
		if errors.Is(err, ErrBusy) {
			continue
		}
		if err != nil {
			return err
		}
		if op.Status == "failed" && op.Reason == "t3_stopped" && m.Profile.AutoRecover && warmMember(s, m) == nil {
			_, err = e.Submit(ctx, Request{ID: "repair-" + NewID(), Action: "recover", Name: name, Generation: m.Generation}, false)
			if err != nil && !errors.Is(err, ErrBusy) {
				return err
			}
		}
	}
	if err := e.dispatchWarmQueue(ctx, head); err != nil {
		return err
	}
	if err := e.meshPass(ctx); err != nil {
		return err
	}
	if e.Policy.Warm != nil && ctx.Err() == nil {
		if _, err := e.Warm(ctx, true); err != nil && !errors.Is(err, ErrBusy) && !errors.Is(err, ErrPolicy) {
			return err
		}
	}
	if err := e.releasePass(ctx); err != nil {
		return err
	}
	if err := e.resumeTurn(ctx); err != nil || len(follow) == 0 {
		return err
	}
	return e.confirmPromotedProjects(ctx, follow, due)
}

func (e *Engine) followProject(j Job, r JobReply) bool {
	w := e.Policy.Workloads
	// A lost submit reply can leave an accepted command marked uncertain.
	// Only the mandatory observation of that exact receipt can establish
	// that it is running. The optional pass can never submit the command.
	awaitingReply := j.Status == "uncertain" && j.ExitCode == nil &&
		(j.Reason == "unconfirmed_job" || j.Reason == "submission_pending")
	// A publishing source must finish its two-store commit. It cannot safely
	// abandon an optional write on the local observation deadline.
	return !e.Simulated && !e.source() && e.Policy.Protection == nil && j.ReceiptID != "" &&
		j.Mode == "compute" && j.ProjectSource != "" && j.ProjectRevocation == "" &&
		j.Authority == "" && w.Authority == nil && w.Recovery == nil && w.Compute.projects() &&
		!e.unconfirmedTurnDriver(w.Compute) && w.granted(j) && (j.Status == "running" || awaitingReply) &&
		r.JobIdentity == j.JobIdentity && r.Status == "running" && r.ExitCode == nil && (r.Reason == "" || r.Reason == "running")
}

// Wait once, outside the writer transaction and after normal queue work.
// Serial reads share a deadline. An exhausted budget is not a failed tick.
func (e *Engine) confirmPromotedProjects(ctx context.Context, jobs []Job, due time.Time) error {
	if left := time.Until(due); left > 0 {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(left):
		}
	}
	quick, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	for _, j := range jobs {
		if quick.Err() != nil {
			return ctx.Err()
		}
		if err := e.confirmPromotedProject(quick, j); err != nil {
			// A missed lock or an expired pre-write observation can wait
			// for the regular pass. Never suppress an uncertain commit.
			if err == store.ErrBusy || err == quick.Err() {
				return ctx.Err()
			}
			return err
		}
	}
	return ctx.Err()
}

// Each read needs its own approval and leadership check. An inconclusive
// reply must leave this job's original observation time unchanged.
func (e *Engine) confirmPromotedProject(ctx context.Context, expected Job) error {
	if !e.followProject(expected, expected.JobReply) {
		return ErrPolicy
	}
	// Avoid opening a second SQLite transaction when rechecking the file
	// under the writer lock. A new protection policy must fail comparison.
	policy := *e
	if policy.reload == nil {
		policy.reload = func() (*Engine, error) { return homePolicy(false) }
	}
	stillApproved := func() bool {
		current, err := policy.currentManager()
		return err == nil && current.Path == e.Path && !current.Simulated &&
			hash(current.Policy) == hash(e.Policy) && current.jobAllowed(expected)
	}
	if !stillApproved() {
		return ErrPolicy
	}
	s, err := e.readLocal(ctx)
	if err != nil {
		return err
	}
	if e.leader == nil || !e.leader.matches(s) || s.Leadership.Role != "standby" {
		return ErrConflict
	}
	if s.Jobs[expected.ID] != expected {
		return nil
	}
	// The SQLite read may have waited for a writer. Re-read the approval
	// before contacting the adapter, even when the job has not changed.
	if !stillApproved() {
		return ErrPolicy
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	// Use only the freshly approved compute driver, without any alternative
	// dispatch, cloud lookup or recovery path.
	r := callJob(ctx, expected, jobRequest{JobIdentity: expected.JobIdentity, Action: "status"}, e.Policy.Workloads.Compute.Path)
	if err := ctx.Err(); err != nil {
		return err
	}
	if r.Status != "succeeded" && r.Status != "failed" {
		return nil
	}
	if !stillApproved() {
		return ErrPolicy
	}
	record := func(s *State) error {
		if err := ctx.Err(); err != nil {
			return err
		}
		if s.Leadership.Role != "standby" {
			return ErrConflict
		}
		// A client may have revoked or reconciled the job during the read.
		if s.Jobs[expected.ID] == expected {
			if !stillApproved() {
				return ErrPolicy
			}
			expected.JobReply, expected.Updated = r, e.now()
			s.Jobs[expected.ID] = expected
		}
		return nil
	}
	// In rollback-journal mode a reader can block COMMIT even after BEGIN
	// IMMEDIATE. Wait for those readers before the final policy check.
	return store.UpdateExclusiveContext(ctx, e.Path, e.mutation(record, false, false))
}

func (e *Engine) Daemon(ctx context.Context, once bool) error {
	if e.Policy.Manager != nil {
		if err := e.settle(); err != nil {
			return err
		}
		return e.manage(ctx, once, false)
	}
	if err := legacyTransport(); err != nil {
		return err
	}
	if err := legacyRenewal(); err != nil {
		return err
	}
	owner := NewID()
	defer func() {
		_ = e.update(func(s *State) error {
			if s.Owner == owner {
				s.Owner = ""
			}
			return nil
		})
	}()
	for {
		if !e.Simulated {
			current, err := Home(false)
			if err != nil {
				return err
			}
			if current.Policy.Manager != nil {
				return ErrPolicy
			}
			e.Policy = current.Policy
		}
		if err := e.Tick(ctx, owner); err != nil {
			if ctx.Err() != nil {
				return nil
			}
			return err
		}
		if once {
			return nil
		}
		select {
		case <-ctx.Done():
			return nil
		case <-time.After(30 * time.Second):
		}
	}
}

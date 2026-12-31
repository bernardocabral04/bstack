package control

import (
	"context"
	"errors"
	"os"
	"slices"
	"time"

	"fleet/internal/fleet"
)

// Recover commands from current policy, never from untrusted journal text.
// A project ticket pins exactly the generations approved at enqueue time.
type WarmTicket struct {
	Order         uint64   `json:"order"`
	Policy        string   `json:"policy"`
	ProjectGrants []string `json:"projectGrants,omitempty"`
}

const warmQueueLimit = 1024

func (e *Engine) warmQueuePolicy() string {
	p, w := e.Policy.CloudPool, e.Policy.Warm
	if p == nil || !p.UseWarm && !p.UseWarmProjects || !p.valid() || !w.Valid() || w.Profile != p.Profile || w.Drain || e.unconfirmedTurnDriver(e.Policy.Workloads.Compute) {
		return ""
	}
	if p.UseWarmProjects {
		d := e.Policy.Workloads.Compute
		if !d.projects() || e.Policy.Workloads.Authority != nil || !e.Simulated && (!pinned(d) || d.Mode != "automatic" || d.Limit < 1) {
			return ""
		}
	} else if !e.Simulated && !e.fixedCloudDriver() {
		return ""
	}
	if a := e.Policy.Workloads.Authority; a != nil && !a.pinned() {
		return ""
	}
	if e.livePolicy {
		home, err := os.UserHomeDir()
		if err != nil || os.Getenv("AGENT_HOME_FLEET_BRIDGE") != "" {
			return ""
		}
		inv, err := fleet.ActiveInventory(home)
		if err != nil || inv == nil || inv.Local == "" || inv.Roles == nil {
			return ""
		}
		pools, err := fleet.LoadMachinePools(home, *inv)
		cloud, ok := pools.Pools["cloud"]
		if err != nil || !ok || len(cloud.Members) != 0 {
			return ""
		}
	}
	profile, bad, err := e.warmProfile(w)
	if err != nil || len(bad) != 0 {
		return ""
	}
	return hash([]any{"warm-queue-v1", e.wakePolicy(), profile.Digest, e.Policy.Budget})
}

func (s State) warmHead() Job {
	var head Job
	for _, j := range s.Jobs {
		if j.Queue != nil && (head.Queue == nil || j.Queue.Order < head.Queue.Order) {
			head = j
		}
	}
	return head
}

func (t WarmTicket) same(other WarmTicket) bool {
	return t.Order == other.Order && t.Policy == other.Policy && slices.Equal(t.ProjectGrants, other.ProjectGrants)
}

// ReceiptID is allocated on dispatch, after the generation has been chosen.
func projectGrant(j Job) string {
	id := j.JobIdentity
	id.ReceiptID = ""
	return hash([]any{"warm-project-grant-v1", id, j.Profile, j.ProjectSource, j.Intent})
}

// A temporarily busy or stale slot can become ready. A replacement generation
// or a newly granted target must never inherit an old pending project.
func (e *Engine) projectGrants(s *State, id, profile string, args []string) []string {
	var grants []string
	w := e.Policy.Warm
	ops, _ := w.warmCreations(s)
	for _, o := range ops {
		m := warmOwned(s, o)
		if m == nil || o.Status != "completed" || m.Profile.Name != profile ||
			!e.now().Before(warmBorn(o).Add(time.Duration(w.MaxAgeSeconds-w.RetireBeforeSeconds)*time.Second)) ||
			!e.profileApproved(s, m) || e.warmTaint(s, m) != "" {
			continue
		}
		j := Job{Mode: "compute", Profile: profile, ProjectSource: args[2][7:], Intent: cloudIntent(profile, m.Name, args),
			JobReply: JobReply{JobIdentity: jobIdentity(m, id)}}
		if e.Policy.Workloads.granted(j) {
			grants = append(grants, projectGrant(j))
		}
	}
	slices.Sort(grants)
	return slices.Compact(grants)
}

func (j Job) validWaiting() bool {
	if j.Queue == nil {
		return false
	}
	if grants := j.Queue.ProjectGrants; len(grants) > 0 {
		if len(grants) > 100 || !journalHash.MatchString(j.Intent) || j.Intent == cloudIntent(j.Profile, "", []string{firstTask}) {
			return false
		}
		for i, grant := range grants {
			if !journalHash.MatchString(grant) || i > 0 && grants[i-1] >= grant {
				return false
			}
		}
	} else if j.Intent != cloudIntent(j.Profile, "", []string{firstTask}) {
		return false
	}
	return j.Status == "queued" && j.Mode == "compute" && nameRE.MatchString(j.Profile) &&
		j.Queue.Order > 0 && journalHash.MatchString(j.Queue.Policy) &&
		j.JobReply == (JobReply{JobIdentity: JobIdentity{Version: 1, ID: j.ID}, Status: "queued"}) &&
		j.ProjectSource == "" && j.ProjectRevocation == "" &&
		j.ProjectClosed == "" && j.Authority == "" && j.CheckedEpoch == 0 && !j.Updated.IsZero()
}

// EnqueueWarm delegates admission to the daemon, even if a candidate is
// available now. A timeout ends observation, never the durable request.
func (e *Engine) EnqueueWarm(ctx context.Context, id string, args []string, dry bool, until time.Time) (any, error) {
	if !idRE.MatchString(id) || !slices.Equal(args, []string{firstTask}) && !projectCommand(args) {
		return nil, ErrInput
	}
	policy := e.warmQueuePolicy()
	if policy == "" || !e.Policy.CloudPool.allows(args) || e.Policy.CloudPool.UseWarmProjects != projectCommand(args) {
		return nil, ErrPolicy
	}
	profile := e.Policy.CloudPool.Profile
	var reply JobReply
	enroll := func(s *State) error {
		if j, ok := s.Jobs[id]; ok {
			if j.Intent != cloudIntent(profile, j.Name, args) || j.Queue != nil && j.Queue.Policy != policy {
				return ErrConflict
			}
			reply = j.JobReply
			return nil
		}
		if s.Operations[provisionID(id)] != nil {
			return ErrConflict
		}
		var grants []string
		if projectCommand(args) {
			grants = e.projectGrants(s, id, profile, args)
			if len(grants) == 0 || len(grants) > 100 {
				return ErrPolicy
			}
		}
		var last uint64
		count := 0
		for _, j := range s.Jobs {
			if j.Queue != nil {
				count++
				last = max(last, j.Queue.Order)
			}
		}
		if count >= warmQueueLimit || last == ^uint64(0) {
			return ErrBusy
		}
		if !e.admissionPolicyCurrent(s) {
			return ErrPolicy
		}
		reply = JobReply{JobIdentity: JobIdentity{Version: 1, ID: id}, Status: "queued"}
		if !dry {
			if s.Jobs == nil {
				s.Jobs = map[string]Job{}
			}
			s.Jobs[id] = Job{JobReply: reply, Mode: "compute", Profile: profile, Intent: cloudIntent(profile, "", args),
				Updated: e.now(), Queue: &WarmTicket{Order: last + 1, Policy: policy, ProjectGrants: grants}}
		}
		return nil
	}
	if dry {
		s, err := e.Read()
		if err != nil {
			return nil, err
		}
		if err = enroll(s); err != nil {
			return nil, err
		}
		if _, ok := s.Jobs[id]; ok {
			return reply, nil
		}
		return Plan{Request: Request{ID: id, Action: "enqueue", Profile: profile, Provider: "anthropic"}, Steps: []string{"wait_warm", "compute"}}, nil
	}
	if err := e.update(enroll); err != nil {
		return nil, err
	}
	for reply.Status == "queued" && waitForJobPoll(ctx, until) {
		s, err := e.Read()
		if err != nil {
			return nil, err
		}
		j, ok := s.Jobs[id]
		if !ok || j.Intent != cloudIntent(profile, j.Name, args) {
			return nil, ErrConflict
		}
		reply = j.JobReply
	}
	if !until.IsZero() && reply.Status == "running" {
		return e.WaitJob(ctx, reply, until)
	}
	return reply, nil
}

func (j *Job) stopWaiting(reason string, now time.Time) {
	j.Queue = nil
	j.Status, j.Reason, j.Updated = "blocked", reason, now
}

// CancelWarm only withdraws an undispatched ticket. Admission wins atomically
// or the ticket becomes terminal before any receipt or machine is allocated.
func (e *Engine) CancelWarm(id string) (JobReply, error) {
	if !idRE.MatchString(id) {
		return JobReply{}, ErrInput
	}
	var reply JobReply
	err := e.update(func(s *State) error {
		j, ok := s.Jobs[id]
		if !ok {
			return ErrMissing
		}
		if j.Queue == nil {
			if j.Name != "" || j.Status != "blocked" || j.Reason != "queue_cancelled" {
				return ErrConflict
			}
		} else {
			j.stopWaiting("queue_cancelled", e.now())
			s.Jobs[id] = j
		}
		reply = j.JobReply
		return nil
	})
	return reply, err
}

// One FIFO admission per pass. The writer transaction rechecks the head,
// current policy and candidate. A lost submit is never converted to a ticket.
func (e *Engine) dispatchWarmQueue(ctx context.Context, head Job) error {
	if head.Queue == nil {
		return nil
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	current, err := e.cloudCurrent(e.Policy.CloudPool)
	if errors.Is(err, ErrPolicy) {
		return nil
	}
	if err != nil {
		return err
	}
	worker := *current
	worker.leader = e.leader
	args := []string{firstTask}
	if len(head.Queue.ProjectGrants) > 0 {
		args = nil
		if p := worker.Policy.CloudPool; p != nil && p.UseWarmProjects && worker.warmQueuePolicy() == head.Queue.Policy {
			for _, cmd := range p.Commands {
				if head.Intent == cloudIntent(head.Profile, "", cmd) {
					args = cmd
					break
				}
			}
		}
		if args == nil {
			// No command can be reconstructed after withdrawal. Only the
			// elected writer may retire the unchanged, still waiting head.
			return worker.update(func(s *State) error {
				old := s.warmHead()
				if old.ID == head.ID && old.Queue.same(*head.Queue) && old.Intent == head.Intent && worker.admissionPolicyCurrent(s) {
					old.stopWaiting("dispatch_withdrawn", worker.now())
					s.Jobs[old.ID] = old
				}
				return nil
			})
		}
	}
	_, err = worker.admitJob(ctx, "compute", head.Profile, "", head.ID, args, true, head.Queue)
	if errors.Is(err, ErrBusy) || errors.Is(err, ErrPolicy) {
		return nil
	}
	return err
}

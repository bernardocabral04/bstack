package control

import (
	"context"
	"slices"
	"strings"
	"time"
)

// Only a verified single-use task, or a revision check with a sealed definitive
// result, can recover its archive. Previously issued destroys and
// operator-initiated retirements keep their own contract.
const ardiaArchiveCapability = "ardia-check-archive-v1"

func ardiaArchivePending(o *Operation) bool {
	return o != nil && o.Pending != nil && strings.HasPrefix(o.Pending.ID, "archive-")
}

func (e *Engine) ardiaRetirement(o *Operation) bool {
	return !e.Simulated && o != nil && o.Action == "destroy" && o.Provider == "openai" &&
		!e.codexClient(o) && strings.HasPrefix(o.ID, "release-") &&
		slices.Contains(e.Policy.Providers["openai"].Supports, ardiaCapability) &&
		slices.Contains(e.Policy.Providers["openai"].Supports, ardiaArchiveCapability)
}

// A revision check may end in a definitive refusal. Its sealed receipt closes
// the task as well as a success does. An unsealed failure still cannot.
func archivable(s *State, j Job) bool {
	op := s.Operations[provisionID(j.ID)]
	if op != nil && op.Task != nil {
		return j.Check != nil && j.validRevision() && sameRevision(&j.Check.RevisionCheck, op.Task)
	}
	return j.Check == nil && j.Status == "succeeded" && j.Reason == "task_verified" && journalHash.MatchString(j.ReceiptID)
}

func archiveJob(s *State, o *Operation) (Job, bool) {
	for id, j := range s.Jobs {
		if j.Name == o.Name && j.Generation == o.Generation && j.ID == id && o.ID == "release-"+hash(id) &&
			archivable(s, j) && cloudOwner(s, j) {
			return j, true
		}
	}
	return Job{}, false
}

func (e *Engine) archiveID(o *Operation, c Call, j Job) string {
	c.ID = stepID(o, "destroy")
	return "archive-" + hash([]any{ardiaArchiveCapability, e.Policy.CloudPool, e.Policy.Providers["openai"],
		e.Policy.Budget, j.JobIdentity, j.Intent, j.Adapter, o.Steps, o.Index, o.Resolved.Digest, c})
}

func (e *Engine) archiveRecord(s *State, o *Operation, c *Call) *turnRecord {
	if !e.ardiaRetirement(o) || c == nil || c.Action != "destroy" || c.Source != nil || c.Destination != nil ||
		c.Endpoint == nil || c.Profile == nil || o.Stage != "destroy" || o.Index < 0 || o.Index >= len(o.Steps) || o.Steps[o.Index] != o.Stage {
		return nil
	}
	j, ok := archiveJob(s, o)
	m := s.Machines[o.Name]
	if !ok || m == nil || m.Phase != "draining" || m.Endpoint != *c.Endpoint || m.Target != c.Target ||
		s.Generations[o.Name] != o.Generation || hash(m.Profile) != hash(o.Resolved) || hash(*c.Profile) != hash(m.Profile) ||
		c.ID != e.archiveID(o, *c, j) {
		return nil
	}
	op := s.Operations[provisionID(j.ID)]
	current, err := e.cloudCurrent(e.Policy.CloudPool)
	if err != nil || !current.ardiaTurn(op) || !current.ardiaRetirement(o) ||
		c.ID != current.archiveID(o, *c, j) || !current.turnAllowed(s, j) {
		return nil
	}
	r := readTurn(op)
	if r == nil || r.External != j.External || r.Prep == nil || r.Prep.Boot != j.Boot || r.Prep.Environment != j.Environment ||
		!r.runs(op.Task) || !turnPinned(current.Policy.Providers["openai"].Supports, r) {
		return nil
	}
	return r
}

// The same archive proof is written before the click and retained after
// confirmation. Neither a claimed success nor an empty journal can release a VM.
func (e *Engine) archiveConfirmed(s *State, o *Operation, action string, reply Reply) bool {
	if (action != "destroy" && action != "check_archive") || reply.Status != "ok" || reply.Reason != "archived" ||
		reply.Verified || !reply.Expires.IsZero() || reply.EnvironmentID != "" || reply.BootID != "" || reply.ProbeID != "" ||
		o.Pending.Endpoint == nil || reply.ExternalID != o.Pending.ExternalID {
		return false
	}
	r := e.archiveRecord(s, o, o.Pending)
	return r != nil && r.Archive == "done" && journalHash.MatchString(r.ArchiveProof)
}

// The job is already durable. A timeout only ends observation of its cleanup.
func (e *Engine) waitArchive(ctx context.Context, o *Operation, until time.Time) (*Operation, error) {
	for e.ardiaRetirement(o) && ctx.Err() == nil {
		var err error
		switch {
		case o.Status == "running" || o.Status == "queued":
			if !waitForJobPoll(ctx, until) {
				return o, nil
			}
			o, err = e.Get(o.ID)
		case ardiaWaiting(o):
			if !waitForTurn(ctx, until) {
				return o, nil
			}
			last := o
			o, err = e.followArdia(ctx, last)
			if err == nil && ardiaWaiting(o) && len(o.Events) == len(last.Events) {
				return o, nil
			}
		default:
			return o, nil
		}
		if err != nil {
			return nil, err
		}
	}
	return o, nil
}

package control

import (
	"context"
	"slices"
	"strings"
)

// Only this transport can inspect the terminal attached to a Codex task.
// The approved driver can be a private bridge, so its filename proves nothing.
const ardiaCapability = "ardia-check-bootstrap-v1"
const ardiaChecks = 3

func ardiaPending(o *Operation) bool {
	return o != nil && o.Pending != nil && (strings.HasPrefix(o.Pending.ID, "ardia-") || ardiaArchivePending(o))
}

func (e *Engine) ardiaTurn(o *Operation) bool {
	return !e.Simulated && turnOperation(o) && !e.codexClient(o) &&
		slices.Contains(e.Policy.Providers["openai"].Supports, ardiaCapability)
}

// Commit the transport, approvals and complete request before the first
// attempt. A later policy change cannot opt a historical request in, or turn
// an inspection into a submission through the official CLI.
func (e *Engine) ardiaID(o *Operation, c Call) string {
	c.ID = stepID(o, "bootstrap")
	return "ardia-" + hash([]any{ardiaCapability, e.Policy.CloudPool, e.Policy.Providers["openai"],
		e.Policy.Budget, o.JobIntent, o.Steps, o.Index, o.Resolved.Digest, c})
}

func (e *Engine) ardiaBound(o *Operation, c *Call) bool {
	return e.ardiaTurn(o) && c != nil && c.Endpoint != nil && c.Profile != nil &&
		c.Action == "bootstrap" && c.Source == nil && c.Destination == nil &&
		o.Stage == "bootstrap" && o.Index >= 0 && o.Index < len(o.Steps) && o.Steps[o.Index] == o.Stage &&
		c.ID == e.ardiaID(o, *c)
}

func (e *Engine) ardiaApproved(s *State, o *Operation, c *Call) bool {
	if ardiaArchivePending(o) {
		r := e.archiveRecord(s, o, c)
		return r != nil && (r.Archive == "sending" || r.Archive == "done") && journalHash.MatchString(r.ArchiveProof)
	}
	return e.ardiaRecord(s, o, c) != nil
}

// Recheck both the reservation and the private create journal. In particular
// a promoted manager without the original terminal evidence cannot take over.
func (e *Engine) ardiaRecord(s *State, o *Operation, c *Call) *turnRecord {
	if !e.ardiaBound(o, c) {
		return nil
	}
	p, m := e.Policy.CloudPool, s.Machines[o.Name]
	if p == nil || !p.valid() || !p.turn() || p.Profile != o.Profile || p.Profile != o.Resolved.Name ||
		o.Name != DefaultName("cloud", o.JobID) || s.Generations[o.Name] != o.Generation ||
		m == nil || !m.Managed || m.Provider != "openai" || m.Name != o.Name || m.Generation != o.Generation ||
		m.Phase != "provisioning" || m.ExternalID == "" || m.Endpoint != *c.Endpoint ||
		m.Target != o.Target || m.Target != c.Target || hash(m.Profile) != hash(o.Resolved) ||
		hash(*c.Profile) != hash(o.Resolved) || !e.profileApproved(s, m) {
		return nil
	}
	current, err := e.cloudCurrent(p)
	if err != nil || !current.ardiaBound(o, c) || !current.profileApproved(s, m) || current.revisionObstacle(o) != "" {
		return nil
	}
	d := current.Policy.Providers["openai"]
	if d.Limit <= 0 || d.Cost == nil || *d.Cost != m.Cost || m.Cost != o.Cost ||
		len(current.turnObstacles(o.Resolved)) > 0 {
		return nil
	}
	if bad, _ := current.obstacles(o.Resolved, "openai"); len(bad) != 0 {
		return nil
	}
	r := readTurn(o)
	if r == nil || r.External != m.ExternalID || !r.runs(o.Task) || !turnPinned(d.Supports, r) {
		return nil
	}
	return r
}

// This receipt authorises the independent verify step, never a successful
// job on its own. A refusal also keeps the original pending intent.
func (e *Engine) ardiaPrepared(s *State, o *Operation, action string, reply Reply) bool {
	if o.Pending.Endpoint == nil || reply.Status != "ok" || reply.Reason != "prepared" ||
		reply.Verified || !reply.Expires.IsZero() || reply.ExternalID != o.Pending.ExternalID ||
		reply.EnvironmentID == "" || !journalHash.MatchString(reply.BootID) {
		return false
	}
	continuation := o.ArdiaPolicy != "" && slices.Contains(e.Policy.Providers["openai"].Supports, ardiaAttachmentCapability) &&
		(action == startAttached && o.Reason == startIssued && attachmentUsed(o) ||
			action == continueWait && o.Task != nil && o.Reason == waitIssued && !attachmentUsed(o))
	if !(action == "bootstrap" && reply.ProbeID == "" ||
		(action == "check_bootstrap" || continuation) && reply.ProbeID == o.Pending.ID) {
		return false
	}
	r := e.ardiaRecord(s, o, o.Pending)
	return r != nil && r.Prep != nil &&
		r.Prep.Environment == reply.EnvironmentID && r.Prep.Boot == reply.BootID
}

// ResumeTurnWait only suggests inspecting the original intent. A crash or
// lost reply can hide turn_unfinished. A live ticket still owns the request.
// The new claim must independently confirm the sealed pause before waiting.
func (e *Engine) ResumeTurnWait(o *Operation) bool {
	if !ardiaPending(o) || o.Task == nil || o.ArdiaPolicy == "" || o.ArdiaPolicy != e.ownerPolicy() ||
		!slices.Contains(e.Policy.Providers["openai"].Supports, ardiaAttachmentCapability) ||
		!e.ardiaBound(o, o.Pending) || attachmentUsed(o) {
		return false
	}
	switch o.Status {
	case "uncertain":
		return !identityConflict(o) && o.Reason != "manual_reconciliation_required"
	case "running":
		return o.Ticket != "" && !o.Until.IsZero() && !o.Until.After(e.now())
	}
	return false
}

// The event history follows the intent across restarts and elections. Count
// the original execution separately from at most three automatic reads.
func ardiaWaiting(o *Operation) bool {
	if !ardiaPending(o) || o.Status != "uncertain" || identityConflict(o) ||
		o.Reason == "manual_reconciliation_required" {
		return false
	}
	if ardiaArchivePending(o) {
		if o.Stage != "destroy" || o.Action != "destroy" || o.Provider != "openai" {
			return false
		}
	} else if !turnOperation(o) || o.Stage != "bootstrap" {
		return false
	}
	n := 0
	for _, ev := range o.Events {
		// In-ticket attachment evidence and the one-time start are part
		// of the same reconciliation attempt, never a new polling cycle.
		if ev.Stage == o.Stage && ev.Status == "running" && ev.Reason == "" {
			n++
		}
	}
	return n > 0 && n <= ardiaChecks
}

// Queue only the exact pending request seen by this waiter. Another client
// may have advanced to a different stage while the poll timer was running.
func (e *Engine) followArdia(ctx context.Context, previous *Operation) (*Operation, error) {
	queued := false
	err := e.update(func(s *State) error {
		o := s.Operations[previous.ID]
		if ardiaWaiting(o) && o.Pending.ID == previous.Pending.ID && len(o.Events) == len(previous.Events) &&
			e.ardiaApproved(s, o, o.Pending) && ctx.Err() == nil {
			o.set("queued", "turn_followup", e.now())
			queued = true
		}
		return nil
	})
	if err != nil {
		return nil, err
	}
	if !queued || e.Policy.Manager != nil && e.leader == nil {
		return e.Get(previous.ID)
	}
	return e.drive(ctx, previous.ID, false)
}

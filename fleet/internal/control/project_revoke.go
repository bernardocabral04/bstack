package control

import (
	"context"
	"slices"
)

const projectControlCapability = "revoke-project-v1"

// ProjectRevocationGrant authorizes only stopping and observing one admitted
// project. The map key is the request ID. It never grants access to job data.
type ProjectRevocationGrant struct {
	Name        string `json:"name"`
	Generation  int    `json:"generation"`
	Environment string `json:"environmentId"`
	External    string `json:"externalId"`
	Boot        string `json:"bootId"`
	ReceiptID   string `json:"receiptId"`
	Source      string `json:"sourceSha256"`
	Adapter     string `json:"adapterSha256"`
}

func (w Workloads) validProjectRevocations() bool {
	if len(w.ProjectRevocations) == 0 {
		return true
	}
	d := w.Compute
	if w.Authority != nil || w.Recovery != nil || d.Mode != "automatic" || !d.projects() ||
		!slices.Contains(d.Supports, projectControlCapability) || !journalHash.MatchString(d.SHA) {
		return false
	}
	seen := map[string]bool{}
	for id, g := range w.ProjectRevocations {
		if !idRE.MatchString(id) || !nameRE.MatchString(g.Name) || g.Generation < 1 ||
			!idRE.MatchString(g.Environment) || !idRE.MatchString(g.External) || !idRE.MatchString(g.Boot) ||
			!journalHash.MatchString(g.ReceiptID) || !journalHash.MatchString(g.Source) ||
			g.Adapter != d.SHA || seen[g.ReceiptID] {
			return false
		}
		seen[g.ReceiptID] = true
	}
	return true
}

func (j Job) revocationDigest() string {
	return hash([]any{projectControlCapability, j.JobIdentity, j.ProjectSource, j.Adapter, j.Intent})
}

func (j Job) validProjectRevocation() bool {
	if j.ProjectRevocation != "" {
		if j.Queue != nil || j.Mode != "compute" || j.Authority != "" || j.ProjectSource == "" || j.ReceiptID == "" ||
			!journalHash.MatchString(j.Adapter) || j.ProjectRevocation != j.revocationDigest() {
			return false
		}
	}
	if j.Reason == "revoked" || j.ProjectSource != "" && j.Reason == "expired" {
		return j.ProjectSource != "" && j.Status == "failed" && j.ExitCode == nil && (j.Reason != "revoked" || j.ProjectRevocation != "")
	}
	return true
}

func (e *Engine) projectControl(j Job) bool {
	w := e.Policy.Workloads
	g, ok := w.ProjectRevocations[j.ID]
	return ok && !e.Simulated && j.Mode == "compute" && j.Authority == "" && j.Queue == nil &&
		w.validProjectRevocations() && g == (ProjectRevocationGrant{Name: j.Name, Generation: j.Generation,
		Environment: j.Environment, External: j.External, Boot: j.Boot, ReceiptID: j.ReceiptID,
		Source: j.ProjectSource, Adapter: j.Adapter}) && pinned(w.Compute)
}

// RevokeProject records the sole owner's intent before contacting the executor.
// Subsequent callers, including a promoted coordinator, can only read status.
func (e *Engine) RevokeProject(ctx context.Context, id, receipt string) (JobReply, error) {
	if !idRE.MatchString(id) || !journalHash.MatchString(receipt) {
		return JobReply{}, ErrInput
	}
	var job Job
	send := false
	err := e.update(func(s *State) error {
		j, ok := s.Jobs[id]
		if !ok {
			return ErrMissing
		}
		if j.ReceiptID != receipt {
			return ErrConflict
		}
		if !e.projectControl(j) {
			return ErrPolicy
		}
		m := s.Machines[j.Name]
		if m == nil || m.Generation != j.Generation || m.ExternalID != j.External || m.EnvironmentID != j.Environment || m.BootID != j.Boot {
			return ErrConflict
		}
		if j.Reason == "submission_pending" || j.Reason == "starting" {
			return ErrBusy
		}
		if j.active() && j.ProjectRevocation == "" {
			j.ProjectRevocation = j.revocationDigest()
			j.Status, j.Reason = "uncertain", "revocation_unconfirmed"
			j.Updated = e.now()
			s.Jobs[id] = j
			send = true
		}
		job = j
		return nil
	})
	if err != nil {
		return JobReply{}, err
	}
	if !job.active() {
		return job.JobReply, nil
	}
	if !send {
		return e.QueryJob(ctx, "status", id)
	}
	return e.exchangeJob(ctx, job, "revoke-project", nil)
}

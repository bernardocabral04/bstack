package control

import (
	"context"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
)

const projectTask = "project-v1"

var objectID = regexp.MustCompile("^(?:[a-f0-9]{40}|[a-f0-9]{64})$")

// ProjectResult only crosses the client boundary. Do not copy local paths,
// patches or artifacts to the replicated job ledger.
type ProjectResult struct {
	Status    string `json:"status"`
	Reason    string `json:"reason,omitempty"`
	Path      string `json:"path,omitempty"`
	SHA       string `json:"sha256,omitempty"`
	Source    string `json:"sourceSha256,omitempty"`
	Patch     string `json:"patchSha256,omitempty"`
	Revision  string `json:"revision,omitempty"`
	Base      string `json:"baseTree,omitempty"`
	Tree      string `json:"tree,omitempty"`
	Changes   *int   `json:"changes,omitempty"`
	Artifacts *int   `json:"artifacts,omitempty"`
	Missing   *int   `json:"missing,omitempty"`
	Omitted   *int   `json:"omitted,omitempty"`
}

func (r *ProjectResult) valid(action, source string) bool {
	if r == nil {
		return false
	}
	switch r.Status {
	case "discarded":
		return action == "discard" && journalHash.MatchString(r.SHA) && *r == (ProjectResult{Status: r.Status, SHA: r.SHA})
	case "pending":
		return action == "collect" && *r == (ProjectResult{Status: r.Status})
	case "unavailable":
		if slices.Contains([]string{"supervisor_lost", "revoked", "expired"}, r.Reason) {
			return action == "collect" && journalHash.MatchString(r.SHA) && r.Source == source && journalHash.MatchString(source) &&
				*r == (ProjectResult{Status: r.Status, Reason: r.Reason, SHA: r.SHA, Source: r.Source})
		}
		return action == "collect" && reasonRE.MatchString(r.Reason) && *r == (ProjectResult{Status: r.Status, Reason: r.Reason})
	case "collected":
		for _, n := range []*int{r.Changes, r.Artifacts, r.Missing, r.Omitted} {
			if n == nil || *n < 0 {
				return false
			}
		}
		return action == "collect" && r.Reason == "" && filepath.IsAbs(r.Path) && filepath.Clean(r.Path) == r.Path && !strings.ContainsAny(r.Path, "\x00\n\r") &&
			journalHash.MatchString(r.SHA) && journalHash.MatchString(r.Patch) && r.Source == source && journalHash.MatchString(source) &&
			objectID.MatchString(r.Revision) && objectID.MatchString(r.Base) && objectID.MatchString(r.Tree) && len(r.Revision) == len(r.Base) && len(r.Tree) == len(r.Base)
	}
	return false
}

func (d Driver) projects() bool {
	return slices.Contains(d.Supports, projectTask) && slices.Contains(d.Supports, "receipt-v1")
}
func projectCommand(args []string) bool {
	return len(args) >= 4 && args[0] == projectTask && nameRE.MatchString(args[1]) &&
		strings.HasPrefix(args[2], "sha256:") && journalHash.MatchString(args[2][7:]) && args[3] != ""
}

func (e *Engine) projectSource(mode string, args []string) (string, error) {
	if mode != "compute" || len(args) == 0 || args[0] != projectTask {
		return "", nil
	}
	if !projectCommand(args) {
		return "", ErrInput
	}
	if !e.Policy.Workloads.Compute.projects() || e.Policy.Workloads.Authority != nil {
		return "", ErrPolicy
	}
	return args[2][7:], nil
}

func (e *Engine) projectResult(ctx context.Context, s *State, j Job, action string) (JobReply, error) {
	return e.projectResultWithLoss(ctx, s, j, action, "")
}

// DiscardLostProject requires a separate, explicit acknowledgement of the exact
// terminal loss declaration. Ordinary discard never accepts a missing archive.
func (e *Engine) DiscardLostProject(ctx context.Context, id, lossSHA string) (JobReply, error) {
	if !idRE.MatchString(id) || !journalHash.MatchString(lossSHA) {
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
	if s.Mirror != nil && s.Mirror.Site == "reserve" && !s.Mirror.Promoted {
		return JobReply{}, ErrBusy
	}
	return e.projectResultWithLoss(ctx, s, j, "discard", lossSHA)
}

func projectLossTerminal(r JobReply) bool {
	return r.Status == "failed" && slices.Contains([]string{"operator_resolved", "revoked", "expired"}, r.Reason) && r.ExitCode == nil
}

func (e *Engine) projectResultWithLoss(ctx context.Context, s *State, j Job, action, lossSHA string) (JobReply, error) {
	if j.active() {
		return JobReply{}, ErrBusy
	}
	if j.ProjectSource == "" || j.ReceiptID == "" || j.Authority != "" || e.Simulated || !e.Policy.Workloads.Compute.projects() || !e.jobAllowed(j) {
		return JobReply{}, ErrPolicy
	}
	m := s.Machines[j.Name]
	if m == nil || m.Generation != j.Generation || m.ExternalID != j.External || m.EnvironmentID != j.Environment || m.BootID != j.Boot || !e.profileApproved(s, m) {
		return JobReply{}, ErrConflict
	}
	lost := projectLossTerminal(j.JobReply)
	if lossSHA != "" && (!lost || j.ProjectClosed != "" && j.ProjectClosed != lossSHA) {
		return JobReply{}, ErrConflict
	}
	// A prior collect can have been lost. The adapter verifies its local copy
	// every time, including after a lost discard. Match both source and seal.
	got := e.invokeJob(ctx, j, jobRequest{JobIdentity: j.JobIdentity, Action: "collect"})
	if got.Result == nil {
		return got, nil
	}
	unknown := JobReply{JobIdentity: j.JobIdentity, Status: "uncertain", Reason: "result_unconfirmed"}
	if lost || projectLossTerminal(got) || slices.Contains([]string{"supervisor_lost", "revoked", "expired"}, got.Result.Reason) {
		expected := j.Reason
		if expected == "operator_resolved" {
			expected = "supervisor_lost"
		}
		if !lost || !projectLossTerminal(got) || got.Reason != j.Reason || got.Result.Status != "unavailable" || got.Result.Reason != expected ||
			j.ProjectClosed != "" && got.Result.SHA != j.ProjectClosed {
			return unknown, nil
		}
		if action == "collect" {
			return got, nil
		}
		if lossSHA == "" {
			return JobReply{}, ErrInput
		}
		if lossSHA != got.Result.SHA {
			return JobReply{}, ErrConflict
		}
	} else if action == "collect" || got.Result.Status != "collected" {
		return got, nil
	}
	ended := e.invokeJob(ctx, j, jobRequest{JobIdentity: j.JobIdentity, Action: "discard", LossSHA: lossSHA})
	if ended.Result != nil && (ended.Result.SHA != got.Result.SHA || lost != projectLossTerminal(ended) || lost && ended.Reason != j.Reason) {
		return unknown, nil
	}
	if ended.Result != nil {
		err := e.update(func(s *State) error {
			current, ok := s.Jobs[j.ID]
			if !ok || current.JobIdentity != j.JobIdentity || current.Intent != j.Intent || current.active() ||
				current.ProjectSource != j.ProjectSource || lost != projectLossTerminal(current.JobReply) || current.ProjectRevocation != j.ProjectRevocation || lost && current.Reason != j.Reason ||
				current.ProjectClosed != "" && current.ProjectClosed != ended.Result.SHA {
				return ErrConflict
			}
			current.ProjectClosed = ended.Result.SHA
			s.Jobs[j.ID] = current
			return nil
		})
		if err != nil {
			return JobReply{}, err
		}
	}
	return ended, nil
}

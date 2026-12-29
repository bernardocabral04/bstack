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
	ask := func(action string) JobReply {
		return e.invokeJob(ctx, j, jobRequest{JobIdentity: j.JobIdentity, Action: action})
	}
	// A prior collect can have been lost. The adapter verifies its local copy
	// every time, including after a lost discard. Match both source and seal.
	got := ask("collect")
	if action == "collect" || got.Result == nil || got.Result.Status != "collected" {
		return got, nil
	}
	ended := ask("discard")
	if ended.Result != nil && ended.Result.SHA != got.Result.SHA {
		return JobReply{JobIdentity: j.JobIdentity, Status: "uncertain", Reason: "result_unconfirmed"}, nil
	}
	if ended.Result != nil {
		err := e.update(func(s *State) error {
			current, ok := s.Jobs[j.ID]
			if !ok || current.JobIdentity != j.JobIdentity || current.Intent != j.Intent || current.active() || current.ProjectClosed != "" && current.ProjectClosed != ended.Result.SHA {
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

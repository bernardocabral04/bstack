package control

import (
	"context"
	"crypto/sha1"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"time"

	"fleet/internal/jsoncheck"
	"fleet/internal/profile"
)

// A Codex task ends with its turn, so the pool never submits work to it. The
// provider adapter runs the fixed task inside the creation turn. This file
// turns that evidence into the job of the original request, without `ready`,
// without an executor and without a second message.

// turnPoll spaces the read-only follow-ups of a turn that is still running.
var turnPoll = 5 * time.Second

// turnCancel is the capability an operator lists after testing cancellation.
const turnCancel = "turn-cancel"

var turnNonce = regexp.MustCompile("^[0-9a-f]{32}$")

func (p *CloudPool) turn() bool { return p.Provision == "openai" }

// turnOperation recognises the creation of a pool turn. Its only task is
// fixed by the request, so the operation alone determines the expected binding.
func turnOperation(o *Operation) bool {
	return o != nil && o.Action == "create" && o.Provider == "openai" && o.JobID != "" && o.ID == provisionID(o.JobID) &&
		o.JobIntent == cloudBinding(cloudIntent(o.Request.Profile, o.Name, o.turnTask()))
}

// turnObstacles are known before a turn is spent. The operator declares the
// task as a tested capability. An absent one is unknown.
func (e *Engine) turnObstacles(p profile.Profile) []string {
	out := []string{}
	if p.Tools["git"] != "required" {
		out = append(out, "git_required")
	}
	if p.Server == "required" || p.Peers != "" || p.AutoRecover {
		out = append(out, "server_turn_scoped")
	}
	if needsIntegration(p, "openai") {
		out = append(out, "integration_turn_scoped")
	}
	if d := e.Policy.Providers["openai"]; !e.Simulated {
		if d.Mode != "automatic" {
			out = append(out, "not_automatic")
		}
		if !slices.Contains(d.Supports, firstTask) {
			out = append(out, "unsupported:"+firstTask)
		}
	}
	return out
}

// turnAllowed is the counterpart of cloudAllowed. It never grants an executor.
func (e *Engine) turnAllowed(s *State, j Job) bool {
	if e.Simulated {
		return true
	}
	p, d, m := e.Policy.CloudPool, e.Policy.Providers["openai"], s.Machines[j.Name]
	original := s.Operations[provisionID(j.ID)]
	if original == nil || original.ArdiaPolicy != e.ownerPolicy() || original.ArdiaPolicy != "" && e.ownerObstacle(original.Resolved) != "" ||
		e.revisionObstacle(original) != "" {
		return false
	}
	return p != nil && p.turn() && p.Profile == j.Profile && p.approves(j) && cloudOwner(s, j) &&
		d.Mode == "automatic" && d.Limit > 0 && slices.Contains(d.Supports, firstTask) && d.SHA == j.Adapter && pinned(d) &&
		m != nil && m.Managed && m.Provider == "openai" && jobIdentity(m, j.ID) == bare(j.JobIdentity) &&
		m.Profile.Digest == s.Operations[provisionID(j.ID)].Resolved.Digest && e.profileApproved(s, m)
}

func bare(i JobIdentity) JobIdentity {
	i.ReceiptID = ""
	return i
}

// ResumeRevisionCheck allows a client to request another verification of a
// previously submitted task. Identity conflicts require separate reconciliation.
func (o *Operation) ResumeRevisionCheck() bool {
	return o.Task != nil && o.Status == "uncertain" && o.Stage == "verify" && o.Pending != nil &&
		o.Pending.Action == "verify" && o.Pending.Source == nil && !identityConflict(o)
}

// turnWaiting reports a turn whose answer is not visible yet. For this
// adapter, resuming these stages only reads the original task again.
func turnWaiting(o *Operation) bool {
	if !turnOperation(o) {
		return false
	}
	// A revision keeps its verification intent until the second frame
	// can be read. Only this known, transient outcome is auto-resumable.
	if o.ResumeRevisionCheck() {
		return o.Reason == "result_not_visible" && o.Pending.ID == stepID(o, "verify")
	}
	return o.Status == "blocked" && o.Pending == nil && (o.Stage == "bootstrap" || o.Stage == "verify") &&
		(o.Reason == "turn_running" || o.Reason == "result_not_visible")
}

// turnDue spaces the readings of a turn that no client follows. The wait grows
// with the age of the request: from one minute up to an hour.
func turnDue(o *Operation) time.Time {
	last := lastEvent(o)
	return last.Add(min(max(last.Sub(o.Created)/4, time.Minute), time.Hour))
}

// turnResumable checks every approval before the queue does. A refusal there
// would replace the reason that marks the turn as waiting, so a policy
// restored later could no longer resume it.
func (e *Engine) turnResumable(s *State, op *Operation) bool {
	if ardiaWaiting(op) {
		return !e.now().Before(turnDue(op)) && e.ardiaApproved(s, op, op.Pending)
	}
	if !turnWaiting(op) || e.now().Before(turnDue(op)) {
		return false
	}
	p, m := e.Policy.CloudPool, s.Machines[op.Name]
	if p == nil || !p.turn() || p.Profile != op.Resolved.Name || op.Name != DefaultName("cloud", op.JobID) ||
		m == nil || m.Generation != op.Generation || !m.Managed || m.Provider != "openai" || m.ExternalID == "" ||
		m.Profile.Digest != op.Resolved.Digest || !e.profileApproved(s, m) {
		return false
	}
	bad, _ := e.obstacles(op.Resolved, op.Provider)
	if len(bad) > 0 || len(e.turnObstacles(op.Resolved)) > 0 || e.revisionObstacle(op) != "" {
		return false
	}
	if e.Simulated {
		return true
	}
	r := readTurn(op)
	return turnPinned(e.Policy.Providers["openai"].Supports, r)
}

// resumeTurn follows one turn whose client stopped waiting, the least recently
// read. A reading can take minutes, so there is at most one per cycle, after
// everything else. The next cycle records and closes the outcome under the
// policy in force then.
func (e *Engine) resumeTurn(ctx context.Context) error {
	p := e.Policy.CloudPool
	if p == nil || !p.turn() || ctx.Err() != nil {
		return nil
	}
	current, err := e.cloudCurrent(p)
	if err != nil {
		return nil // The approval changed during this cycle. The next one reloads it.
	}
	worker := *current
	worker.leader = e.leader
	s, err := worker.Read()
	if err != nil {
		return err
	}
	id := ""
	for _, key := range slices.Sorted(maps.Keys(s.Operations)) {
		if op := s.Operations[key]; worker.turnResumable(s, op) && (id == "" || lastEvent(op).Before(lastEvent(s.Operations[id]))) {
			id = key
		}
	}
	if id == "" {
		return nil
	}
	// A client may have moved the operation meanwhile. Only a turn that still
	// waits or has an explicitly bound terminal inspection enters the queue.
	queued := false
	err = worker.update(func(s *State) error {
		queued = worker.turnResumable(s, s.Operations[id])
		if queued {
			s.Operations[id].set("queued", "turn_followup", worker.now())
		}
		return nil
	})
	if err != nil || !queued {
		return err
	}
	_, err = worker.drive(ctx, id, false)
	return err
}

func waitForTurn(ctx context.Context, until time.Time) bool {
	if time.Until(until) <= turnPoll {
		return false
	}
	select {
	case <-ctx.Done():
		return false
	case <-time.After(turnPoll):
		return ctx.Err() == nil
	}
}

// turnRecord is the part of the adapter's private journal that proves the
// first task. The adapter writes it before and after each effect.
type turnRecord struct {
	// Check repeats the exact request of a revision check, and Script names
	// the body announced to its task. A round trip has neither.
	Check  *TaskCall `json:"task"`
	Script string    `json:"scriptSha256"`

	Transport    string `json:"transport"`
	ConfigPin    string `json:"ardiaConfigSha256"`
	BeforeSend   string `json:"beforeSend"`
	RefusalProof string `json:"refusalProof"`
	Args         struct {
		Port int `json:"port"`
	} `json:"args"`
	ID           string `json:"requestId"`
	Name         string `json:"name"`
	Generation   int    `json:"generation"`
	Nonce        string `json:"nonce"`
	Phase        string `json:"phase"`
	External     string `json:"externalId"`
	Archive      string `json:"archive"`
	ArchiveProof string `json:"archiveProof"`
	Task         string `json:"firstTask"`
	Account      string `json:"accountRef"`
	Project      string `json:"projectRef"`
	ToolBinding  string `json:"toolBinding"`
	ToolPrompt   string `json:"toolPrompt"`
	ToolVerified string `json:"toolVerified"`
	Turn         struct {
		ToolProof string `json:"toolProof"`
	} `json:"turn"`
	Prep *struct {
		Boot        string          `json:"bootId"`
		Environment string          `json:"environmentId"`
		UID         int             `json:"uid"`
		T3          bool            `json:"t3"`
		Tools       map[string]bool `json:"tools"`
		Window      []int64         `json:"window"`
		Task        *struct {
			ID    string `json:"id"`
			Blob  string `json:"blob"`
			State string `json:"state"`
			Exit  *int   `json:"exitCode"`
			Tree  string `json:"tree"`
		} `json:"firstTask"`
	} `json:"prep"`
}

// readTurn looks up the exact request sent by Go. It never searches by name.
func readTurn(o *Operation) *turnRecord {
	r := readTurnJournal(o)
	if r == nil || r.Phase != "created" || (r.Transport == ardiaOwner) != (o.ArdiaPolicy != "") {
		return nil
	}
	return r
}

func readTurnJournal(o *Operation) *turnRecord {
	id := stepID(o, "create")
	path := filepath.Join(os.Getenv("HOME"), ".local", "state", "fleet", "openai", "requests", id+".json")
	st, err := os.Lstat(path)
	if err != nil || !filepath.IsAbs(path) || !st.Mode().IsRegular() || st.Mode().Perm()&0077 != 0 ||
		st.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) || st.Size() > 256<<10 {
		return nil
	}
	if o.ArdiaPolicy != "" {
		if real, err := filepath.EvalSymlinks(path); err != nil || real != path || st.Sys().(*syscall.Stat_t).Nlink != 1 {
			return nil
		}
	}
	raw, err := os.ReadFile(path)
	var r turnRecord
	if err != nil || !jsoncheck.Unique(raw) || json.Unmarshal(raw, &r) != nil || r.ID != id ||
		r.Name != o.Name || r.Generation != o.Generation || !turnNonce.MatchString(r.Nonce) {
		return nil
	}
	return &r
}

// blob is the Git object ID of the content bound to this challenge, name and
// generation. It repeats the adapter's calculation outside the adapter.
func (r *turnRecord) blob() string {
	text := fmt.Sprintf("fleet %s nonce=%s name=%s generation=%d\n", firstTask, r.Nonce, r.Name, r.Generation)
	return fmt.Sprintf("%x", sha1.Sum(fmt.Appendf(nil, "blob %d\x00%s", len(text), text)))
}

// turnPinned compares the account and project the adapter journaled before
// sending with the references approved in `supports`. They are digests, so
// neither the policy nor the state holds the provider's identifiers. A policy
// without references keeps accepting the adapter's own pin.
func turnPinned(supports []string, r *turnRecord) bool {
	for _, s := range supports {
		if want, ok := strings.CutPrefix(s, "account:"); ok && (r == nil || want == "" || want != r.Account) {
			return false
		}
		if want, ok := strings.CutPrefix(s, "project:"); ok && (r == nil || want == "" || want != r.Project) {
			return false
		}
		if want, ok := strings.CutPrefix(s, ardiaConfigPin); ok && (r == nil || !journalHash.MatchString(want) || r.Transport != ardiaOwner || want != r.ConfigPin) {
			return false
		}
	}
	return true
}

// identified requires a finished turn and one identity across the coordinator,
// the external task and the prepared terminal.
func (r *turnRecord) identified(m *Machine) bool {
	p := r.Prep
	return p != nil && m.Phase == "task_verified" && m.EnvironmentID != "" && m.BootID != "" && r.External == m.ExternalID &&
		p.Environment == m.EnvironmentID && p.Boot == m.BootID
}

// verdict requires the same identity in the coordinator and in the journal.
// Only a readable receipt of that identity can prove or refute the task.
func (r *turnRecord) verdict(m *Machine) (status, reason string) {
	if r == nil {
		return "uncertain", "first_task_unproven"
	}
	p := r.Prep
	if !r.identified(m) {
		return "uncertain", "identity_mismatch"
	}
	switch {
	case !r.toolConfirmed():
		return "uncertain", "tool_output_unconfirmed"
	case r.Task == "" || p.Task == nil:
		return "failed", "first_task_missing"
	case !r.runs(nil) || p.Task.ID != firstTask || p.Task.Blob != r.blob():
		return "failed", "first_task_mismatch"
	case p.UID <= 0 || !p.T3 || !p.Tools["git"]:
		return "failed", "receipts_missing"
	case p.Window != nil && (len(p.Window) != 2 || p.Window[1]-p.Window[0] < 10000):
		return "failed", "window_short"
	}
	return "succeeded", "task_verified"
}

// For a hybrid target bootstrap and verify must agree on one observation.
// Older targets have no web evidence and keep their original receipt format.
func (r *turnRecord) toolConfirmed() bool {
	if r.ToolBinding == "" && r.ToolPrompt == "" && r.ToolVerified == "" && r.Turn.ToolProof == "" {
		return true
	}
	return journalHash.MatchString(r.ToolBinding) && journalHash.MatchString(r.ToolPrompt) &&
		journalHash.MatchString(r.ToolVerified) && r.ToolVerified == r.Turn.ToolProof
}

// identify completes a failed creation with what the adapter journaled for
// the same task. The coordinator drops identities from a refusal, and the
// adapter only archives a task whose recorded identity is presented.
func (r *turnRecord) identify(s *State, m *Machine) {
	if r == nil || r.Prep == nil || m.EnvironmentID != "" || r.External != m.ExternalID ||
		!idRE.MatchString(r.Prep.Environment) || !idRE.MatchString(r.Prep.Boot) {
		return
	}
	// A bill recorded without the environment is bound to that identity.
	// Changing it here would write a state that no manager can read.
	if o := retirement(s, m); o != nil && o.Retirement != nil {
		return
	}
	for _, other := range s.Machines {
		if other.EnvironmentID == r.Prep.Environment {
			return
		}
	}
	m.EnvironmentID, m.BootID = r.Prep.Environment, r.Prep.Boot
}

// settleTurn records the outcome once. It sends nothing. A nil reply means
// that no external task exists to account for. Without proof in either
// direction the reply is uncertain and the state stays untouched.
func (e *Engine) settleTurn(id string) (*JobReply, error) {
	s, err := e.Read()
	if err != nil {
		return nil, err
	}
	op := s.Operations[provisionID(id)]
	if !turnOperation(op) {
		return nil, ErrConflict
	}
	var r *turnRecord
	if !e.Simulated {
		r = readTurn(op)
		if m := s.Machines[op.Name]; m != nil && r != nil && !turnPinned(e.Policy.Providers["openai"].Supports, r) {
			// Neither a success nor a permission to close another account's task.
			return &JobReply{JobIdentity: jobIdentity(m, id), Status: "uncertain", Reason: "account_mismatch"}, nil
		}
	}
	var out *JobReply
	err = e.update(func(s *State) error {
		out = nil
		op := s.Operations[provisionID(id)]
		if !turnOperation(op) || op.Status != "completed" && op.Status != "failed" {
			return ErrConflict
		}
		intent := cloudIntent(op.Request.Profile, op.Name, op.turnTask())
		if old, ok := s.Jobs[id]; ok {
			if old.Intent != intent {
				return ErrConflict
			}
			out = &old.JobReply
			return nil
		}
		m := s.Machines[op.Name]
		if m == nil || m.Generation != op.Generation || m.ExternalID == "" {
			return nil
		}
		status, reason := "failed", op.Reason
		if op.Status == "failed" {
			r.identify(s, m)
		} else if e.Simulated {
			status, reason = "succeeded", "task_verified"
		} else if op.Task == nil {
			status, reason = r.verdict(m)
		}
		j := Job{JobReply: JobReply{JobIdentity: jobIdentity(m, id), Status: status, Reason: reason},
			Mode: "compute", Profile: op.Request.Profile, Intent: intent, Adapter: e.Policy.Providers["openai"].SHA, Updated: e.now()}
		if !e.turnAllowed(s, j) {
			return ErrPolicy
		}
		if op.Task != nil && op.Status == "completed" {
			j.settleRevision(r, op.Task, m)
			status = j.Status
		} else if status == "succeeded" && r != nil {
			// The turn reports no exit code. The digest names the evidence.
			proof := []any{"turn-v1", j.JobIdentity, intent, j.Adapter, r.blob()}
			if r.Account != "" || r.Project != "" {
				proof = append(proof, r.Account, r.Project)
			}
			if r.ToolVerified != "" {
				proof = append(proof, "codex-tool-v1", r.ToolBinding, r.ToolPrompt, r.ToolVerified)
			}
			j.ReceiptID = hash(proof)
		}
		out = &j.JobReply
		if status == "uncertain" {
			return nil
		}
		if s.Jobs == nil {
			s.Jobs = map[string]Job{}
		}
		s.Jobs[id] = j
		return nil
	})
	return out, err
}

// reconcileTurns bridges the end of a turn and job persistence. Only consult
// the original journal. A failure counts once it has an external task to close,
// as with a cancelled or timed out turn. The normal reaper re-reads the
// committed job and checks ownership before asking the provider to retire it.
func (e *Engine) reconcileTurns(ctx context.Context, s *State) (bool, error) {
	changed := false
	for _, key := range slices.Sorted(maps.Keys(s.Operations)) {
		op := s.Operations[key]
		if !turnOperation(op) || op.Status != "completed" && op.Status != "failed" || op.Pending != nil {
			continue
		}
		if _, ok := s.Jobs[op.JobID]; ok {
			continue
		}
		m := s.Machines[op.Name]
		if m == nil || m.Generation != op.Generation || m.ExternalID == "" || m.Provider != "openai" || !m.Managed ||
			op.Status == "completed" && m.Phase != "task_verified" {
			continue
		}
		if err := ctx.Err(); err != nil {
			return false, err
		}
		job, err := e.settleTurn(op.JobID)
		if errors.Is(err, ErrConflict) || errors.Is(err, ErrPolicy) {
			continue
		}
		if err != nil {
			return false, err
		}
		if job != nil && job.Status != "uncertain" {
			changed = true
		}
	}
	return changed, nil
}

func (e *Engine) turnFinish(ctx context.Context, op *Operation, until time.Time) (any, error) {
	j, err := e.settleTurn(op.JobID)
	if err != nil {
		return nil, err
	}
	if j == nil {
		return op, nil
	}
	if j.Status == "uncertain" {
		return CloudResult{Job: *j}, nil
	}
	return e.cloudFinish(ctx, *j, until)
}

// CancelTurn asks the adapter to interrupt the turn of this request. Only the
// provider client that sent it can carry the interruption, so the answer may
// be `cancel_unavailable`. It changes no state: the original operation reads
// `turn_cancelled` on its next step, records the failure and closes the task.
//
// It may run while a client or the elected manager waits for the same turn. It
// takes no lease, ticket or leadership: the state is only read, and a request
// that repeats or arrives late finds the turn already ended. What it does
// require is authoritative state, which a passive reserve, a replaced source
// or a deposed manager does not have.
func (e *Engine) CancelTurn(ctx context.Context, id string) (Reply, error) {
	if !idRE.MatchString(id) {
		return Reply{}, ErrInput
	}
	s, err := e.Read()
	if err != nil {
		return Reply{}, err
	}
	if e.leader != nil && !e.leader.matches(s) {
		return Reply{}, ErrConflict
	}
	if r := s.Mirror; r != nil && (r.Site == "reserve" && !r.Promoted || r.Transition != nil) {
		return Reply{}, ErrBusy
	}
	// Reading a replicated state can take a while. Approval must still hold.
	if e, err = e.cloudCurrent(e.Policy.CloudPool); err != nil {
		return Reply{}, err
	}
	op := s.Operations[provisionID(id)]
	if op == nil {
		return Reply{}, ErrMissing
	}
	m := s.Machines[op.Name]
	if !turnOperation(op) || terminal(op) || m == nil || m.Generation != op.Generation || m.Provider != "openai" || !m.Managed || m.ExternalID == "" {
		return Reply{}, ErrConflict
	}
	if !e.Simulated {
		supports := e.Policy.Providers["openai"].Supports
		journal := readTurn(op)
		if !e.profileApproved(s, m) || !slices.Contains(supports, turnCancel) || !turnPinned(supports, journal) ||
			journal != nil && journal.External != m.ExternalID {
			return Reply{}, ErrPolicy
		}
	}
	r := e.call(ctx, Call{Version: 1, Action: "cancel", ID: stepID(op, "cancel"), Endpoint: &m.Endpoint, Target: m.Target, Profile: &op.Resolved})
	if !valid(r) || r.Status == "ok" && (r.ExternalID != m.ExternalID || r.Reason != "cancelled" && r.Reason != "turn_ended") {
		return problem("uncertain", "cancel_unconfirmed"), nil
	}
	return r, nil
}

package control

import (
	"crypto/sha1"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
)

// revisionTask reads one approved commit of the laboratory project from the
// terminal attached to a Codex task. It is finite and takes no command, path
// or reference. Nothing contained in the revision is ever executed.
const revisionTask = "git-revision-v1"

const (
	revisionVerified     = "revision_verified"
	revisionTreeMismatch = "revision_tree_mismatch"
	revisionUnconfirmed  = "revision_unconfirmed"
)

// revisionExits is the closed table of definitive outcomes. Only the
// coordinator may report a tree mismatch: the request never says which tree was
// approved, so a terminal that only repeats its input cannot pass for a reading.
var revisionExits = map[string]int{
	"verified":            0,
	"repository_missing":  10,
	"revision_missing":    11,
	"revision_not_commit": 12,
	"objects_invalid":     13,
	revisionTreeMismatch:  14,
}

var (
	revisionID   = regexp.MustCompile("^[0-9a-f]{40}$")
	revisionNull = regexp.MustCompile("^0{40}$")
	revisionPath = regexp.MustCompile("^/workspace/[a-z0-9][a-z0-9-]{0,62}$")
)

// RevisionCheck is the operator's approval of one project, profile, operation
// and revision. A request stores its own copy, so the grant in force later can
// withdraw the operation but can never change it.
type RevisionCheck struct {
	Operation string `json:"operation"`
	Project   string `json:"project"`
	Profile   string `json:"profileSha256"`
	Revision  string `json:"revision"`
	Tree      string `json:"tree"`
}

// The adapter distinguishes an omitted approval from an explicit null.
func (p *CloudPool) UnmarshalJSON(data []byte) error {
	type fields CloudPool
	var pool fields
	wire := struct {
		*fields
		Grant json.RawMessage `json:"revisionCheck"`
	}{fields: &pool}
	if strict(data, &wire) != nil {
		return ErrInput
	}
	if wire.Grant != nil {
		if strict(wire.Grant, &pool.RevisionCheck) != nil || pool.RevisionCheck == nil {
			return ErrInput
		}
	}
	*p = CloudPool(pool)
	return nil
}

// TaskCall is the part the adapter needs. The approved tree is left out.
type TaskCall struct {
	Operation string `json:"operation"`
	Project   string `json:"project"`
	Revision  string `json:"revision"`
}

func gitObject(id string) bool { return revisionID.MatchString(id) && !revisionNull.MatchString(id) }

func (c *RevisionCheck) valid() bool {
	return c != nil && c.Operation == revisionTask && nameRE.MatchString(c.Project) &&
		len(c.Profile) == 71 && c.Profile[:7] == "sha256:" && journalHash.MatchString(c.Profile[7:]) &&
		gitObject(c.Revision) && gitObject(c.Tree)
}

// command is the only accepted public form.
func (c *RevisionCheck) command() []string { return []string{c.Operation, c.Project, c.Revision} }

// bound adds what the operator approved but the caller does not type. Only the
// coordinator produces it, before any lookup, intent or effect.
func (c *RevisionCheck) bound() []string {
	return append(c.command(), "tree:"+c.Tree, "profile:"+c.Profile)
}

func (c *RevisionCheck) wire() *TaskCall {
	if c == nil {
		return nil
	}
	return &TaskCall{c.Operation, c.Project, c.Revision}
}

func sameRevision(a, b *RevisionCheck) bool {
	return a == nil && b == nil || a != nil && b != nil && *a == *b
}

// turnTask is the fixed task of a creation turn, as bound to its intent.
func (r Request) turnTask() []string {
	if r.Task == nil {
		return []string{firstTask}
	}
	return r.Task.bound()
}

// taskSeal names the task inside the adapter's sealed refusal.
func (r Request) taskSeal() string {
	if r.Task == nil {
		return firstTask
	}
	return r.Task.Operation + " " + r.Task.Project + " " + r.Task.Revision
}

// commands lists every public command the pool may run. The revision lives
// outside `commands`, whose historical limits stay as they were.
func (p *CloudPool) commands() [][]string {
	if p.RevisionCheck == nil {
		return p.Commands
	}
	return append(slices.Clone(p.Commands), p.RevisionCheck.command())
}

func (p *CloudPool) revision(bound []string) *RevisionCheck {
	if p.RevisionCheck == nil || !slices.Equal(bound, p.RevisionCheck.bound()) {
		return nil
	}
	c := *p.RevisionCheck
	return &c
}

// revisionObstacle rechecks the whole approval. It runs wherever the owner's
// restriction does: preview, admission, before each call and after each reply.
func (e *Engine) revisionObstacle(o *Operation) string {
	if o.Task == nil {
		return ""
	}
	p := e.Policy.CloudPool
	switch {
	case e.Simulated || o.ArdiaPolicy == "" || e.ownerPolicy() == "":
		return "ardia_terminal_required"
	case p == nil || !p.valid() || !o.Task.valid() || !sameRevision(p.RevisionCheck, o.Task):
		return "revision_not_approved"
	case !slices.Contains(e.Policy.Providers["openai"].Supports, revisionTask):
		return "unsupported:" + revisionTask
	case o.Resolved.Digest != o.Task.Profile:
		return "revision_profile_mismatch"
	}
	return ""
}

// ownerRevision is the optional block of the adapter's private configuration.
type ownerRevision struct {
	Operation string `json:"operation"`
	Project   string `json:"project"`
	Path      string `json:"path"`
	Revision  string `json:"revision"`
}

func (r *ownerRevision) matches(c *RevisionCheck) bool {
	if r == nil || c == nil {
		return r == nil && c == nil
	}
	return TaskCall{r.Operation, r.Project, r.Revision} == *c.wire() && revisionPath.MatchString(r.Path)
}

// runs reports whether the adapter journaled exactly the task of the request.
func (r *turnRecord) runs(c *RevisionCheck) bool {
	if c == nil {
		return r.Task == firstTask && r.Check == nil
	}
	return r.Task == revisionTask && r.Check != nil && *r.Check == *c.wire()
}

// RevisionReceipt binds the outcome to the approval that allowed it. It holds
// digests and references, never a path, a file name or repository content.
type RevisionReceipt struct {
	RevisionCheck
	State    string `json:"state"`
	ExitCode int    `json:"exitCode"`
	Observed string `json:"observedTree,omitempty"`
	Proof    string `json:"proof"`
	Script   string `json:"scriptSha256"`
	Config   string `json:"ardiaConfigSha256"`
	Account  string `json:"accountRef"`
	Ref      string `json:"projectRef"`
}

func (c *RevisionReceipt) outcome() (status, reason string) {
	if c.State == "verified" {
		return "succeeded", revisionVerified
	}
	return "failed", c.State
}

// id covers the generation, environment, task and boot, the intent, the adapter
// digest and every field of the receipt.
func (c *RevisionReceipt) id(j Job) string {
	return hash([]any{"revision-turn-v1", bare(j.JobIdentity), j.Intent, j.Adapter, c})
}

func (j Job) validRevision() bool {
	c := j.Check
	if c == nil {
		return true
	}
	code, known := revisionExits[c.State]
	status, reason := c.outcome()
	observed := c.State == "verified" && c.Observed == c.Tree ||
		c.State == revisionTreeMismatch && gitObject(c.Observed) && c.Observed != c.Tree ||
		c.State != "verified" && c.State != revisionTreeMismatch && c.Observed == ""
	return known && c.valid() && observed && c.ExitCode == code && revisionID.MatchString(c.Proof) &&
		journalHash.MatchString(c.Config) && journalHash.MatchString(c.Script) && ownerRef(c.Account, "acct-") && ownerRef(c.Ref, "proj-") &&
		j.Mode == "compute" && j.Status == status && j.Reason == reason && j.ExitCode != nil && *j.ExitCode == code &&
		j.Intent == cloudIntent(j.Profile, j.Name, c.bound()) && j.ReceiptID == c.id(j)
}

// revisionProof repeats, outside the terminal and the adapter, the Git object
// ID of the text bound to this challenge, generation, revision and result.
func (r *turnRecord) revisionProof(c *RevisionCheck, state, tree string) string {
	if tree == "" {
		tree = "-"
	}
	text := fmt.Sprintf("fleet %s nonce=%s name=%s generation=%d project=%s revision=%s state=%s tree=%s\n",
		revisionTask, r.Nonce, r.Name, r.Generation, c.Project, c.Revision, state, tree)
	return fmt.Sprintf("%x", sha1.Sum(fmt.Appendf(nil, "blob %d\x00%s", len(text), text)))
}

// ranBody compares two private records written at different moments: the body
// announced before the task existed, and the terminal that ran it and was
// closed. The coordinator cannot rebuild the body, whose source is pinned by the
// adapter digest, but it refuses any disagreement about it or its destination.
func (r *turnRecord) ranBody(c *RevisionCheck) bool {
	path := filepath.Join(os.Getenv("HOME"), ".local", "state", "fleet", "openai", "ardia", "requests", r.ID+".json")
	var row struct {
		ID      string `json:"requestId"`
		Phase   string `json:"phase"`
		First   string `json:"first"`
		Second  string `json:"second"`
		Closed  string `json:"closeProof"`
		Binding struct {
			Task        string `json:"task"`
			Nonce       string `json:"nonce"`
			Environment string `json:"environment"`
			Message     string `json:"message"`
			Turns       int    `json:"maxTurns"`
			Cents       *int   `json:"maxExtraCents"`
		} `json:"binding"`
		Bootstrap struct {
			Name       string    `json:"name"`
			Generation int       `json:"generation"`
			External   string    `json:"externalId"`
			Port       int       `json:"port"`
			Task       *TaskCall `json:"task"`
		} `json:"bootstrap"`
	}
	raw := attachmentData(path)
	if raw == nil || json.Unmarshal(raw, &row) != nil || !journalHash.MatchString(r.Script) {
		return false
	}
	b, from := row.Binding, row.Bootstrap
	return row.ID == r.ID && row.Phase == "closed" && row.First != "" && row.First == row.Second && journalHash.MatchString(row.Closed) &&
		b.Task == "https://chatgpt.com/local/"+r.External && b.Nonce == r.Nonce &&
		b.Environment == "Fleet RC97 T3 Lab" && strings.HasSuffix(b.Message, "Script SHA256 "+r.Script) &&
		b.Turns == 1 && b.Cents != nil && *b.Cents == 0 && from.Name == r.Name && from.Generation == r.Generation &&
		from.External == r.External && from.Port == r.Args.Port && from.Task != nil && *from.Task == *c.wire()
}

// revisionVerdict returns a receipt only for a definitive outcome. Incomplete or
// contradictory evidence is uncertain: no exit code, no job and no archive.
func (r *turnRecord) revisionVerdict(c *RevisionCheck, m *Machine) (*RevisionReceipt, string) {
	if r == nil {
		return nil, "first_task_unproven"
	}
	if !r.identified(m) {
		return nil, "identity_mismatch"
	}
	p := r.Prep
	if !r.runs(c) || p.Task == nil || p.Task.ID != revisionTask || p.Task.Exit == nil || !p.Tools["git"] ||
		p.UID <= 0 || !p.T3 || r.ToolBinding != "" || r.ToolPrompt != "" || r.ToolVerified != "" || r.Turn.ToolProof != "" ||
		p.Window != nil && (len(p.Window) != 2 || p.Window[1]-p.Window[0] < 10000) {
		return nil, revisionUnconfirmed
	}
	if !r.ranBody(c) {
		return nil, "terminal_unconfirmed"
	}
	t := p.Task
	code, known := revisionExits[t.State]
	if !known || t.State == revisionTreeMismatch || *t.Exit != code || (t.State == "verified") != gitObject(t.Tree) ||
		t.State != "verified" && t.Tree != "" || t.Blob != r.revisionProof(c, t.State, t.Tree) {
		return nil, revisionUnconfirmed
	}
	out := &RevisionReceipt{RevisionCheck: *c, State: t.State, Observed: t.Tree, Proof: t.Blob, Script: r.Script,
		Config: r.ConfigPin, Account: r.Account, Ref: r.Project}
	if t.State == "verified" && t.Tree != c.Tree {
		out.State = revisionTreeMismatch
	}
	out.ExitCode = revisionExits[out.State]
	return out, ""
}

// settleRevision fills the job of a revision turn. Only a sealed receipt
// carries an exit code.
func (j *Job) settleRevision(r *turnRecord, c *RevisionCheck, m *Machine) {
	receipt, why := r.revisionVerdict(c, m)
	if receipt == nil {
		j.Status, j.Reason = "uncertain", why
		return
	}
	code := receipt.ExitCode
	j.Status, j.Reason = receipt.outcome()
	j.ExitCode, j.Check = &code, receipt
	j.ReceiptID = receipt.id(*j)
}

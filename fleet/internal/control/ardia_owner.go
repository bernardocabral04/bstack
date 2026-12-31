package control

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"syscall"

	"fleet/internal/profile"
)

const (
	ardiaLauncher   = "fleet-openai-ardia"
	ardiaOwner      = "ardia-owner-v1"
	ardiaConfigPin  = "ardia-config-sha256:"
	ardiaProfilePin = "sha256:d5b65483c083bda9ecb747c486a2aa6d667704c8f33941daa821130169acb68e"
)

var ownerKey = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$`)

func ardiaDriver(d Driver) bool {
	return filepath.Base(d.Path) == ardiaLauncher || slices.Contains(d.Supports, ardiaOwner)
}

// The opt-in is the whole approval, not just the executable name. Binding this
// before admission also prevents a queued request switching transports.
func (e *Engine) ownerPolicy() string {
	d := e.Policy.Providers["openai"]
	if e.Simulated || !ardiaDriver(d) {
		return ""
	}
	return hash([]any{ardiaOwner, d, e.Policy.CloudPool, e.Policy.Profiles["openai-task"], e.Policy.Budget})
}

func (e *Engine) ownerScope(o *Operation, s *State) bool {
	if e.Simulated || o == nil || o.Provider != "openai" || o.Target != "" || o.ArdiaPolicy == "" || o.ArdiaPolicy != e.ownerPolicy() {
		return false
	}
	if o.Action == "destroy" {
		j, ok := archiveJob(s, o)
		if !ok {
			return false
		}
		src := s.Operations[provisionID(j.ID)]
		return src != nil && src.ArdiaPolicy == o.ArdiaPolicy && sameRevision(src.Task, o.Task) && src.Generation == o.Generation &&
			src.Name == o.Name && src.Resolved.Digest == o.Resolved.Digest && e.turnAllowed(s, j)
	}
	return turnOperation(o) && o.Name == DefaultName("cloud", o.JobID) && o.Profile == "openai-task"
}

func (e *Engine) ownerConfig() string {
	home := os.Getenv("HOME")
	path := filepath.Join(home, ".config", "fleet", "openai-ardia.json")
	if real, err := filepath.EvalSymlinks(path); err != nil || !filepath.IsAbs(home) || real != path {
		return ""
	}
	st, err := os.Lstat(path)
	if err != nil || !st.Mode().IsRegular() || st.Mode().Perm() != 0600 || st.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) ||
		st.Sys().(*syscall.Stat_t).Nlink != 1 || st.Size() <= 0 || st.Size() > 64<<10 {
		return ""
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	var cfg struct {
		Version    int    `json:"version"`
		BrowserSHA string `json:"browserSha256"`
		Profile    string `json:"profile"`
		Group      string `json:"groupId"`
		Anchor     string `json:"anchorTabId"`
		Title      string `json:"groupTitle"`
		Model      string `json:"modelLabel"`
		Account    string `json:"accountRef"`
		Project    string `json:"projectRef"`
		Target     struct {
			Environment string `json:"environment"`
			T3Path      string `json:"t3Path"`
			T3Version   string `json:"t3Version"`
			Archive     bool   `json:"archiveTask"`
			Sample      bool   `json:"sampleHTTP"`
			First       string `json:"firstTask"`

			Revision json.RawMessage `json:"revisionCheck"`
		} `json:"target"`
	}
	if strict(raw, &cfg) != nil || cfg.Version != 1 || !journalHash.MatchString(cfg.BrowserSHA) ||
		!ownerKey.MatchString(cfg.Profile) || !ownerKey.MatchString(cfg.Group) || cfg.Title != "Fleet" ||
		!ownerKey.MatchString(cfg.Anchor) || cfg.Anchor == cfg.Group || cfg.Model != "GPT-6 Luna Light" ||
		!ownerRef(cfg.Account, "acct-") || !ownerRef(cfg.Project, "proj-") ||
		cfg.Target.Environment != "Fleet RC97 T3 Lab" || !cfg.Target.Archive || !cfg.Target.Sample ||
		cfg.Target.First != firstTask || cfg.Target.T3Version != "0.1.16" || cfg.Target.T3Path != "/workspace/.fleet-t3-0.1.16/t3" {
		return ""
	}
	var grant *RevisionCheck
	if p := e.Policy.CloudPool; p != nil {
		grant = p.RevisionCheck
	}
	var target *ownerRevision
	if raw := cfg.Target.Revision; raw != nil {
		target = new(ownerRevision)
		if strict(raw, target) != nil {
			return ""
		}
	}
	if !target.matches(grant) {
		return ""
	}
	pin := fmt.Sprintf("%x", sha256.Sum256(raw))
	have := e.Policy.Providers["openai"].Supports
	want := []string{"tool:git", "t3", firstTask, ardiaCapability, ardiaArchiveCapability, ardiaOwner,
		ardiaConfigPin + pin, "account:" + cfg.Account, "project:" + cfg.Project}
	if slices.Contains(have, ardiaAttachmentCapability) {
		want = append(want, ardiaAttachmentCapability)
	}
	if grant != nil {
		want = append(want, revisionTask)
	}
	if len(have) != len(want) {
		return ""
	}
	for _, v := range want {
		if !slices.Contains(have, v) {
			return ""
		}
	}
	return pin
}

func ownerRef(value, prefix string) bool {
	ref, ok := strings.CutPrefix(value, prefix)
	return ok && len(ref) == 24 && strings.Trim(ref, "0123456789abcdef") == ""
}

func (e *Engine) ownerObstacle(p profile.Profile) string {
	if runtime.GOOS != "darwin" {
		return "platform_unsupported"
	}
	d, pool := e.Policy.Providers["openai"], e.Policy.CloudPool
	if filepath.Base(d.Path) != ardiaLauncher || pool == nil || !pool.turn() || !pool.valid() || pool.File == "" ||
		pool.Profile != "openai-task" || p.Name != pool.Profile || e.Policy.Profiles[p.Name] != p.Digest || p.Digest != ardiaProfilePin ||
		d.Mode != "automatic" || d.Limit != 1 || d.Cost == nil || *d.Cost != 0 || e.Policy.Budget != 0 || !pinned(d) ||
		len(p.Tools) != 1 || p.Tools["git"] != "required" || len(p.Agents) != 0 || p.Server != "optional" ||
		p.OS != "" || p.Desktop != "" || p.Peers != "" || p.Scope != "" || p.CPA != "" || p.Transport != "" ||
		p.AgentHomeSync || p.Revision != "" || p.AutoRecover || p.Replace {
		return "ardia_policy_required"
	}
	expected := Policy{Version: 1, Providers: map[string]Driver{"openai": d}, Profiles: map[string]string{p.Name: p.Digest},
		CloudPool: &CloudPool{Profile: p.Name, File: pool.File, Provision: "openai", Commands: [][]string{{firstTask}}, RevisionCheck: pool.RevisionCheck}}
	if d.OS != "" || pool.RevisionCheck != nil && pool.RevisionCheck.Profile != p.Digest || hash(expected) != hash(e.Policy) {
		return "ardia_policy_required"
	}
	if real, err := filepath.EvalSymlinks(pool.File); err != nil || real != pool.File {
		return "ardia_profile_changed"
	}
	if st, err := os.Stat(pool.File); err != nil || !st.Mode().IsRegular() || st.Mode().Perm()&0022 != 0 {
		return "ardia_profile_changed"
	}
	if checked, err := profile.Load(pool.File, p.Name); err != nil || hash(checked) != hash(p) {
		return "ardia_profile_changed"
	}
	if e.ownerConfig() == "" {
		return "ardia_config_not_approved"
	}
	return ""
}

// An operator-approved launcher can only be used by the one-turn pool.
// Validate the original creation or receipt before draining any machine.
func (e *Engine) ownerRestriction(s *State, o *Operation) string {
	if why := e.revisionObstacle(o); why != "" {
		return why
	}
	if o.ArdiaPolicy == "" && (e.Simulated || o.Provider != "openai") {
		return ""
	}
	if o.ArdiaPolicy == "" && !ardiaDriver(e.Policy.Providers["openai"]) {
		// Changing the selected driver cannot turn a historical owner task
		// into a general-purpose target for another adapter.
		if m := s.Machines[o.Name]; m != nil && m.Provider == "openai" {
			for _, original := range s.Operations {
				if original != nil && original.ArdiaPolicy != "" && turnOperation(original) &&
					original.Name == m.Name && original.Generation == m.Generation {
					return "ardia_policy_changed"
				}
			}
		}
		return ""
	}
	if !e.ownerScope(o, s) {
		return "ardia_pool_required"
	}
	current, err := e.cloudCurrent(e.Policy.CloudPool)
	if err != nil || current.ownerPolicy() != o.ArdiaPolicy {
		return "ardia_policy_changed"
	}
	return current.ownerObstacle(o.Resolved)
}

func (e *Engine) ownerCall(s *State, o *Operation, c *Call) bool {
	m := s.Machines[o.Name]
	if e.ownerRestriction(s, o) != "" || c == nil || c.Source != nil || c.Destination != nil ||
		c.Target != "" || hash(c.Task) != hash(o.Task.wire()) || c.Profile == nil || hash(*c.Profile) != hash(o.Resolved) ||
		m == nil || !m.Managed || m.Provider != "openai" || m.Generation != o.Generation || s.Generations[o.Name] != o.Generation ||
		c.Endpoint == nil || *c.Endpoint != m.Endpoint || m.Target != "" || m.Cost != 0 || hash(m.Profile) != hash(o.Resolved) ||
		o.Index < 0 || o.Index >= len(o.Steps) || o.Steps[o.Index] != o.Stage || o.Pending == nil || o.Pending.Action != o.Stage {
		return false
	}
	switch o.Stage {
	case stagePreflight, "create":
		return turnOperation(o) && (c.Action == o.Stage || o.Stage == "create" && c.Action == "lookup") &&
			c.ID == stepID(o, o.Stage) && m.Phase == "reserved" && m.ExternalID == "" && m.EnvironmentID == ""
	case "bootstrap":
		if c.Action == inspectAttachment || c.Action == startAttached || c.Action == continueWait {
			original := *c
			original.Action = "bootstrap"
			if c.Action != attachmentAction(o) || hash(original) != hash(*o.Pending) {
				return false
			}
			if c.Action == continueWait {
				return e.waitAllowed(s, o)
			}
			return e.attachmentAllowed(s, o, c.Action == startAttached)
		}
		return (c.Action == "bootstrap" || c.Action == "check_bootstrap") && e.ardiaRecord(s, o, o.Pending) != nil
	case "verify":
		r := readTurn(o)
		return turnOperation(o) && c.Action == "verify" && c.ID == stepID(o, "verify") && r != nil && r.Prep != nil &&
			r.External == m.ExternalID && r.Prep.Environment == m.EnvironmentID && e.ownerJournal(o, r)
	case "destroy":
		return (c.Action == "destroy" || c.Action == "check_archive") && e.archiveRecord(s, o, o.Pending) != nil
	}
	return false
}

func (e *Engine) ownerJournal(o *Operation, r *turnRecord) bool {
	return r != nil && o != nil && o.ArdiaPolicy != "" && o.ArdiaPolicy == e.ownerPolicy() &&
		r.Transport == ardiaOwner && r.runs(o.Task) && journalHash.MatchString(r.ConfigPin) &&
		r.ConfigPin == e.ownerConfig() && turnPinned(e.Policy.Providers["openai"].Supports, r)
}

// A locally sealed, pre-send refusal is distinct from a missing task ID.
// A lost response without this proof never frees the reservation.
func (e *Engine) ownerCreation(o *Operation, reply Reply) bool {
	if o.Pending == nil || o.Pending.Endpoint == nil || o.Pending.Action != "create" || o.Pending.ID != stepID(o, "create") ||
		reply.EnvironmentID != "" || reply.BootID != "" || reply.ProbeID != "" || reply.Verified || !reply.Expires.IsZero() {
		return false
	}
	r := readTurnJournal(o)
	if !e.ownerJournal(o, r) || r.Args.Port != o.Pending.Port || r.Args.Port <= 0 ||
		r.Archive != "" || r.ArchiveProof != "" || r.Prep != nil {
		return false
	}
	if reply.Status == "ok" {
		return r.Phase == "created" && r.External != "" && reply.ExternalID == r.External && r.BeforeSend == "" && r.RefusalProof == ""
	}
	return reply.Status == "failed" && reply.Reason == "not_created" && reply.ExternalID == "" && refusedBeforeSend(o, r)
}

func refusedBeforeSend(o *Operation, r *turnRecord) bool {
	if r.Phase != "refused" || r.BeforeSend != "closed" || r.External != "" || r.Args.Port <= 0 ||
		r.Archive != "" || r.ArchiveProof != "" || r.Prep != nil {
		return false
	}
	input := strings.Join([]string{"ardia-refused-v1", r.ID, r.Name, strconv.Itoa(r.Generation),
		strconv.Itoa(r.Args.Port), r.Nonce, r.ConfigPin, r.Account, r.Project, o.taskSeal(), r.BeforeSend}, "\x00")
	return r.RefusalProof == fmt.Sprintf("%x", sha256.Sum256([]byte(input)))
}

// Both records belong to one creation. The owner's record can also contain
// private browser state. Only its caller's selected fields may leave this process.
func sealedOwner(r *turnRecord, stage string) map[string]any {
	home := os.Getenv("HOME")
	policy := attachmentData(filepath.Join(home, ".config", "fleet", "policy.json"))
	path := filepath.Join(home, ".local", "state", "fleet", "openai", "owner", "requests", r.ID+".json")
	var row map[string]any
	if len(policy) == 0 || strict(attachmentData(path), &row) != nil ||
		row["requestId"] != r.ID || row["nonce"] != r.Nonce || row["stage"] != stage ||
		row["config"] != r.ConfigPin || row["policy"] != attachmentDigest(policy) ||
		row["label"] != "fleet-oai-"+hash([]string{r.ID, r.Nonce})[:24] {
		return nil
	}
	proof, _ := row["proof"].(string)
	delete(row, "proof")
	if proof != hash(row) {
		return nil
	}
	return row
}

// ArdiaRefusal is an optional diagnostic for a terminal operation. It never
// decides whether to free a reservation or permits another send.
func (e *Engine) ArdiaRefusal(o *Operation) string {
	if o == nil || o.Action != "create" || o.Stage != "create" || o.Status != "failed" ||
		o.Reason != "not_created" || o.Pending != nil || !e.ownerScope(o, nil) {
		return ""
	}
	r := readTurnJournal(o)
	if !e.ownerJournal(o, r) || !refusedBeforeSend(o, r) {
		return ""
	}
	row := sealedOwner(r, "closed")
	reason, _ := row["refusal"].(string)
	switch reason {
	case "browser_unavailable", "tab_unconfirmed", "group_unconfirmed", "identity_unconfirmed",
		"price_unconfirmed", "price_stale", "quota_unconfirmed", "selectors_unconfirmed",
		"configuration_invalid", "adapter_not_approved":
		return reason
	}
	return ""
}

package control

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"

	"fleet/internal/jsoncheck"
)

// Opt-in only for an installed owner. Recovery never issues another attach.
// An empty terminal can be used once if the controller, its local journal and
// the coordinator independently bind it to the same interrupted bootstrap.
const (
	ardiaAttachmentCapability = "ardia-check-attachment-v1"
	continueWait              = "continue_wait"
	waitReady                 = "turn_wait_ready"
	waitIssued                = "turn_wait_issued"
	inspectAttachment         = "check_attachment"
	startAttached             = "continue_bootstrap"
	checkReady                = "attachment_check_ready"
	checkStarted              = "attachment_check_started"
	startReady                = "attachment_start_ready"
	startIssued               = "attachment_start_issued"
)

func attachmentUsed(o *Operation) bool {
	return slices.ContainsFunc(o.Events, func(ev Event) bool {
		return ev.Stage == "bootstrap" && ev.Status == "running" && ev.Reason == startIssued
	})
}

// Only the current ticket may advance the handshake. A new claim resets the
// running reason and must begin with read-only check_bootstrap. Once issued,
// even a lost answer to continue_bootstrap can only lead to a result query.
func attachmentAction(o *Operation) string {
	switch o.Reason {
	case waitReady:
		return continueWait
	case checkReady:
		return inspectAttachment
	case startReady:
		return startAttached
	}
	return "check_bootstrap"
}

func (e *Engine) attachmentRecord(s *State, o *Operation) *turnRecord {
	if o == nil || o.Pending == nil || o.Pending.Endpoint == nil || o.ArdiaPolicy == "" || o.Status != "running" ||
		o.Ticket == "" || attachmentUsed(o) || !slices.Contains(e.Policy.Providers["openai"].Supports, ardiaAttachmentCapability) {
		return nil
	}
	r := e.ardiaRecord(s, o, o.Pending)
	if !e.ownerJournal(o, r) || r.Prep != nil || r.Archive != "" || r.ArchiveProof != "" || r.BeforeSend != "" ||
		r.External != o.Pending.ExternalID || r.Args.Port != o.Pending.Port || r.Args.Port <= 0 {
		return nil
	}
	return r
}

func (e *Engine) attachmentAllowed(s *State, o *Operation, armed bool) bool {
	r := e.attachmentRecord(s, o)
	return r != nil && attachmentEvidence(r, *o.Pending, armed)
}

// Only an explicit, sealed pause for this exact revision request permits
// another wait. The absence of a terminal or of its claim is never enough.
func (e *Engine) waitAllowed(s *State, o *Operation) bool {
	r := e.attachmentRecord(s, o)
	if r == nil || o.Task == nil || r.RefusalProof != "" || slices.ContainsFunc(o.Events, func(ev Event) bool {
		return ev.Stage == "bootstrap" && (ev.Reason == checkReady || ev.Reason == checkStarted || ev.Reason == startReady)
	}) {
		return false
	}
	owner := sealedOwner(r, "waiting")
	claim := attachmentClaim(*o.Pending)
	tab, _ := owner["tab"].(string)
	operator, _ := owner["operator"].(string)
	if len(owner) != 10 || len(claim) == 0 || owner["waitFor"] != attachmentDigest(claim) ||
		!ownerKey.MatchString(tab) || operator == "" || owner["window"] == nil || owner["window"] == "" {
		return false
	}
	dir := filepath.Join(os.Getenv("HOME"), ".local", "state", "fleet", "openai", "ardia")
	for _, path := range []string{filepath.Join(dir, r.Nonce+".attach"), filepath.Join(dir, "requests", r.ID+".json")} {
		if _, err := os.Lstat(path); !os.IsNotExist(err) {
			return false
		}
	}
	return true
}

// Accept only a narrow, non-terminal response. A partial response, an ID
// mismatch or even a premature result must never authorize the first write.
func (e *Engine) advanceAttachment(s *State, o *Operation, action string, r Reply) bool {
	if o.ArdiaPolicy == "" || o.Pending == nil || o.Pending.Endpoint == nil || r.ExternalID == "" ||
		r.ExternalID != o.Pending.ExternalID || r.ProbeID != o.Pending.ID || r.EnvironmentID != "" ||
		r.BootID != "" || r.Verified || !r.Expires.IsZero() {
		return false
	}
	switch {
	case action == "check_bootstrap" && o.Reason == "" && r.Status == "uncertain" &&
		r.Reason == "turn_unfinished" && e.waitAllowed(s, o):
		o.set("running", waitReady, e.now())
	case action == "check_bootstrap" && o.Reason == "" && r.Status == "uncertain" &&
		r.Reason == "attachment_unconfirmed" && e.attachmentAllowed(s, o, false):
		o.set("running", checkReady, e.now())
	case action == inspectAttachment && o.Reason == checkStarted && r.Status == "ok" &&
		r.Reason == "terminal_armed" && e.attachmentAllowed(s, o, true):
		o.set("running", startReady, e.now())
	default:
		return false
	}
	return true
}

func attachmentData(path string) []byte {
	st, err := os.Lstat(path)
	if err != nil || !filepath.IsAbs(path) || !st.Mode().IsRegular() || st.Mode().Perm() != 0600 ||
		st.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) || st.Sys().(*syscall.Stat_t).Nlink != 1 ||
		st.Size() <= 0 || st.Size() > 64<<10 {
		return nil
	}
	if real, err := filepath.EvalSymlinks(path); err != nil || real != path {
		return nil
	}
	raw, err := os.ReadFile(path)
	if err != nil || int64(len(raw)) != st.Size() || !jsoncheck.Unique(raw) {
		return nil
	}
	return raw
}

func attachmentDigest(b []byte) string { return fmt.Sprintf("%x", sha256.Sum256(b)) }

// The adapter normalizes an approved ASCII-only wire request before taking
// its exclusive claim. The claim must contain the entire original intent.
func attachmentClaim(c Call) []byte {
	b, err := wire(c)
	var doc map[string]any
	if err != nil || json.Unmarshal(b, &doc) != nil {
		return nil
	}
	delete(doc, "version")
	delete(doc, "provider")
	doc["target"] = c.Target
	canonical, _ := json.Marshal(doc)
	return canonical
}

func attachmentEvidence(r *turnRecord, c Call, armed bool) bool {
	root := filepath.Join(os.Getenv("HOME"), ".local", "state", "fleet", "openai")
	claim := attachmentData(filepath.Join(root, "ardia", r.Nonce+".attach"))
	if len(claim) == 0 || !bytes.Equal(claim, attachmentClaim(c)) {
		return false
	}
	owner := sealedOwner(r, "attached")
	operator, _ := owner["operator"].(string)
	tab, _ := owner["tab"].(string)
	if len(owner) != 10 || !ownerKey.MatchString(tab) || operator == "" || owner["window"] == nil || owner["window"] == "" {
		return false
	}
	task := "https://chatgpt.com/local/" + r.External
	observation := map[string]any{"task": task, "nonce": r.Nonce, "environment": "Fleet RC97 T3 Lab",
		"model": "GPT-6 Luna Light", "finished": true, "ready": true, "desktop": true, "control": false, "videos": 0}
	if hash(owner["observed"]) != hash(observation) {
		return false
	}
	path := filepath.Join(root, "ardia", "requests", r.ID+".json")
	if !armed {
		if _, err := os.Lstat(path); os.IsNotExist(err) {
			return true
		}
	}
	var row struct {
		ID        string         `json:"requestId"`
		Phase     string         `json:"phase"`
		Binding   map[string]any `json:"binding"`
		Observed  map[string]any `json:"observed"`
		Bootstrap map[string]any `json:"bootstrap"`
		Proof     string         `json:"attachmentProof"`
	}
	if strict(attachmentData(path), &row) != nil || row.ID != r.ID || row.Phase != "armed" ||
		hash(row.Bootstrap) != attachmentDigest(claim) || hash(row.Observed) != hash(observation) ||
		row.Binding["nonce"] != r.Nonce || row.Binding["task"] != task || row.Binding["profile"] != operator+"\nPro" ||
		row.Binding["model"] != observation["model"] || row.Binding["environment"] != observation["environment"] ||
		row.Binding["maxTurns"] != float64(1) || row.Binding["maxExtraCents"] != float64(0) {
		return false
	}
	seal := strings.Join([]string{"ardia-attachment-v1", r.ID, c.ID, r.External, r.Nonce, r.ConfigPin, attachmentDigest(claim)}, "\x00")
	return (!armed && row.Proof == "") || row.Proof == attachmentDigest([]byte(seal))
}

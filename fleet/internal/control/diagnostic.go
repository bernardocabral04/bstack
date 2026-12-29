package control

import (
	"bytes"
	"context"
	"crypto/sha256"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"time"
)

// Diagnostic is an opt-in lab run, one turn per request. The pinned launcher,
// shared with the standalone lab, owns the durable exclusive claim. RC68 runs
// from the CLI alone. Later releases also belong to the isolated manager.
type Diagnostic struct {
	Provider, ID, SHA, Confirm   string
	Included, VerifyOnly, Review bool
	Args                         []string
}

type DiagnosticResult struct {
	ID            string         `json:"requestId"`
	Provider      string         `json:"provider"`
	Status        string         `json:"status"`
	Reason        string         `json:"reason"`
	CanSend       bool           `json:"canSend"`
	VMAttestation bool           `json:"vmAttestation"`
	Automatic     bool           `json:"automatic"`
	Evidence      map[string]any `json:"evidence,omitempty"`
}

var (
	diagnosticSHA     = regexp.MustCompile("^[0-9a-f]{64}$")
	diagnosticOrigin  = regexp.MustCompile(`^https://([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$`)
	diagnosticTrigger = regexp.MustCompile("^trig_[A-Za-z0-9]{8,64}$")
)

func (d Diagnostic) Valid() bool {
	if (d.Provider != "openai" && d.Provider != "anthropic") || d.ID != "rc68-"+d.Provider && !d.managed() || !diagnosticSHA.MatchString(d.SHA) {
		return false
	}
	if d.VerifyOnly {
		return !d.Review && !d.Included && d.Confirm == "" && len(d.Args) == 0
	}
	if len(d.Args) != 2 || d.Review == d.Included {
		return false
	}
	if d.Provider == "anthropic" {
		return d.Included && d.Confirm == "" && d.Args[0] == "identity-v1" && diagnosticTrigger.MatchString(d.Args[1])
	}
	return d.Args[0] == "git-roundtrip-v1" && len(d.Args[1]) <= 261 && diagnosticOrigin.MatchString(d.Args[1]) &&
		(d.Review && d.Confirm == "" || d.Included && diagnosticSHA.MatchString(d.Confirm))
}

func diagnosticPrivate(path string, dir bool) bool {
	real, err := filepath.EvalSymlinks(path)
	if err != nil || !filepath.IsAbs(path) || real != path {
		return false
	}
	s, err := os.Lstat(path)
	return err == nil && s.Sys().(*syscall.Stat_t).Uid == uint32(os.Getuid()) && s.Mode().Perm()&0077 == 0 &&
		(dir && s.IsDir() || !dir && s.Mode().IsRegular() && s.Size() <= 1<<20)
}

func diagnosticFile(path, digest string) ([]byte, bool) {
	if !diagnosticPrivate(path, false) {
		return nil, false
	}
	b, err := os.ReadFile(path)
	return b, err == nil && fmt.Sprintf("%x", sha256.Sum256(b)) == digest
}

func (d Diagnostic) resume() bool {
	return d.Provider == "openai" && (d.ID == "rc71-resume-openai" || d.ID == "rc72-resume-openai")
}

func (d Diagnostic) release() string {
	if d.Provider == "openai" && (d.ID == "rc73-a-openai" || d.ID == "rc73-b-openai") {
		return "rc73"
	}
	if d.resume() {
		return strings.TrimSuffix(d.ID, "-resume-openai")
	}
	release, ok := strings.CutSuffix(d.ID, "-"+d.Provider)
	if !ok || release == "rc73" {
		return ""
	}
	return release
}

func (d Diagnostic) managed() bool {
	return managedProvider(d.release(), d.Provider)
}

func (d Diagnostic) end(status, reason string) DiagnosticResult {
	return DiagnosticResult{ID: d.ID, Provider: d.Provider, Status: status, Reason: reason}
}

// diagnosticSent is internal. The launcher confirmed the send and the
// evidence is still to be read.
const diagnosticSent = "submitted"

const diagnosticTimeout = 6 * time.Minute

type diagnosticLab struct {
	Diagnostic
	home, python, dir, script string
}

// Only the final verified evidence is returned. Never forward a program's
// stdout, stderr, routine ID, URL, token or provider-supplied error text.
func (d Diagnostic) Run(ctx context.Context, home, python string, in io.Reader) DiagnosticResult {
	if d.managed() {
		return d.manage(ctx, home, python, in)
	}
	return d.direct(ctx, home, python, in)
}

func (d Diagnostic) direct(ctx context.Context, home, python string, in io.Reader) DiagnosticResult {
	l, res := d.open(home, python)
	if l == nil {
		return res
	}
	if !d.VerifyOnly {
		if d.Review {
			return l.review(ctx)
		}
		token, res := l.prepare(in)
		if res.Status != "" {
			return res
		}
		if res = l.send(ctx, token); res.Status != diagnosticSent {
			return res
		}
	}
	return l.verify(ctx)
}

func (d Diagnostic) open(home, python string) (*diagnosticLab, DiagnosticResult) {
	if !d.Valid() || !filepath.IsAbs(python) {
		return nil, d.end("blocked", "diagnostic_unavailable")
	}
	dir := filepath.Join(home, ".local/state/fleet", d.ID)
	script := filepath.Join(dir, map[string]string{"openai": "foreground.py", "anthropic": "boot.py"}[d.Provider])
	if !diagnosticPrivate(dir, true) {
		return nil, d.end("blocked", "private_directory_required")
	}
	if _, ok := diagnosticFile(script, d.SHA); !ok {
		return nil, d.end("blocked", "diagnostic_not_approved")
	}
	return &diagnosticLab{d, home, python, dir, script}, DiagnosticResult{}
}

func (l *diagnosticLab) call(ctx context.Context, input io.Reader, args ...string) (map[string]any, int) {
	if _, ok := diagnosticFile(l.script, l.SHA); !ok {
		return nil, -1
	}
	bounded, cancel := context.WithTimeout(ctx, diagnosticTimeout)
	defer cancel()
	cmd := exec.CommandContext(bounded, l.python, append([]string{"-IB", "-X", "pycache_prefix=/dev/null", l.script}, args...)...)
	cmd.Dir = l.dir
	cmd.Env = []string{"HOME=" + l.home, "PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "LANG=C.UTF-8"}
	cmd.WaitDelay = 2 * time.Second
	var output limited
	cmd.Stdout, cmd.Stdin = &output, input
	err := cmd.Run()
	var p map[string]any
	if bounded.Err() != nil || cmd.ProcessState == nil || err != nil && cmd.ProcessState.Success() || strict(output.buf.Bytes(), &p) != nil {
		return nil, -1
	}
	return p, cmd.ProcessState.ExitCode()
}

// An existing or unreadable marker rules out another launch, even when
// the provider response was lost or the first client is still running.
func (l *diagnosticLab) reserved() bool {
	for _, name := range []string{"attempt.json", "reservation.json", "session.json", "result.json"} {
		if _, err := os.Lstat(filepath.Join(l.dir, name)); !os.IsNotExist(err) {
			return true
		}
	}
	return false
}

func (l *diagnosticLab) attempted() bool {
	return diagnosticPrivate(filepath.Join(l.dir, "attempt.json"), false)
}

func (l *diagnosticLab) review(ctx context.Context) DiagnosticResult {
	if l.reserved() {
		return l.end("uncertain", "reconcile_only")
	}
	p, code := l.call(ctx, nil, "review", l.Args[1])
	if code == 0 && p["state"] == "review_required" && p["canSend"] == false && p["origin"] == l.Args[1] &&
		p["maxTurns"] == float64(1) && p["maxCostCents"] == float64(0) && matches(p, "digest", diagnosticSHA) &&
		matches(p, "accountRef", diagnosticAccount) && matches(p, "projectRef", diagnosticProject) {
		res := l.end("planned", "review_required")
		res.Evidence = map[string]any{"digest": p["digest"], "accountRef": p["accountRef"], "projectRef": p["projectRef"], "maxTurns": 1, "maxCostCents": 0}
		return res
	}
	if l.reserved() {
		return l.end("uncertain", "reconcile_only")
	}
	return l.end("blocked", diagnosticReason(p, "review_failed"))
}

// prepare holds every refusal that needs no launcher. An empty status means
// that the launch may proceed.
func (l *diagnosticLab) prepare(in io.Reader) ([]byte, DiagnosticResult) {
	if l.reserved() {
		return nil, l.end("uncertain", "reconcile_only")
	}
	if l.Provider == "openai" {
		raw, ok := diagnosticFile(filepath.Join(l.dir, "review-"+l.Confirm+".json"), l.Confirm)
		var plan map[string]any
		if !ok || strict(raw, &plan) != nil || plan["origin"] != l.Args[1] || plan["maxTurns"] != float64(1) || plan["maxCostCents"] != float64(0) {
			return nil, l.end("blocked", "review_invalid")
		}
		return nil, DiagnosticResult{}
	}
	token, err := io.ReadAll(io.LimitReader(in, 1025))
	if err != nil || len(bytes.TrimSpace(token)) == 0 || len(token) > 1024 {
		return nil, l.end("blocked", "routine_token_invalid")
	}
	return token, DiagnosticResult{}
}

// send launches once. Only an explicit refusal without any marker counts as
// blocked. Everything else rules out another launch.
func (l *diagnosticLab) send(ctx context.Context, token []byte) DiagnosticResult {
	var p map[string]any
	var code int
	if l.Provider == "openai" {
		p, code = l.call(ctx, nil, "send", "--confirm", l.Confirm, "--private-included-only")
	} else {
		p, code = l.call(ctx, bytes.NewReader(token), "fire", l.Args[1], "--included-only")
	}
	if code != 0 || p["canSend"] != false || (l.Provider == "openai" && p["state"] != "submitted_for_execution") ||
		(l.Provider == "anthropic" && (p["status"] != "ok" || p["reason"] != "session_bound" || p["version"] != float64(1))) {
		if !l.reserved() && (p["status"] == "blocked" || p["state"] == "blocked") {
			return l.end("blocked", diagnosticReason(p, "launch_blocked"))
		}
		return l.end("uncertain", diagnosticReason(p, "reconcile_only"))
	}
	return l.end(diagnosticSent, "result_pending")
}

func (l *diagnosticLab) verify(ctx context.Context) DiagnosticResult {
	if !l.attempted() {
		return l.end("uncertain", "attempt_unconfirmed")
	}
	p, code := l.call(ctx, nil, "verify")
	if code != 0 {
		return l.end("uncertain", diagnosticReason(p, "reconcile_only"))
	}
	evidence, ok := l.verified(p)
	if !ok {
		return l.end("uncertain", "invalid_receipt")
	}
	res := l.end("succeeded", "receipt_verified")
	res.Evidence = evidence
	res.Automatic = p["sessionSource"] != "official_routine_history"
	return res
}

var (
	diagnosticAccount = regexp.MustCompile("^acct-[0-9a-f]{24}$")
	diagnosticProject = regexp.MustCompile("^proj-[0-9a-f]{24}$")
	diagnosticReceipt = regexp.MustCompile("^FLEET_RC(6[89]|70|7[12](_RESUME)?|73_[AB]) [0-9a-f]{40} [0-9a-f]{64}$")
	diagnosticTask    = regexp.MustCompile("^task-[0-9a-f]{24}$")
	diagnosticBoot    = regexp.MustCompile("^[0-9a-f]{12}$")
)

func matches(p map[string]any, k string, r *regexp.Regexp) bool {
	s, ok := p[k].(string)
	return ok && r.MatchString(s)
}

func diagnosticReason(p map[string]any, fallback string) string {
	switch p["reason"] {
	case "review_expired", "review_invalid", "receiver_unreachable", "receiver_mismatch", "receiver_changed", "receiver_expiring",
		"configuration_changed", "dedicated_client_required", "client_mismatch", "budget_unproven", "wrong_image", "turn_not_completed",
		"receipt_conflict", "receipt_mismatch", "receipt_missing", "reply_conflict", "command_conflict", "receipt_outside_window",
		"boot_changed", "state_missing", "state_changed", "thread_mismatch", "turn_overlap_unproven", "first_receipt_required", "idle_window_pending",
		"result_pending", "held_result_unconfirmed", "create_unconfirmed", "routine_rate_limited", "routine_token_invalid",
		"routine_refused", "routine_missing", "routine_forbidden", "routine_unreachable", "name_not_connected", "plan_expired":
		return p["reason"].(string)
	}
	return fallback
}

func (d Diagnostic) verified(p map[string]any) (map[string]any, bool) {
	if p["canSend"] != false {
		return nil, false
	}
	if d.Provider == "openai" {
		prefix := "FLEET_" + strings.ToUpper(strings.ReplaceAll(strings.TrimSuffix(d.ID, "-openai"), "-", "_"))
		evidence := map[string]any{"source": p["source"], "receipt": p["receipt"], "threadRef": p["threadRef"]}
		if d.release() == "rc73" {
			work, workOK := p["workOverlap"].(bool)
			distinct, bootOK := p["distinctBoot"].(bool)
			if p["turnOverlap"] != true || !workOK || !bootOK || !matches(p, "bootDigest", diagnosticBoot) ||
				!matches(p, "peerThreadRef", diagnosticTask) || p["peerThreadRef"] == p["threadRef"] {
				return nil, false
			}
			evidence["turnOverlap"], evidence["workOverlap"] = true, work
			evidence["bootDigest"], evidence["distinctBoot"] = p["bootDigest"], distinct
			evidence["peerThreadRef"] = p["peerThreadRef"]
		}
		if len(p) != len(evidence)+3 || p["state"] != "receipt_verified" || p["source"] != "signed_https" || p["vmAttestation"] != false ||
			!matches(p, "receipt", diagnosticReceipt) || !strings.HasPrefix(p["receipt"].(string), prefix+" ") || !matches(p, "threadRef", diagnosticTask) {
			return nil, false
		}
		return evidence, true
	}
	if p["version"] != float64(1) || p["status"] != "ok" || p["reason"] != "verified" || p["id"] != d.ID ||
		p["origin"] != "another_machine" || p["key"] != "used" || !matches(p, "bootDigest", diagnosticBoot) ||
		(p["sessionSource"] != "routine_fire" && p["sessionSource"] != "official_routine_history") {
		return nil, false
	}
	for _, k := range []string{"storedOnce", "keyDeleted", "exactRepetitionNotStored", "otherResultRefused", "sameAnswer"} {
		if p[k] != true {
			return nil, false
		}
	}
	return map[string]any{"source": "signed_https", "sessionSource": p["sessionSource"], "bootDigest": p["bootDigest"]}, true
}

package control

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// A launcher that logs each action and answers with a fixed file.
const diagnosticLauncher = `
import sys
from pathlib import Path
with open("calls", "a") as out: print(sys.argv[1], file=out)
sys.stdin.read()
print(Path(sys.argv[1]).read_text())
sys.exit(1)
`

func diagnosticEngine(t *testing.T) (*Engine, *diagnosticLab, *time.Time) {
	t.Helper()
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	sha := fmt.Sprintf("%x", sha256.Sum256([]byte(diagnosticLauncher)))
	d := Diagnostic{Provider: "anthropic", ID: "rc69-anthropic", SHA: sha, Included: true, Args: []string{"identity-v1", "trig_abcdefgh"}}
	root := filepath.Join(home, ".local/state/fleet")
	for path, text := range map[string]string{
		"rc69-anthropic/boot.py": diagnosticLauncher,
		"rc69/policy.json":       `{"version":1,"manager":{"id":"test","failoverSeconds":3},"diagnostics":{"anthropic":"` + sha + `"}}`,
	} {
		if err := os.MkdirAll(filepath.Dir(filepath.Join(root, path)), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(root, path), []byte(text), 0600); err != nil {
			t.Fatal(err)
		}
	}
	python := ""
	for _, p := range []string{"/usr/bin/python3", "/opt/homebrew/bin/python3", "/usr/local/bin/python3"} {
		if _, err := os.Stat(p); err == nil {
			python = p
			break
		}
	}
	e, err := DiagnosticHome(home, python, "rc69")
	if err != nil {
		t.Fatal(err)
	}
	now := time.Unix(1600000000, 0).UTC()
	e.Now = func() time.Time { return now }
	l, res := d.open(home, python)
	if l == nil {
		t.Fatal(res)
	}
	return e, l, &now
}

func (l *diagnosticLab) put(t *testing.T, name, text string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(l.dir, name), []byte(text), 0600); err != nil {
		t.Fatal(err)
	}
}

func (l *diagnosticLab) calls() string {
	b, _ := os.ReadFile(filepath.Join(l.dir, "calls"))
	return strings.Join(strings.Fields(string(b)), " ")
}

func tick(t *testing.T, e *Engine) *DiagnosticRecord {
	t.Helper()
	if err := e.Tick(ctx, e.leader.Writer); err != nil {
		t.Fatal(err)
	}
	return state(t, e).Diagnostics["rc69-anthropic"]
}

func TestDiagnosticSend(t *testing.T) {
	e, l, _ := diagnosticEngine(t)
	if r := l.submit(ctx, e, []byte("token")); r.Status != "blocked" || r.Reason != "manager_inactive" || l.calls() != "" {
		t.Fatal(r)
	}
	elected(t, e, nil)
	// An explicit refusal without a reservation allows a corrected request.
	l.put(t, "fire", `{"status":"blocked","reason":"plan_expired"}`)
	if r := l.submit(ctx, e, []byte("token")); r.Status != "blocked" || r.Reason != "plan_expired" {
		t.Fatal(r)
	}
	// An unreadable answer does not, even without any marker from the launcher.
	l.put(t, "fire", "")
	for range 2 {
		if r := l.submit(ctx, e, []byte("token")); r.Status != "uncertain" || r.Reason != "reconcile_only" {
			t.Fatal(r)
		}
	}
	if l.calls() != "fire fire" {
		t.Fatal(l.calls())
	}
}

func TestDiagnosticInterruptedClient(t *testing.T) {
	e, l, now := diagnosticEngine(t)
	w := elected(t, e, nil)
	// The CLI process died between its intent and the launcher's answer.
	if err := e.update(func(s *State) error {
		s.Diagnostics = map[string]*DiagnosticRecord{l.ID: {DiagnosticResult: l.end("sending", ""), SHA: l.SHA, Ticket: "lost", Created: *now, Until: now.Add(diagnosticSending)}}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if r := tick(t, w); r.Status != "sending" {
		t.Fatal("read during a send", r)
	}
	*now = now.Add(diagnosticSending)
	if r := tick(t, w); r.Status != "uncertain" || r.Reason != "attempt_unconfirmed" || r.Checks != 1 {
		t.Fatal(r)
	}
	// A changed launcher stays pending. It never becomes a permission to send.
	l.put(t, "boot.py", "changed")
	*now = now.Add(time.Hour)
	if r := tick(t, w); r.Status != "uncertain" || r.Reason != "diagnostic_not_approved" {
		t.Fatal(r)
	}
	_ = e.update(func(s *State) error { s.Heartbeat = *now; return nil })
	if r := l.submit(ctx, e, []byte("token")); r.Status != "uncertain" || l.calls() != "" {
		t.Fatal(r, l.calls())
	}
}

func TestDiagnosticSpacingAndTakeover(t *testing.T) {
	e, l, now := diagnosticEngine(t)
	reads := 0
	answer := l.end("uncertain", "create_unconfirmed")
	var during func()
	e.verify = func(context.Context, Diagnostic) DiagnosticResult {
		reads++
		if during != nil {
			during()
		}
		return answer
	}
	w := elected(t, e, nil)
	if err := e.update(func(s *State) error {
		s.Diagnostics = map[string]*DiagnosticRecord{l.ID: {DiagnosticResult: answer, SHA: l.SHA, Created: *now}}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	for _, step := range []struct {
		after time.Duration
		reads int
	}{{0, 1}, {4 * time.Second, 1}, {time.Second, 2}, {time.Hour, 3}, {4 * time.Minute, 3}, {time.Minute, 4}} {
		*now = now.Add(step.after)
		tick(t, w)
		if reads != step.reads {
			t.Fatal(step, reads)
		}
	}
	// A manager replaced during its reading cannot store the answer.
	*now = now.Add(time.Hour)
	answer = l.end("succeeded", "receipt_verified")
	var next *Engine
	during = func() { during = nil; next = elected(t, e, state(t, e)) }
	if err := w.Tick(ctx, w.leader.Writer); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	if r := state(t, e).Diagnostics[l.ID]; r.Status != "uncertain" {
		t.Fatal(r)
	}
	if r := tick(t, next); r.Status != "succeeded" || r.Epoch != 2 || reads != 6 {
		t.Fatal(r, reads)
	}
	*now = now.Add(24 * time.Hour)
	if tick(t, next); reads != 6 {
		t.Fatal("read after the proof")
	}
	if s := state(t, e); s.Version != 13 || len(s.Machines)+len(s.Jobs)+len(s.Operations) != 0 {
		t.Fatal(s)
	}
}

// Neither store can be opened by the other kind of manager.
func TestDiagnosticIsolation(t *testing.T) {
	e, l, now := diagnosticEngine(t)
	if err := e.update(func(s *State) error {
		s.Diagnostics = map[string]*DiagnosticRecord{l.ID: {DiagnosticResult: l.end("uncertain", "result_pending"), SHA: l.SHA, Created: *now}}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	daily := *e
	daily.Policy.Diagnostics = nil
	if _, err := daily.Read(); !errors.Is(err, ErrPolicy) {
		t.Fatal(err)
	}
	other := managedLab(t)
	submit(t, other, create("first"), "queued")
	other.Simulated, other.Policy.Diagnostics = true, e.Policy.Diagnostics
	if _, err := other.Read(); !errors.Is(err, ErrPolicy) {
		t.Fatal(err)
	}
	for _, key := range []string{TransportHomeEnv, RenewalEnv} {
		t.Run(key, func(t *testing.T) {
			t.Setenv(key, "x")
			if err := e.DiagnosticDaemon(ctx, true, false); !errors.Is(err, ErrPolicy) {
				t.Fatal(err)
			}
		})
	}
}

func TestDiagnosticRC72Window(t *testing.T) {
	d := Diagnostic{Provider: "openai", ID: "rc72-resume-openai", SHA: strings.Repeat("a", 64), VerifyOnly: true}
	if !d.Valid() || d.release() != "rc72" {
		t.Fatal(d)
	}
	checked := time.Unix(1700000000, 0).UTC()
	r := &DiagnosticRecord{SHA: d.SHA, Checked: checked, DiagnosticResult: DiagnosticResult{Status: "succeeded", Reason: "receipt_verified", Automatic: true}}
	s := &State{Diagnostics: map[string]*DiagnosticRecord{"rc71-openai": r}}
	if _, why := d.prerequisite(s, checked.Add(time.Hour)); why != "first_receipt_required" {
		t.Fatal("cross-release", why)
	}
	s.Diagnostics["rc72-openai"] = r
	if _, why := d.prerequisite(s, checked.Add(time.Hour-time.Nanosecond)); why != "idle_window_pending" {
		t.Fatal("early", why)
	}
	if first, why := d.prerequisite(s, checked.Add(time.Hour)); why != "" || first != r {
		t.Fatal("ready", why)
	}
	r.Checked = time.Time{}
	if _, why := d.prerequisite(s, checked.Add(time.Hour)); why != "idle_window_pending" {
		t.Fatal("missing timestamp", why)
	}
}

func TestDiagnosticRC73Evidence(t *testing.T) {
	d := Diagnostic{ID: "rc73-a-openai", Provider: "openai", SHA: strings.Repeat("a", 64), VerifyOnly: true}
	if !d.Valid() || d.release() != "rc73" || d.resume() {
		t.Fatal(d)
	}
	p := map[string]any{
		"state": "receipt_verified", "source": "signed_https", "canSend": false, "vmAttestation": false,
		"receipt":   "FLEET_RC73_A " + strings.Repeat("0", 40) + " " + strings.Repeat("1", 64),
		"threadRef": "task-0123456789abcdef01234567", "peerThreadRef": "task-1123456789abcdef01234567",
		"turnOverlap": true, "workOverlap": true, "distinctBoot": false, "bootDigest": "123456789abc",
	}
	if _, ok := d.verified(p); !ok {
		t.Fatal(p)
	}
	for key, bad := range map[string]any{
		"receipt":       strings.Replace(p["receipt"].(string), "_A", "_B", 1),
		"peerThreadRef": p["threadRef"], "turnOverlap": false, "workOverlap": nil, "distinctBoot": "true", "bootDigest": "raw",
	} {
		old := p[key]
		p[key] = bad
		if _, ok := d.verified(p); ok {
			t.Fatal(key)
		}
		p[key] = old
	}
}

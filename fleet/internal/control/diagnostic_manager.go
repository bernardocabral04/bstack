package control

import (
	"context"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"time"
)

// The diagnostic manager is the ordinary elected manager over its own private
// folder. It never opens the operator's policy or inventory, holds no
// machines, jobs or operations, and only reads evidence. The CLI performs the
// single send, because only its stdin ever carries the routine token.
func managedProvider(release, provider string) bool {
	switch release {
	case "rc69":
		return provider == "openai" || provider == "anthropic"
	case "rc70", "rc71", "rc72", "rc73":
		return provider == "openai"
	}
	return false
}

// Longer than the launcher's own limit. After it, a client that died between
// its intent and its answer leaves the request to the manager.
const diagnosticSending = diagnosticTimeout + time.Minute

type DiagnosticRecord struct {
	DiagnosticResult
	SHA     string    `json:"sha256"`
	Ticket  string    `json:"ticket,omitempty"`
	Until   time.Time `json:"until,omitzero"`
	Created time.Time `json:"createdAt"`
	Checked time.Time `json:"checkedAt,omitzero"`
	Checks  int       `json:"checks,omitempty"`
	Epoch   uint64    `json:"epoch,omitempty"` // manager grant of the last check
}

// due spaces the readings from five seconds up to five minutes, so a receipt
// recovered later by the operator is still noticed.
func (r *DiagnosticRecord) due(now time.Time) bool {
	switch r.Status {
	case "sending":
		return !r.Until.After(now)
	case "uncertain":
		return r.Checked.IsZero() || now.Sub(r.Checked) >= min(max(r.Checked.Sub(r.Created)/4, 5*time.Second), 5*time.Minute)
	}
	return false
}

func (e *Engine) validDiagnostics(s *State) bool {
	if e.Policy.Diagnostics == nil {
		return len(s.Diagnostics) == 0
	}
	if e.Simulated || s.Mirror != nil || len(s.Machines)+len(s.Operations)+len(s.Jobs)+len(s.Links)+len(s.Migrations)+len(s.Inferences) != 0 {
		return false
	}
	for id, r := range s.Diagnostics {
		if r == nil || r.ID != id || !managedProvider(e.diagnosticRelease, r.Provider) || (Diagnostic{ID: id, Provider: r.Provider}).release() != e.diagnosticRelease || !diagnosticSHA.MatchString(r.SHA) || r.CanSend || r.VMAttestation ||
			!slices.Contains([]string{"sending", "uncertain", "blocked", "succeeded"}, r.Status) || (r.Status == "sending") != (r.Ticket != "") {
			return false
		}
	}
	return true
}

func DiagnosticRelease(release string) bool {
	return managedProvider(release, "openai")
}

// DiagnosticHome opens the isolated manager. ErrMissing means that the
// operator never opted in. Its file accepts nothing else, so it cannot
// approve a provider, a budget or a remote authority.
func DiagnosticHome(home, python, release string) (*Engine, error) {
	if !DiagnosticRelease(release) {
		return nil, ErrInput
	}
	dir := filepath.Join(home, ".local/state/fleet", release)
	path := filepath.Join(dir, "policy.json")
	if _, err := os.Lstat(path); os.IsNotExist(err) {
		return nil, ErrMissing
	}
	if !filepath.IsAbs(home) || !filepath.IsAbs(python) || !diagnosticPrivate(dir, true) || !diagnosticPrivate(path, false) {
		return nil, ErrPolicy
	}
	raw, err := os.ReadFile(path)
	var p struct {
		Version     int               `json:"version"`
		Manager     Manager           `json:"manager"`
		Diagnostics map[string]string `json:"diagnostics"`
	}
	if err != nil || strict(raw, &p) != nil || p.Version != 1 || !p.Manager.valid() || p.Manager.Path != "" || len(p.Diagnostics) == 0 {
		return nil, ErrPolicy
	}
	for provider, sha := range p.Diagnostics {
		if !managedProvider(release, provider) || !diagnosticSHA.MatchString(sha) {
			return nil, ErrPolicy
		}
	}
	e := &Engine{diagnosticRelease: release, livePolicy: true, Path: filepath.Join(dir, "fleet.sqlite"), Policy: Policy{Version: 1, Manager: &p.Manager, Diagnostics: p.Diagnostics}}
	e.reload = func() (*Engine, error) { return DiagnosticHome(home, python, release) }
	e.verify = func(ctx context.Context, d Diagnostic) DiagnosticResult {
		l, res := d.open(home, python)
		if l == nil {
			return res
		}
		return l.verify(ctx)
	}
	return e, nil
}

// DiagnosticDaemon runs the real manager loop. Options meant for the daily
// service would make this process act outside its folder.
func (e *Engine) DiagnosticDaemon(ctx context.Context, once, watch bool) error {
	if e.Policy.Diagnostics == nil {
		return ErrPolicy
	}
	for _, key := range []string{TransportHomeEnv, RenewalEnv} {
		if _, ok := os.LookupEnv(key); ok {
			return fmt.Errorf("%w: %s", ErrPolicy, "daily_service_option")
		}
	}
	if watch {
		return e.WatchManager(ctx, once)
	}
	return e.Daemon(ctx, once)
}

func (e *Engine) DiagnosticStatus(ctx context.Context) (any, error) {
	m, err := e.exchangeManager(ctx, "status", grant{})
	if err != nil {
		return nil, err
	}
	s, err := e.readManager(ctx)
	if err != nil {
		return nil, err
	}
	requests := s.Diagnostics
	if requests == nil {
		requests = map[string]*DiagnosticRecord{}
	}
	return map[string]any{"manager": m, "requests": requests}, nil
}

// diagnosticPass reads each unfinished request once. It has no way to send.
// A replaced manager cannot commit its answer. Its successor reads again.
func (e *Engine) diagnosticPass(ctx context.Context) error {
	s, err := e.Read()
	if err != nil {
		return err
	}
	for _, id := range slices.Sorted(maps.Keys(s.Diagnostics)) {
		r := s.Diagnostics[id]
		if !r.due(e.now()) {
			continue
		}
		d := Diagnostic{Provider: r.Provider, ID: id, SHA: r.SHA, VerifyOnly: true}
		res := d.end("uncertain", "diagnostic_not_approved")
		if e.Policy.Diagnostics[r.Provider] == r.SHA {
			res = e.verify(ctx, d)
		}
		if ctx.Err() != nil {
			return ctx.Err()
		}
		if d.resume() && res.Status == "succeeded" {
			first, reason := d.prerequisite(s, r.Created)
			if reason != "" {
				res = d.end("uncertain", reason)
			} else if first.Evidence["threadRef"] != res.Evidence["threadRef"] {
				res = d.end("uncertain", "thread_mismatch")
			}
		}
		if res.Status != "succeeded" {
			// Never "blocked", which would allow another send.
			res.Status = "uncertain"
		}
		err := e.update(func(s *State) error {
			now := s.Diagnostics[id]
			if now == nil || !now.Created.Equal(r.Created) || !now.due(e.now()) {
				return nil
			}
			now.DiagnosticResult, now.Ticket, now.Until = res, "", time.Time{}
			now.Checked, now.Epoch = e.now(), s.Leadership.Epoch
			now.Checks++
			return nil
		})
		if err != nil {
			return err
		}
	}
	return nil
}

// managing requires a live grant, so nothing is sent without a manager
// already in place to collect the answer.
func (e *Engine) managing(s *State) bool {
	return s.Owner != "" && e.now().Sub(s.Heartbeat) < time.Duration(e.Policy.Manager.FailoverSeconds)*time.Second
}

func (d Diagnostic) manage(ctx context.Context, home, python string, in io.Reader) DiagnosticResult {
	l, res := d.open(home, python)
	if l == nil {
		return res
	}
	e, err := DiagnosticHome(home, python, d.release())
	switch {
	case errors.Is(err, ErrMissing) && d.VerifyOnly:
		return l.verify(ctx) // Without a manager, the same reading as RC68.
	case errors.Is(err, ErrMissing):
		return d.end("blocked", "manager_not_configured")
	case err != nil:
		return d.end("blocked", "invalid_policy")
	case e.Policy.Diagnostics[d.Provider] != d.SHA:
		return d.end("blocked", "diagnostic_not_approved")
	}
	s, err := e.readManager(ctx)
	if errors.Is(err, ErrPolicy) {
		return d.end("blocked", "invalid_policy")
	} else if err != nil {
		if d.VerifyOnly || l.reserved() {
			return d.end("uncertain", "manager_state_unavailable")
		}
		return d.end("blocked", "manager_state_unavailable")
	}
	if d.resume() {
		if _, reason := d.prerequisite(s, e.now()); reason != "" {
			return d.end("blocked", reason)
		}
	}
	if d.VerifyOnly {
		return l.consult(e, s)
	}
	if r := s.Diagnostics[d.ID]; r != nil && r.Status != "blocked" {
		return d.end("uncertain", "reconcile_only")
	}
	if d.Review {
		return l.review(ctx)
	}
	token, res := l.prepare(in)
	if res.Status != "" {
		return res
	}
	return l.submit(ctx, e, token)
}

// RC72 counts a full hour from the manager's first confirmation. On
// reconciliation check the original intent time, not the time of this read.
func (d Diagnostic) prerequisite(s *State, at time.Time) (*DiagnosticRecord, string) {
	r := s.Diagnostics[d.release()+"-openai"]
	if r == nil || r.SHA != d.SHA || r.Status != "succeeded" || r.Reason != "receipt_verified" || !r.Automatic {
		return nil, "first_receipt_required"
	}
	if d.release() == "rc72" && (r.Checked.IsZero() || at.Before(r.Checked.Add(time.Hour))) {
		return nil, "idle_window_pending"
	}
	return r, ""
}

// submit commits the intent before the launcher starts. Until an explicit
// refusal is stored, the request can only be read.
func (l *diagnosticLab) submit(ctx context.Context, e *Engine, token []byte) DiagnosticResult {
	ticket := NewID()
	refused := ""
	err := e.update(func(s *State) error {
		refused = ""
		if r := s.Diagnostics[l.ID]; r != nil && r.Status != "blocked" {
			refused = "reconcile_only"
			return ErrConflict
		}
		if l.resume() {
			if _, reason := l.prerequisite(s, e.now()); reason != "" {
				refused = reason
				return ErrConflict
			}
		}
		if !e.managing(s) {
			refused = "manager_inactive"
			return ErrConflict
		}
		if s.Diagnostics == nil {
			s.Diagnostics = map[string]*DiagnosticRecord{}
		}
		now := e.now()
		s.Diagnostics[l.ID] = &DiagnosticRecord{DiagnosticResult: l.end("sending", ""), SHA: l.SHA, Ticket: ticket, Created: now, Until: now.Add(diagnosticSending)}
		return nil
	})
	switch {
	case refused == "manager_inactive", refused == "idle_window_pending", refused == "first_receipt_required":
		return l.end("blocked", refused)
	case refused != "":
		return l.end("uncertain", refused)
	case err != nil:
		// The commit may have landed. Nothing was launched, but do not guess.
		return l.end("uncertain", "manager_state_unavailable")
	}
	res := l.send(ctx, token)
	if res.Status == diagnosticSent {
		res.Status = "uncertain"
	}
	err = e.update(func(s *State) error {
		r := s.Diagnostics[l.ID]
		if r == nil || r.Ticket != ticket {
			return ErrConflict
		}
		r.DiagnosticResult, r.Ticket, r.Until = res, "", time.Time{}
		return nil
	})
	if err != nil {
		return l.end("uncertain", "reconcile_only")
	}
	return res
}

// consult returns what the manager stored. A launcher that already holds an
// attempt from outside this manager is handed over to it, for reading only.
func (l *diagnosticLab) consult(e *Engine, s *State) DiagnosticResult {
	r := s.Diagnostics[l.ID]
	if (r == nil || r.Status == "blocked") && !l.attempted() {
		return l.end("uncertain", "attempt_unconfirmed")
	}
	if r == nil || r.Status == "blocked" {
		err := e.update(func(s *State) error {
			if old := s.Diagnostics[l.ID]; old != nil && old.Status != "blocked" {
				r = old
				return nil
			}
			if s.Diagnostics == nil {
				s.Diagnostics = map[string]*DiagnosticRecord{}
			}
			r = &DiagnosticRecord{DiagnosticResult: l.end("uncertain", "result_pending"), SHA: l.SHA, Created: e.now()}
			s.Diagnostics[l.ID] = r
			return nil
		})
		if err != nil {
			return l.end("uncertain", "manager_state_unavailable")
		}
	}
	switch {
	case r.SHA != l.SHA:
		return l.end("blocked", "diagnostic_not_approved")
	case r.Status == "succeeded":
		return r.DiagnosticResult
	case !e.managing(s):
		return l.end("uncertain", "manager_inactive")
	case r.Status == "sending":
		return l.end("uncertain", "result_pending")
	}
	return r.DiagnosticResult
}

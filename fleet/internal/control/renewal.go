package control

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"
)

// RenewalEnv opts a manager daemon into automatic renewal of the CPA grants
// issued by the integrations verifier (RC30). It lists the machines by name,
// separated by commas. Unset leaves the daemon exactly as before. The
// verifier must also allow it, globally and for each machine.
const RenewalEnv = "FLEET_DAEMON_CPA_RENEW"

const (
	renewalAction  = "cpa-renew"
	renewalMax     = 32
	renewalRetry   = 5 * time.Minute
	renewalBlocked = 15 * time.Minute
	grantMinLeft   = 10 * time.Minute
	grantMaxTTL    = 24 * time.Hour
)

var (
	// ErrRenewalBlocked: the status file cannot be kept, so the local record
	// that prevents a repeated call is lost. The manager stops.
	ErrRenewalBlocked = errors.New("cpa_renewal_blocked")
	// ErrRenewalUncertain: with --once, a renewal outcome is not confirmed.
	ErrRenewalUncertain = errors.New("cpa_renewal_uncertain")
)

// A renewal that ended in one of these never runs again for that generation
// and environment. Only a new generation, or the operator deleting the
// record, clears it.
var renewalFinal = []string{
	"cpa_grant_state_mismatch",
	"cpa_grant_revoked", "stale_generation", "generation_mismatch", "identity_mismatch",
	"environment_mismatch", "provider_mismatch", "marker_mismatch", "reply_mismatch",
}

type renewals struct {
	Names []string
	Path  string
}

type renewalRecord struct {
	Generation    int       `json:"generation"`
	EnvironmentID string    `json:"environmentId"`
	Status        string    `json:"status"`
	Reason        string    `json:"reason"`
	Request       string    `json:"requestId,omitempty"`
	Expires       time.Time `json:"expiresAt"`
	Checked       time.Time `json:"checkedAt"`
	Next          time.Time `json:"nextAt"`
	Stopped       bool      `json:"stopped,omitempty"`
}

type renewalStatus struct {
	Version  int                      `json:"version"`
	Machines map[string]renewalRecord `json:"machines"`
}

// daemonRenewal resolves the opt-in before any election and refuses a bad
// configuration without calling the verifier.
func daemonRenewal(e *Engine) (*renewals, error) {
	raw, ok := os.LookupEnv(RenewalEnv)
	if !ok {
		return nil, nil
	}
	fail := func(why string) (*renewals, error) { return nil, fmt.Errorf("%w: %s", ErrPolicy, why) }
	if e.Policy.Manager == nil || e.Policy.Manager.Path != "" {
		// Only the process that owns the inventory knows each machine's identity.
		return fail("cpa_renewal_requires_local_manager")
	}
	names := strings.Split(raw, ",")
	if raw == "" || len(names) > renewalMax {
		return fail("cpa_renewal_list_invalid")
	}
	for i, n := range names {
		if !nameRE.MatchString(n) || slices.Contains(names[:i], n) {
			return fail("cpa_renewal_list_invalid")
		}
	}
	if e.Invoke == nil && (e.Simulated || !pinned(e.Policy.Integrations)) {
		return fail("integrations_not_pinned")
	}
	r := &renewals{Names: names, Path: filepath.Join(filepath.Dir(e.Path), "cpa-renewal.json")}
	if _, err := r.load(); err != nil {
		return fail("renewal_status_insecure")
	}
	if _, err := loadCuts(cutsPath(e)); err != nil {
		return fail("revocation_status_insecure")
	}
	return r, nil
}

// legacyRenewal refuses the opt-in without a manager grant.
func legacyRenewal() error {
	if _, ok := os.LookupEnv(RenewalEnv); ok {
		return fmt.Errorf("%w: %s", ErrPolicy, "cpa_renewal_requires_manager")
	}
	return nil
}

// protectedRenewal refuses the opt-in on a protected watcher, whose loop
// does not run the manager cycle. A silent opt-out would hide expiry.
func protectedRenewal() error {
	if _, ok := os.LookupEnv(RenewalEnv); ok {
		return fmt.Errorf("%w: %s", ErrPolicy, "cpa_renewal_unsupported_with_protection")
	}
	return nil
}

func (r *renewals) load() (renewalStatus, error) {
	st := renewalStatus{Version: 1, Machines: map[string]renewalRecord{}}
	b, err := readStatus(r.Path)
	if err != nil || b == nil {
		return st, err
	}
	if strict(b, &st) != nil || st.Version != 1 || st.Machines == nil {
		return st, ErrState
	}
	return st, nil
}

func (r *renewals) save(st renewalStatus) error { return saveStatus(r.Path, st) }

// readStatus returns nil without an error when the file does not exist yet.
func readStatus(path string) ([]byte, error) {
	info, err := os.Lstat(path)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0o077 != 0 || info.Size() > 256<<10 ||
		info.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) {
		return nil, ErrState
	}
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, ErrState
	}
	return b, nil
}

func saveStatus(path string, st any) error {
	b, err := json.MarshalIndent(st, "", " ")
	if err != nil {
		return err
	}
	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	f, err := os.CreateTemp(dir, ".cpa-renewal-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	if _, err = f.Write(append(b, '\n')); err == nil {
		err = f.Chmod(0o600)
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		return err
	}
	return os.Rename(f.Name(), path)
}

// renewable reports why a listed machine must not be asked now. Renewal
// never races a pending operation on the same machine.
func (e *Engine) renewable(s *State, m *Machine) string {
	switch {
	case m == nil:
		return "machine_missing"
	case m.Phase != "ready" && m.Phase != "degraded":
		return "machine_not_ready"
	case !e.allowed(m):
		return "machine_not_trusted"
	case m.Profile.CPA == "":
		return "cpa_not_required"
	case m.ExternalID == "" || m.EnvironmentID == "" || m.BootID == "":
		return "identity_unknown"
	}
	for _, o := range s.Operations {
		if o.Name == m.Name && !terminal(o) {
			if removal(s, m.Name, m.Generation) {
				return "machine_leaving"
			}
			return "machine_busy"
		}
	}
	return ""
}

// renewalPass asks the verifier, once per due machine, to renew the grant it
// issued. The verifier keeps the only record of an issue in flight; this
// pass never retries inside a cycle and stops for good after a revocation.
func (e *Engine) renewalPass(run context.Context, r *renewals, ttl time.Duration, held *confirmation, once bool) error {
	st, err := r.load()
	if err != nil {
		return fmt.Errorf("%w: %s", ErrRenewalBlocked, "renewal_status_unreadable")
	}
	s, err := e.readManager(run)
	if err != nil {
		if run.Err() != nil {
			return nil
		}
		return err
	}
	// Cuts come first. They have their own record and never wait for a renewal.
	uncertain, err := e.revocationPass(run, r, ttl, held)
	if err != nil {
		return err
	}
	for _, name := range r.Names {
		if run.Err() != nil || !held.fresh(ttl) {
			break
		}
		now := e.now()
		m := s.Machines[name]
		prev, seen := st.Machines[name]
		if seen && m != nil && (prev.Generation != m.Generation || prev.EnvironmentID != m.EnvironmentID) {
			prev, seen = renewalRecord{}, false
		}
		if seen && (prev.Stopped || now.Before(prev.Next)) {
			continue
		}
		if why := e.renewable(s, m); why != "" {
			rec := renewalRecord{Status: "skipped", Reason: why, Checked: now, Next: now.Add(renewalRetry), Expires: prev.Expires}
			if m != nil {
				rec.Generation, rec.EnvironmentID = m.Generation, m.EnvironmentID
			}
			st.Machines[name] = rec
			continue
		}
		p := m.Profile
		ep := m.Endpoint
		c := Call{Version: 1, Action: renewalAction, ID: "renew-" + NewID(), Endpoint: &ep, Target: m.Target, BootID: m.BootID, Profile: &p}
		// Record the intent first. If this manager is lost during the call, the
		// next one waits instead of asking again at once, and a status file that
		// cannot be written stops the manager before any effect.
		st.Machines[name] = renewalRecord{Generation: m.Generation, EnvironmentID: m.EnvironmentID, Status: "uncertain",
			Reason: "renewal_in_flight", Request: c.ID, Expires: prev.Expires, Checked: now, Next: now.Add(renewalRetry)}
		if r.save(st) != nil {
			return fmt.Errorf("%w: %s", ErrRenewalBlocked, "renewal_status_unwritable")
		}
		rec := e.judgeRenewal(m, prev, c, e.renewalCall(run, c), e.now())
		st.Machines[name] = rec
		uncertain = uncertain || rec.Status == "uncertain"
	}
	if r.save(st) != nil {
		return fmt.Errorf("%w: %s", ErrRenewalBlocked, "renewal_status_unwritable")
	}
	if once && uncertain {
		return ErrRenewalUncertain
	}
	return nil
}

// judgeRenewal accepts a success only with the machine's exact identity and
// a validity the verifier itself could have accepted.
func (e *Engine) judgeRenewal(m *Machine, prev renewalRecord, c Call, r Reply, now time.Time) renewalRecord {
	rec := renewalRecord{Generation: m.Generation, EnvironmentID: m.EnvironmentID, Status: r.Status, Reason: r.Reason, Request: c.ID, Checked: now, Expires: prev.Expires}
	if !valid(r) {
		rec.Status, rec.Reason = "uncertain", "invalid_receipt"
	}
	if rec.Status == "ok" {
		switch {
		case !r.Verified || r.ExternalID != m.ExternalID || r.EnvironmentID != m.EnvironmentID || r.BootID != m.BootID:
			rec.Status, rec.Reason = "blocked", "reply_mismatch"
		case !r.Expires.After(now.Add(grantMinLeft)) || r.Expires.After(now.Add(grantMaxTTL+time.Minute)) ||
			r.Reason == "cpa_grant_renewed" && !prev.Expires.IsZero() && !r.Expires.After(prev.Expires):
			rec.Status, rec.Reason = "uncertain", "renewal_validity_invalid"
		case r.Reason != "cpa_grant_renewed" && r.Reason != "cpa_grant_current":
			rec.Status, rec.Reason = "uncertain", "renewal_reason_unknown"
		default:
			rec.Expires = r.Expires.UTC()
		}
	}
	switch {
	case slices.Contains(renewalFinal, rec.Reason):
		rec.Stopped = true
	case rec.Status == "ok":
		// Check again well before the verifier's window, which is at least 30 minutes.
		rec.Next = now.Add(min(15*time.Minute, max(2*time.Minute, rec.Expires.Sub(now)/8)))
	case rec.Status == "uncertain" || rec.Reason == "cpa_grant_state_unavailable":
		rec.Next = now.Add(renewalRetry)
	default:
		rec.Next = now.Add(renewalBlocked)
	}
	return rec
}

// renewalCall runs the pinned integrations verifier with the full profile,
// like the `integrations` stage, and the same bounded, clean environment.
func (e *Engine) renewalCall(ctx context.Context, c Call) Reply {
	if e.Invoke != nil {
		return e.Invoke(ctx, c)
	}
	if e.Simulated {
		return problem("blocked", "adapter_not_approved")
	}
	input, err := json.Marshal(c)
	if err != nil {
		return problem("failed", "invalid_request")
	}
	return runPinned(ctx, e.Policy.Integrations, input)
}

// runPinned gives one request to an approved driver and accepts one reply.
func runPinned(ctx context.Context, d Driver, input []byte) Reply {
	if !pinned(d) {
		return problem("blocked", "adapter_not_approved")
	}
	ctx, cancel := context.WithTimeout(ctx, 6*time.Minute)
	defer cancel()
	cmd := exec.CommandContext(ctx, d.Path)
	cmd.WaitDelay = 2 * time.Second
	cmd.Dir = filepath.Dir(d.Path)
	cmd.Stdin = bytes.NewReader(input)
	cmd.Env = []string{"HOME=" + os.Getenv("HOME"), "PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "LANG=C.UTF-8", "PYTHONDONTWRITEBYTECODE=1"}
	var w limited
	cmd.Stdout = &w
	if err := cmd.Start(); err != nil {
		return problem("blocked", "adapter_unavailable")
	}
	err := cmd.Wait()
	var reply Reply
	if ctx.Err() != nil || strict(w.buf.Bytes(), &reply) != nil || !valid(reply) || err != nil && reply.Status == "ok" {
		return problem("uncertain", "invalid_receipt")
	}
	return reply
}

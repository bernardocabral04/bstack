package control

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func resumeReport(t *testing.T) string {
	t.Helper()
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil || os.Chmod(dir, 0o700) != nil {
		t.Fatal(err)
	}
	return filepath.Join(dir, "manager.json")
}

func readReport(t *testing.T, path string) managerReport {
	t.Helper()
	var v managerReport
	b, err := os.ReadFile(path)
	if err != nil || json.Unmarshal(b, &v) != nil {
		t.Fatal(err)
	}
	return v
}

func TestManagerResumeOptIn(t *testing.T) {
	e := managedLab(t)
	if r, err := daemonResume(e.Policy.Manager); r != nil || err != nil {
		t.Fatal(r, err)
	}
	// Without the opt-in a lost manager still blocks the next start.
	elected(t, e, nil)
	if err := e.Daemon(ctx, true); err != ErrBusy {
		t.Fatal(err)
	}
	path := resumeReport(t)
	open := filepath.Join(filepath.Dir(path), "open")
	if err := os.Mkdir(open, 0o700); err != nil || os.Chmod(open, 0o755) != nil {
		t.Fatal(err)
	}
	link := filepath.Join(filepath.Dir(path), "link")
	if err := os.Symlink(path, link); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{"", "1", "manager.json", path + "/../x", filepath.Join(open, "m.json"), filepath.Join(path, "missing", "m.json"), link} {
		t.Setenv(ManagerResumeEnv, bad)
		if err := e.Daemon(ctx, true); !errors.Is(err, ErrPolicy) {
			t.Fatal(bad, err)
		}
	}
}

func TestManagerResumeAfterLossAndCleanStop(t *testing.T) {
	e := managedLab(t)
	path := resumeReport(t)
	t.Setenv(ManagerResumeEnv, path)
	submit(t, e, create("one"), "queued")
	elected(t, e, nil) // lost without releasing
	at := time.Now()
	if err := e.Daemon(ctx, true); err != nil {
		t.Fatal(err)
	}
	if time.Since(at) < 3*time.Second {
		t.Fatal("took over without a full observation")
	}
	s := state(t, e)
	if s.Leadership.Epoch != 2 || s.Owner != "" || s.Operations["create-one"].Status != "completed" {
		t.Fatal(s.Leadership, s.Operations["create-one"])
	}
	if v := readReport(t, path); v.State != "stopped" || v.Epoch != 2 || v.Reason != "" || v.PID != os.Getpid() {
		t.Fatal(v)
	}
	// After a clean stop nobody has to be observed.
	at = time.Now()
	if err := e.Daemon(ctx, true); err != nil {
		t.Fatal(err)
	}
	if time.Since(at) >= 3*time.Second || state(t, e).Leadership.Epoch != 3 {
		t.Fatal(state(t, e).Leadership)
	}
	if st, err := os.Stat(path); err != nil || st.Mode().Perm() != 0o600 {
		t.Fatal(st, err)
	}
}

func TestManagerResumeNeverStealsLiveGrant(t *testing.T) {
	e := managedLab(t)
	path := resumeReport(t)
	t.Setenv(ManagerResumeEnv, path)
	primary := elected(t, e, nil)
	run, cancel := context.WithCancel(ctx)
	done := make(chan error, 1)
	go func() { done <- e.Daemon(run, false) }()
	for range 8 {
		time.Sleep(700 * time.Millisecond)
		if _, err := e.exchangeManager(ctx, "pulse", *primary.leader); err != nil {
			t.Fatal(err)
		}
	}
	if v := readReport(t, path); v.State != "waiting" || v.Epoch != 0 {
		t.Fatal(v)
	}
	cancel()
	if err := <-done; !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
	if s := state(t, e); s.Leadership.Epoch != 1 || s.Owner != primary.leader.Writer {
		t.Fatal(s.Leadership)
	}
}

// A plain observer keeps waiting for its primary after a deliberate stop.
func TestManagerResumeWatchKeepsDeliberateStop(t *testing.T) {
	e := managedLab(t)
	t.Setenv(ManagerResumeEnv, resumeReport(t))
	if err := e.Daemon(ctx, true); err != nil {
		t.Fatal(err)
	}
	run, cancel := context.WithTimeout(ctx, 4*time.Second)
	defer cancel()
	if err := e.WatchManager(run, true); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatal(err)
	}
	if s := state(t, e); s.Leadership.Epoch != 1 || s.Owner != "" {
		t.Fatal(s.Leadership)
	}
}

func TestManagerResumeReplica(t *testing.T) {
	a, b, _ := replicated(t)
	t.Setenv(ManagerResumeEnv, resumeReport(t))
	seed(t, a)
	// start never promotes a passive replica, even with a lost source.
	elected(t, a, nil)
	if err := b.Daemon(ctx, true); err != ErrBusy {
		t.Fatal(err)
	}
	if s := state(t, b); s.Mirror.Promoted {
		t.Fatal(s.Mirror)
	}
	// watch promotes after a full observation and releases cleanly.
	if err := b.WatchManager(ctx, true); err != nil {
		t.Fatal(err)
	}
	s := state(t, b)
	if !s.Mirror.Promoted || s.Owner != "" || s.Leadership.Epoch != 2 {
		t.Fatal(s.Mirror, s.Leadership)
	}
	// After a reboot the promoted side continues. The old source is fenced.
	if err := b.WatchManager(ctx, true); err != nil {
		t.Fatal(err)
	}
	if s := state(t, b); s.Leadership.Epoch != 3 || s.Owner != "" {
		t.Fatal(s.Leadership)
	}
	if err := a.Daemon(ctx, true); err != ErrConflict {
		t.Fatal(err)
	}
}

func TestManagerResumeReportsReason(t *testing.T) {
	e := managedLab(t)
	path := resumeReport(t)
	t.Setenv(ManagerResumeEnv, path)
	t.Setenv(RenewalEnv, "Bad")
	if err := e.Daemon(ctx, true); !errors.Is(err, ErrPolicy) {
		t.Fatal(err)
	}
	if v := readReport(t, path); v.State != "stopped" || !strings.Contains(v.Reason, "cpa_renewal_list_invalid") {
		t.Fatal(v)
	}
}

func TestRenewalIntentSurvivesLoss(t *testing.T) {
	e, calls, _ := renewalLab(t)
	t.Setenv(RenewalEnv, "alpha")
	r, err := daemonRenewal(e)
	if err != nil {
		t.Fatal(err)
	}
	invoke := e.Invoke
	var during renewalRecord
	e.Invoke = func(c context.Context, call Call) Reply {
		during = status(t, r)
		invoke(c, call)
		panic("manager lost")
	}
	func() {
		defer func() { _ = recover() }()
		_ = pass(t, e, r, false)
	}()
	if len(*calls) != 1 || during.Reason != "renewal_in_flight" || during.Request != (*calls)[0].ID {
		t.Fatal(during, *calls)
	}
	e.Invoke = invoke
	if err := pass(t, e, r, false); err != nil || len(*calls) != 1 {
		t.Fatal("the next manager asked again at once", err, len(*calls))
	}
	// An unwritable status stops the manager before the effect.
	now := e.now()
	e.Now = func() time.Time { return now.Add(renewalRetry + time.Second) }
	dir := t.TempDir()
	r.Path = filepath.Join(dir, "cpa-renewal.json")
	if err := r.save(renewalStatus{Version: 1, Machines: map[string]renewalRecord{}}); err != nil || os.Chmod(dir, 0o500) != nil {
		t.Fatal(err)
	}
	defer os.Chmod(dir, 0o700)
	if err := pass(t, e, r, false); !errors.Is(err, ErrRenewalBlocked) || len(*calls) != 1 {
		t.Fatal(err, len(*calls))
	}
}

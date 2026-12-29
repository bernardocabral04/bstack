package control

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strconv"
	"testing"
	"time"

	"fleet/internal/transport"
)

// TestMain lets the test binary act as the reference queue adapter. The
// slow variant sleeps before serving to model a stalled channel.
func TestMain(m *testing.M) {
	if len(os.Args) > 2 && os.Args[1] == "test-spool" {
		os.Exit(transport.SpoolMain(os.Args[2:], os.Stdin, os.Stdout))
	}
	if len(os.Args) > 3 && os.Args[1] == "test-slow-spool" {
		ms, _ := strconv.Atoi(os.Args[2])
		time.Sleep(time.Duration(ms) * time.Millisecond)
		os.Exit(transport.SpoolMain(os.Args[3:], os.Stdin, os.Stdout))
	}
	os.Exit(m.Run())
}

type transportLab struct {
	t                  *testing.T
	mac, ryzen         string // transport homes: original and the watcher's
	primaryQ, reserveQ string
	exe                string
	digest             map[string]string
}

func privateDir(t *testing.T, dir string) string {
	t.Helper()
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	os.Chmod(dir, 0o700)
	return dir
}

func writeJSON(t *testing.T, path string, v any, mode os.FileMode) {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, b, mode); err != nil {
		t.Fatal(err)
	}
	os.Chmod(path, mode)
}

var ryzen = transport.Identity{Name: "ryzen", Generation: 2}

func spoolArgs(exe, queue, mirror, role string) []string {
	a := []string{exe, "test-spool", "--queue", queue}
	if mirror != "" {
		a = append(a, "--mirror", mirror)
	}
	return append(a, "--role", role, "--name", "ryzen", "--generation", "2")
}

func newTransportLab(t *testing.T, ids ...string) *transportLab {
	t.Helper()
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	l := &transportLab{t: t, mac: privateDir(t, filepath.Join(root, "mac")), ryzen: privateDir(t, filepath.Join(root, "ryzen")),
		primaryQ: privateDir(t, filepath.Join(root, "q-primary")), reserveQ: privateDir(t, filepath.Join(root, "q-reserve")),
		exe: exe, digest: map[string]string{}}
	now := time.Now().UTC()
	var grants []any
	for _, id := range ids {
		_, sum, err := transport.Canonical([]byte(`{"task":"` + id + `"}`))
		if err != nil {
			t.Fatal(err)
		}
		l.digest[id] = sum
		grants = append(grants, map[string]any{"id": "g-" + id, "requestId": id,
			"destination": map[string]any{"name": "ryzen", "generation": 2},
			"issuedAt":    now.Add(-time.Minute), "expiresAt": now.Add(30 * time.Minute), "payloadSha256": sum})
	}
	for _, home := range []string{l.mac, l.ryzen} {
		writeJSON(t, filepath.Join(home, "policy.json"), map[string]any{"version": 1, "grants": grants}, 0o600)
	}
	l.endpoints(l.mac, spoolArgs(exe, l.primaryQ, l.reserveQ, "primary"), spoolArgs(exe, l.reserveQ, "", "reserve"))
	// The watcher's copy cannot reach the lost coordinator's primary.
	l.endpoints(l.ryzen, []string{"/nonexistent/fleet-primary"}, spoolArgs(exe, l.reserveQ, "", "reserve"))
	return l
}

func (l *transportLab) endpoints(home string, primary, reserve []string) {
	writeJSON(l.t, filepath.Join(home, "endpoints.json"), map[string]any{"version": 1, "destinations": []any{map[string]any{
		"name": "ryzen", "generation": 2,
		"primary": map[string]any{"argv": primary, "timeoutSeconds": 10},
		"reserve": map[string]any{"argv": reserve, "timeoutSeconds": 10},
	}}}, 0o600)
}

func (l *transportLab) list(ids ...string) {
	writeJSON(l.t, filepath.Join(l.ryzen, "recovery.json"), map[string]any{"version": 1, "requests": ids}, 0o600)
}

func (l *transportLab) send(id string) {
	l.t.Helper()
	res, err := transport.Home{Dir: l.mac}.Send("g-"+id, id, ryzen, []byte(`{"task":"`+id+`"}`))
	if err != nil || res.Status != "ok" {
		l.t.Fatal(id, res, err)
	}
}

// worker drives the execution queue directly, as the destination would.
func (l *transportLab) worker(action, op, result string) transport.Response {
	l.t.Helper()
	s := transport.Spool{Queue: l.reserveQ, Role: "reserve", Identity: ryzen}
	raw, _ := json.Marshal(transport.Request{Version: 1, Action: action, Role: "reserve", Destination: ryzen, Operation: op, Result: result})
	r, err := s.Serve(raw)
	if err != nil || r.Status != "ok" {
		l.t.Fatal(action, r, err)
	}
	return r
}

// reserveRecords counts operations held by the execution queue.
func (l *transportLab) reserveRecords() int {
	ents, err := os.ReadDir(l.reserveQ)
	if err != nil {
		l.t.Fatal(err)
	}
	n := 0
	for _, e := range ents {
		if filepath.Ext(e.Name()) == ".json" {
			n++
		}
	}
	return n
}

func (l *transportLab) report() transport.RecoveryReport {
	l.t.Helper()
	var rep transport.RecoveryReport
	b, err := os.ReadFile(filepath.Join(l.ryzen, "recovery-status.json"))
	if err != nil || json.Unmarshal(b, &rep) != nil {
		l.t.Fatal(err)
	}
	return rep
}

func (l *transportLab) record(id string) *transport.Record {
	l.t.Helper()
	res, err := transport.Home{Dir: l.ryzen}.Status(id, false)
	if err != nil || res.Record == nil {
		l.t.Fatal(id, res, err)
	}
	return res.Record
}

// The watcher restores the journals only after the original coordinator
// stops pulsing, through status lookups on the reserve: one submit per request.
func TestDaemonWatchRecoversTransportAfterPromotion(t *testing.T) {
	l := newTransportLab(t, "req-active", "req-done")
	l.send("req-active")
	l.send("req-done")
	active := l.worker("take", "", "")
	done := l.worker("take", "", "")
	l.worker("finish", done.Operation, transport.PhaseDone)
	if active.RequestID != "req-active" || done.RequestID != "req-done" {
		t.Fatal(active, done)
	}
	l.list("req-active", "req-done")
	t.Setenv(TransportHomeEnv, l.ryzen)

	e := managedLab(t)
	primary := elected(t, e, nil)
	run, cancel := context.WithTimeout(ctx, 25*time.Second)
	defer cancel()
	observer := make(chan error, 1)
	go func() { observer <- e.WatchManager(run, true) }()
	for range 3 {
		time.Sleep(time.Second)
		if _, err := e.exchangeManager(run, "pulse", *primary.leader); err != nil {
			t.Fatal(err)
		}
		if _, err := os.Stat(filepath.Join(l.ryzen, "recovery-status.json")); !errors.Is(err, os.ErrNotExist) {
			t.Fatal("transport pass before promotion", err)
		}
	}
	if err := <-observer; err != nil {
		t.Fatal(err)
	}
	if s := state(t, e); s.Leadership.Epoch != 2 || s.Owner != "" {
		t.Fatal(s.Leadership, s.Owner)
	}
	rep := l.report()
	if rep.Status != "ok" || len(rep.Requests) != 2 {
		t.Fatal(rep)
	}
	if r := l.record("req-active"); r.Authority != "reserve" || r.State != transport.StateSent || r.Remote != transport.PhaseActive || r.Operation != active.Operation {
		t.Fatal(r)
	}
	if r := l.record("req-done"); r.Remote != transport.PhaseDone || r.Operation != done.Operation {
		t.Fatal(r)
	}
	if n := l.reserveRecords(); n != 2 {
		t.Fatal("reserve holds", n)
	}
	// A later cycle only reads: the worker's progress is observed, never resent.
	l.worker("finish", active.Operation, transport.PhaseDone)
	if err := e.Daemon(ctx, true); err != nil {
		t.Fatal(err)
	}
	if r := l.record("req-active"); r.Remote != transport.PhaseDone {
		t.Fatal(r)
	}
	if n := l.reserveRecords(); n != 2 {
		t.Fatal("reserve holds", n)
	}
	if s := state(t, e); s.Leadership.Epoch != 3 || s.Owner != "" {
		t.Fatal(s.Leadership)
	}
}

// A granted request that never reached the queue stays unclaimed and blocks
// a later send until it is restored or reconciled. Divergence stops the daemon.
func TestDaemonTransportFailsSafe(t *testing.T) {
	l := newTransportLab(t, "req-sent", "req-never")
	l.send("req-sent")
	l.list("req-sent", "req-never")
	t.Setenv(TransportHomeEnv, l.ryzen)
	e := managedLab(t)
	err := e.Daemon(ctx, true)
	if !errors.Is(err, ErrTransportUncertain) {
		t.Fatal(err)
	}
	if s := state(t, e); s.Owner != "" || s.Leadership.Epoch != 1 {
		t.Fatal("refusal must release the grant", s.Leadership)
	}
	rep := l.report()
	if rep.Status != "uncertain" || rep.Requests[0].Status != "ok" || rep.Requests[1].Reason != "restore_unconfirmed" {
		t.Fatal(rep)
	}
	ryzenHome := transport.Home{Dir: l.ryzen}
	if res, _ := ryzenHome.Status("req-never", false); res.Reason != "not_found" {
		t.Fatal(res)
	}
	if res, _ := ryzenHome.Send("g-req-never", "req-never", ryzen, []byte(`{"task":"req-never"}`)); res.Reason != "restore_pending" {
		t.Fatal(res)
	}
	if n := l.reserveRecords(); n != 1 {
		t.Fatal("reserve holds", n)
	}

	// The surviving journal now disagrees with the policy for the same ID.
	l.list("req-sent")
	_, other, _ := transport.Canonical([]byte(`{"task":"other"}`))
	now := time.Now().UTC()
	writeJSON(t, filepath.Join(l.ryzen, "policy.json"), map[string]any{"version": 1, "grants": []any{map[string]any{
		"id": "g-req-sent", "requestId": "req-sent", "destination": map[string]any{"name": "ryzen", "generation": 2},
		"issuedAt": now.Add(-time.Minute), "expiresAt": now.Add(time.Minute), "payloadSha256": other}}}, 0o600)
	if err := e.Daemon(ctx, true); !errors.Is(err, ErrTransportBlocked) {
		t.Fatal(err)
	}
	if rep := l.report(); rep.Status != "blocked" || rep.Requests[0].Reason != "policy_divergent" {
		t.Fatal(rep)
	}
	if s := state(t, e); s.Owner != "" {
		t.Fatal("blocked pass must release the grant")
	}
}

// A bad opt-in refuses before any election or queue call. The legacy daemon
// without a manager cannot hold exclusion during slow calls and refuses too.
func TestDaemonTransportPreflight(t *testing.T) {
	l := newTransportLab(t, "req-a")
	cases := map[string]func(){
		"relative":  func() { t.Setenv(TransportHomeEnv, "ryzen") },
		"empty":     func() { t.Setenv(TransportHomeEnv, "") },
		"missing":   func() { t.Setenv(TransportHomeEnv, l.ryzen) },
		"insecure":  func() { l.list("req-a"); os.Chmod(filepath.Join(l.ryzen, "recovery.json"), 0o644) },
		"duplicate": func() { l.list("req-a", "req-a") },
		"unknown": func() {
			writeJSON(t, filepath.Join(l.ryzen, "recovery.json"), map[string]any{"version": 1, "requests": []string{"req-a"}, "all": true}, 0o600)
		},
		"policy": func() { l.list("req-a"); os.Chmod(filepath.Join(l.ryzen, "policy.json"), 0o644) },
	}
	for _, name := range []string{"relative", "empty", "missing", "insecure", "duplicate", "unknown", "policy"} {
		t.Run(name, func(t *testing.T) {
			if name != "relative" && name != "empty" {
				t.Setenv(TransportHomeEnv, l.ryzen)
			}
			cases[name]()
			e := managedLab(t)
			if err := e.Daemon(ctx, true); !errors.Is(err, ErrPolicy) {
				t.Fatal(err)
			}
			if err := e.WatchManager(ctx, true); !errors.Is(err, ErrPolicy) {
				t.Fatal(err)
			}
			if s := state(t, e); s.Leadership.Epoch != 0 || s.Owner != "" {
				t.Fatal("refusal after election", s.Leadership)
			}
			os.Chmod(filepath.Join(l.ryzen, "policy.json"), 0o600)
		})
	}
	l.list("req-a")
	t.Setenv(TransportHomeEnv, l.ryzen)
	if err := lab(t).Daemon(ctx, true); !errors.Is(err, ErrPolicy) {
		t.Fatal("legacy daemon accepted transport recovery", err)
	}
	if n := l.reserveRecords(); n != 0 {
		t.Fatal("queue touched", n)
	}
}

// A reserve call slower than the failover interval must not starve pulses:
// a watcher keeps observing the same writer and never elects.
func TestDaemonTransportSlowCallKeepsPulses(t *testing.T) {
	l := newTransportLab(t, "req-slow")
	l.send("req-slow")
	l.list("req-slow")
	t.Setenv(TransportHomeEnv, l.ryzen)
	slow := append([]string{l.exe, "test-slow-spool", "4500"}, spoolArgs(l.exe, l.reserveQ, "", "reserve")[2:]...)
	l.endpoints(l.ryzen, []string{"/nonexistent/fleet-primary"}, slow)
	e := managedLab(t)
	run, cancel := context.WithTimeout(ctx, 25*time.Second)
	defer cancel()
	coordinator := make(chan error, 1)
	go func() { coordinator <- e.Daemon(run, true) }()
	watch, stop := context.WithCancel(run)
	defer stop()
	observer := make(chan error, 1)
	time.Sleep(200 * time.Millisecond)
	go func() { observer <- e.WatchManager(watch, true) }()
	if err := <-coordinator; err != nil {
		t.Fatal(err)
	}
	select {
	case err := <-observer:
		t.Fatal("watcher elected during a slow call", err)
	default:
	}
	if s := state(t, e); s.Leadership.Epoch != 1 || s.Leadership.Pulse < 2 || s.Owner != "" {
		t.Fatal(s.Leadership, s.Owner)
	}
	if r := l.record("req-slow"); r.Authority != "reserve" || r.Remote != transport.PhaseSubmitted {
		t.Fatal(r)
	}
	stop()
	if err := <-observer; err != nil && !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
}

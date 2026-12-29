package control

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"
)

func managedLab(t *testing.T) *Engine {
	t.Helper()
	e := lab(t)
	e.Policy.Manager = &Manager{ID: "test", FailoverSeconds: 3}
	return e
}
func elected(t *testing.T, e *Engine, seen *State) *Engine {
	t.Helper()
	g, err := e.elect(NewID(), seen)
	if err != nil {
		t.Fatal(err)
	}
	w := *e
	w.leader = &g
	return &w
}
func TestManagerAtomicElection(t *testing.T) {
	e := managedLab(t)
	first := elected(t, e, nil)
	seen := state(t, e)
	if _, err := e.exchangeManager(ctx, "pulse", *first.leader); err != nil {
		t.Fatal(err)
	}
	if _, err := e.elect(NewID(), seen); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	seen = state(t, e)
	var wg sync.WaitGroup
	results := make(chan error, 2)
	for range 2 {
		wg.Add(1)
		go func() { defer wg.Done(); _, err := e.elect(NewID(), seen); results <- err }()
	}
	wg.Wait()
	a, b := <-results, <-results
	if !(a == nil && b == ErrConflict || b == nil && a == ErrConflict) {
		t.Fatal(a, b)
	}
	for _, action := range []string{"pulse", "tick", "release"} {
		if _, err := e.exchangeManager(ctx, action, *first.leader); err != ErrConflict {
			t.Fatal(action, err)
		}
	}
	if _, err := e.elect(NewID(), nil); err != ErrBusy {
		t.Fatal(err)
	}
	if s := state(t, e); s.Leadership.Role != "standby" || s.Leadership.Epoch != 2 {
		t.Fatal(s.Leadership)
	}
	for _, m := range []*Manager{nil, {ID: "other", FailoverSeconds: 3}} {
		e.Policy.Manager = m
		if _, err := e.Read(); err != ErrPolicy {
			t.Fatal(err)
		}
	}
}
func TestManagerLateReceipt(t *testing.T) {
	for _, cut := range []string{"create", "bootstrap", "verify", "link", "revoke", "destroy"} {
		t.Run(cut, func(t *testing.T) {
			e := lab(t)
			if cut == "link" || cut == "revoke" {
				submit(t, e, create("second"), "completed")
			}
			req := create("first")
			if cut == "destroy" || cut == "revoke" {
				submit(t, e, req, "completed")
				req = Request{ID: "destroy", Name: "first", Generation: 1, Action: "destroy"}
			}
			e.Policy.Manager = &Manager{ID: "lab", FailoverSeconds: 3}
			submit(t, e, req, "queued")
			var standby *Engine
			var actions []string
			e.Invoke = func(_ context.Context, c Call) Reply {
				actions = append(actions, c.Action)
				reply := e.simulate(c)
				if standby == nil && c.Action == cut {
					standby = elected(t, e, state(t, e))
					if err := standby.Tick(ctx, standby.leader.Writer); err != nil {
						t.Fatal(err)
					}
				}
				return reply
			}
			primary := elected(t, e, nil)
			if err := primary.Tick(ctx, primary.leader.Writer); err != ErrConflict {
				t.Fatal(err)
			}
			if standby == nil || state(t, e).Operations[req.ID].Receipt == nil {
				t.Fatal("missing handover")
			}
			before := len(actions)
			if err := standby.Tick(ctx, standby.leader.Writer); err != nil {
				t.Fatal(err)
			}
			s := state(t, e)
			if o := s.Operations[req.ID]; o.Status != "completed" || o.Pending != nil || o.Receipt != nil {
				t.Fatal(o)
			}
			if (req.Action == "destroy") != (s.Machines["first"] == nil) || s.Generations["first"] != 1 {
				t.Fatal(s.Machines)
			}
			if cut != "link" && cut != "revoke" && slices.Contains(actions[before:], cut) {
				t.Fatal(actions)
			}
			if cut == "link" && len(s.Links) != 2 || cut == "revoke" && len(s.Links) != 0 {
				t.Fatal(s.Links)
			}
		})
	}
}
func TestManagerMissingReceipt(t *testing.T) {
	for _, stage := range []string{"create", "bootstrap"} {
		t.Run(stage, func(t *testing.T) {
			e := managedLab(t)
			req := create("queued")
			submit(t, e, req, "queued")
			primary := elected(t, e, nil)
			var got []string
			primary.Invoke = func(_ context.Context, c Call) Reply {
				r := e.simulate(c)
				if c.Action == stage {
					e.Now = func() time.Time { return time.Unix(1600000600, 0) }
					primary.Now = e.Now
				}
				return r
			}
			if err := primary.Tick(ctx, primary.leader.Writer); err != ErrConflict {
				t.Fatal(err)
			}
			standby := elected(t, e, state(t, e))
			standby.Invoke = func(_ context.Context, c Call) Reply { got = append(got, c.Action); return e.simulate(c) }
			if err := standby.Tick(ctx, standby.leader.Writer); err != nil {
				t.Fatal(err)
			}
			o := state(t, e).Operations[req.ID]
			if stage == "create" {
				if o.Status != "completed" || !slices.Equal(got, []string{"lookup", "bootstrap", "verify", "integrations"}) {
					t.Fatal(got, o)
				}
			} else if o.Status != "uncertain" || len(got) != 0 || o.Reason != "manual_reconciliation_required" {
				t.Fatal(o, got)
			}
		})
	}
}
func TestManagerWatch(t *testing.T) {
	e := managedLab(t)
	submit(t, e, create("trial"), "queued")
	e.Now = func() time.Time { return time.Unix(1600000001, 0) }
	submit(t, e, create("tail"), "queued")
	primary := elected(t, e, nil)
	run, cancel := context.WithTimeout(ctx, 25*time.Second)
	defer cancel()
	held := make(chan struct{})
	release := make(chan struct{})
	primary.Invoke = func(ctx context.Context, c Call) Reply {
		r := e.simulate(c)
		close(held)
		select {
		case <-release:
		case <-ctx.Done():
		}
		return r
	}
	observer := make(chan error, 1)
	go func() { observer <- e.WatchManager(run, false) }()
	original := make(chan error, 1)
	go func() { original <- primary.Tick(run, primary.leader.Writer) }()
	select {
	case <-held:
	case err := <-original:
		t.Fatal(err)
	case <-run.Done():
		t.Fatal(run.Err())
	}
	var at time.Time
	for range 4 {
		time.Sleep(time.Second)
		at = time.Now()
		if _, err := e.exchangeManager(run, "pulse", *primary.leader); err != nil {
			t.Fatal(err)
		}
	}
	released := false
	for {
		select {
		case <-run.Done():
			t.Fatal(run.Err())
		case err := <-observer:
			t.Fatal("premature shutdown", err)
		case <-time.After(150 * time.Millisecond):
		}
		s, err := e.readManager(run)
		if err != nil {
			t.Fatal(err)
		}
		if s.Leadership.Epoch == 2 && !released {
			if time.Since(at) < 3*time.Second || s.Operations["create-tail"].Status != "queued" {
				t.Fatal("premature takeover or dispatch")
			}
			close(release)
			released = true
			if err := <-original; err != ErrConflict {
				t.Fatal(err)
			}
		}
		if s.Operations["create-tail"].Status == "completed" {
			if !released || s.Leadership.Role != "standby" || s.Operations["create-trial"].Status != "completed" {
				t.Fatal(s.Leadership)
			}
			break
		}
	}
	cancel()
	if err := <-observer; err != nil {
		t.Fatal(err)
	}
	if state(t, e).Owner != "" {
		t.Fatal("clean stop did not release ownership")
	}
}

func TestManagerRPCBoundaries(t *testing.T) {
	e := managedLab(t)
	for _, m := range []Manager{
		{ID: "../test", FailoverSeconds: 10}, {ID: "one", FailoverSeconds: 2}, {ID: "one", FailoverSeconds: 3601},
		{ID: "one", FailoverSeconds: 5, Path: "/nonexistent"}, {ID: "one", FailoverSeconds: 5, SHA: hash("wrong")},
	} {
		if m.valid() {
			t.Fatal(m)
		}
	}
	if !e.Policy.Manager.valid() {
		t.Fatal("valid policy refused")
	}
	for _, q := range []managerRequest{
		{"other", 3, "acquire", grant{Writer: NewID()}},
		{"test", 4, "acquire", grant{Writer: NewID()}},
		{"test", 3, "elect", grant{Writer: NewID()}},
		{"test", 3, "tick", grant{}},
	} {
		if _, err := e.handleManager(ctx, q); err == nil {
			t.Fatal(q.Action)
		}
	}
	if err := ManagerIO(strings.NewReader(`{"action":"status","path":"/tmp"}`), io.Discard); err != ErrInput {
		t.Fatal(err)
	}
	if err := ManagerIO(strings.NewReader(`{"action":"tick","action":"status"}`), io.Discard); err != ErrInput {
		t.Fatal(err)
	}
	r := create("managed")
	r.Fault = "lost-reply"
	submit(t, e, r, "queued")
	if err := e.Daemon(ctx, true); err != nil {
		t.Fatal(err)
	}
	if o, err := e.Resume(ctx, r.ID); err != nil || o.Status != "queued" || o.Pending == nil {
		t.Fatal(o, err)
	}
	if err := e.Daemon(ctx, true); err != nil {
		t.Fatal(err)
	}
	if s := state(t, e); s.Operations[r.ID].Status != "completed" || s.Leadership.Epoch != 2 || s.Owner != "" {
		t.Fatal(s.Leadership)
	}
}

func TestManagerNoReplayAcrossThreeEpochs(t *testing.T) {
	e := managedLab(t)
	req := create("first")
	submit(t, e, req, "queued")
	a := elected(t, e, nil)
	var b, c *Engine
	a.Invoke = func(_ context.Context, call Call) Reply {
		r := e.simulate(call)
		b = elected(t, e, state(t, e))
		c = elected(t, e, state(t, e))
		return r
	}
	if err := a.Tick(ctx, a.leader.Writer); err != ErrConflict {
		t.Fatal(err)
	}
	if err := b.Tick(ctx, b.leader.Writer); err != ErrConflict {
		t.Fatal(err)
	}
	if err := c.Tick(ctx, c.leader.Writer); err != nil {
		t.Fatal(err)
	}
	s := state(t, e)
	if s.Leadership.Epoch != 3 || s.Operations[req.ID].Status != "completed" || s.Machines["first"].Generation != 1 {
		t.Fatal(s.Leadership)
	}
}

// Invoked only by the pinned process in TestManagerPinnedTransport.
func TestManagerIOHelper(t *testing.T) {
	if os.Getenv("FLEET_MANAGER_TEST_HELPER") != "yes" {
		return
	}
	if ManagerIO(os.Stdin, os.Stdout) != nil {
		os.Exit(5)
	}
	os.Exit(0)
}

func TestManagerPinnedTransport(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	home := filepath.Join(root, "authority")
	dir := filepath.Join(home, ".config", "fleet")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "policy.json"), []byte(`{"version":1,"manager":{"id":"lab","failoverSeconds":15}}`), 0600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	authority, err := Home(false)
	if err != nil {
		t.Fatal(err)
	}
	submit(t, authority, create("pending"), "queued")
	client := filepath.Join(root, "client")
	if err := os.MkdirAll(filepath.Join(client, ".config", "fleet"), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", client)
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	transport := filepath.Join(root, "transport")
	if err := os.Symlink(exe, filepath.Join(root, "helper")); err != nil {
		t.Fatal(err)
	}
	script := "#!/bin/sh\nexport FLEET_MANAGER_TEST_HELPER=yes HOME=\"$PWD/authority\"\nexec ./helper -test.run '^TestManagerIOHelper$'\n"
	if err := os.WriteFile(transport, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(transport)
	if err != nil {
		t.Fatal(err)
	}
	p := Policy{Version: 1, Manager: &Manager{ID: "lab", FailoverSeconds: 15, Path: transport, SHA: sha}}
	raw, err := json.Marshal(p)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(client, ".config", "fleet", "policy.json"), raw, 0600); err != nil {
		t.Fatal(err)
	}
	remote, err := Home(false)
	if err != nil {
		t.Fatal(err)
	}
	if err := remote.Daemon(ctx, true); err != nil {
		t.Fatal(err)
	}
	if o := state(t, authority).Operations["create-pending"]; o.Status != "blocked" {
		t.Fatal(o)
	}
	if _, err := remote.Read(); err != ErrPolicy {
		t.Fatal(err)
	}
	if err := remote.WatchManager(ctx, true); err != ErrPolicy {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(client, ".local")); !os.IsNotExist(err) {
		t.Fatal("unexpected local inventory")
	}
	if err := os.WriteFile(transport, []byte("#!/bin/sh\nexit 0\n"), 0700); err != nil {
		t.Fatal(err)
	}
	if _, err := remote.DaemonStatus(ctx); err != ErrPolicy {
		t.Fatal(err)
	}
}

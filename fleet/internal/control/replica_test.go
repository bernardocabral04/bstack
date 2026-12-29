package control

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"fleet/internal/store"
)

func TestReplicaIOHelper(t *testing.T) {
	if os.Getenv("FLEET_REPLICA_TEST") != "yes" {
		return
	}
	if ReplicaIO(os.Stdin, os.Stdout) != nil {
		os.Exit(5)
	}
	os.Exit(0)
}

func replicated(t *testing.T) (*Engine, *Engine, string) {
	t.Helper()
	dir, err := filepath.EvalSymlinks(t.TempDir())
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	must(err)
	exe, err := os.Executable()
	must(err)
	must(os.Symlink(exe, filepath.Join(dir, "helper")))
	script := `#!/bin/sh
export HOME="$PWD/reserve" GORACE=atexit_sleep_ms=0 FLEET_REPLICA_TEST=yes
if test -f offline; then exit 4; fi
if test -f lose-data; then
    payload=$(cat)
    case "$payload" in *'"data":{'*) printf '%s' "$payload" | ./helper -test.run '^TestReplicaIOHelper$' > /dev/null; exit 5;; esac
    printf '%s' "$payload" | ./helper -test.run '^TestReplicaIOHelper$'
    exit $?
fi
if test -f block-effect; then
    payload=$(cat)
    case "$payload" in *'"pending":{'*) exit 4;; esac
    printf '%s' "$payload" | ./helper -test.run '^TestReplicaIOHelper$'
    exit $?
fi
if test -f lose; then ./helper -test.run '^TestReplicaIOHelper$' > /dev/null; exit 5; fi
exec ./helper -test.run '^TestReplicaIOHelper$'
`
	path := filepath.Join(dir, "channel")
	must(os.WriteFile(path, []byte(script), 0700))
	sha, err := AdapterDigest(path)
	must(err)
	load := func(site string) *Engine {
		home := filepath.Join(dir, site)
		t.Setenv("HOME", home)
		p := Policy{Version: 1, Manager: &Manager{ID: "pool", FailoverSeconds: 4}, Replica: &Replica{ID: "copy-a", Site: site}}
		if site == "source" {
			p.Replica.Path = path
			p.Replica.SHA = sha
		}
		b, err := json.Marshal(p)
		must(err)
		cfg := filepath.Join(home, ".config", "fleet")
		must(os.MkdirAll(cfg, 0700))
		must(os.WriteFile(filepath.Join(cfg, "policy.json"), b, 0600))
		e, err := Home(false)
		must(err)
		// Both in-process handles share one process HOME. Freeze their policies.
		e.livePolicy = false
		return e
	}
	return load("source"), load("reserve"), dir
}
func seed(t *testing.T, e *Engine) {
	t.Helper()
	if _, err := e.ReplicaCommand("seed"); err != nil {
		t.Fatal(err)
	}
}
func TestReplicaFencing(t *testing.T) {
	a, b, _ := replicated(t)
	if _, err := a.Read(); err != ErrMissing {
		t.Fatal(err)
	}
	if _, err := b.ReplicaCommand("seed"); err != ErrPolicy {
		t.Fatal(err)
	}
	seed(t, a)
	if _, err := a.ReplicaCommand("seed"); err != ErrConflict {
		t.Fatal(err)
	}
	if _, err := b.elect(NewID(), nil); err != ErrBusy {
		t.Fatal(err)
	}
	primary := elected(t, a, nil)
	initial := state(t, b)
	before, _ := image(*initial)
	if _, err := a.exchangeManager(ctx, "pulse", *primary.leader); err != nil {
		t.Fatal(err)
	}
	if _, err := b.elect(NewID(), initial); err != ErrConflict {
		t.Fatal(err)
	}
	if _, err := b.receive(copyRequest{"pool", "copy-a", 4, before}); err != ErrConflict {
		t.Fatal(err)
	}
	v := state(t, b)
	v.Mirror.Parent = hash("wrong")
	v.Mirror.Revision++
	bad, _ := image(*v)
	if _, err := b.receive(copyRequest{"pool", "copy-a", 4, bad}); err != ErrConflict {
		t.Fatal(err)
	}
	if _, err := b.receive(copyRequest{"wrong", "copy-a", 4, bad}); err != ErrPolicy {
		t.Fatal(err)
	}
	current := state(t, b)
	standby := elected(t, b, current)
	if !state(t, b).Mirror.Promoted {
		t.Fatal("not promoted")
	}
	if _, err := a.Read(); err != ErrConflict {
		t.Fatal(err)
	}
	if _, err := a.exchangeManager(ctx, "pulse", *primary.leader); !errors.Is(err, store.ErrUncertain) {
		t.Fatal(err)
	}
	if _, err := b.exchangeManager(ctx, "release", *standby.leader); err != nil {
		t.Fatal(err)
	}
	if _, err := a.ReplicaCommand("sync"); err == nil {
		t.Fatal("old writer revived")
	}
	if s := state(t, b); !s.Mirror.Promoted || s.Owner != "" || s.Leadership.Epoch != 2 {
		t.Fatal(s.Leadership)
	}
	old := *b
	old.Policy.Replica = nil
	if _, err := old.Read(); err != ErrPolicy {
		t.Fatal(err)
	}
}
func TestReplicaUnconfirmed(t *testing.T) {
	a, b, dir := replicated(t)
	seed(t, a)
	for i, mode := range []string{"offline", "lose"} {
		marker := filepath.Join(dir, mode)
		if err := os.WriteFile(marker, nil, 0600); err != nil {
			t.Fatal(err)
		}
		r := create(mode)
		if _, err := a.Submit(ctx, r, false); !errors.Is(err, store.ErrUncertain) {
			t.Fatal(err)
		}
		if s := state(t, b); (s.Operations[r.ID] != nil) != (mode == "lose") {
			t.Fatal(mode)
		}
		if err := os.Remove(marker); err != nil {
			t.Fatal(err)
		}
		if _, err := a.ReplicaCommand("sync"); err != nil {
			t.Fatal(err)
		}
		if _, err := a.ReplicaCommand("sync"); err != nil {
			t.Fatal(err)
		}
		s := state(t, b)
		if s.Mirror.Revision != uint64(i+2) || s.Operations[r.ID].Status != "queued" {
			t.Fatal(s.Mirror)
		}
	}
}
func TestReplicaExistingStateAndLostReceipt(t *testing.T) {
	a, b, _ := replicated(t)
	old := *a
	old.Policy.Replica = nil
	submit(t, &old, create("new"), "queued")
	seed(t, a)
	if state(t, b).Operations["create-new"].Status != "queued" {
		t.Fatal("seed lost queue")
	}
	first := elected(t, a, nil)
	err := first.update(func(s *State) error {
		o := s.Operations["create-new"]
		o.Ticket = NewID()
		o.Epoch = first.leader.Epoch
		o.Until = time.Now().Add(time.Hour)
		o.Pending = &Call{Action: "bootstrap", ID: "attempt"}
		o.set("running", "", time.Now())
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(a.Path); err != nil {
		t.Fatal(err)
	}
	takeover := elected(t, b, state(t, b))
	takeover.Invoke = func(_ context.Context, _ Call) Reply { t.Fatal("unknown effect repeated"); return Reply{} }
	if err := takeover.Tick(ctx, takeover.leader.Writer); err != nil {
		t.Fatal(err)
	}
	if o := state(t, b).Operations["create-new"]; o.Status != "uncertain" || o.Pending == nil {
		t.Fatal(o)
	}
	if _, err := a.ReplicaCommand("seed"); err != ErrConflict {
		t.Fatal(err)
	}
}

func TestReplicaNoDispatchWithoutAck(t *testing.T) {
	a, b, dir := replicated(t)
	seed(t, a)
	req := create("one")
	req.File = "../../examples/pilot.yaml"
	op := submit(t, a, req, "queued")
	zero := 0
	a.Policy.Profiles = map[string]string{op.Resolved.Name: op.Resolved.Digest}
	a.Policy.Providers = map[string]Driver{"anthropic": {Mode: "automatic", Path: a.Policy.Replica.Path, SHA: a.Policy.Replica.SHA, Cost: &zero, Limit: 2, Supports: []string{"tool:git", "t3"}}}
	first := elected(t, a, nil)
	if err := os.WriteFile(filepath.Join(dir, "block-effect"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	first.Invoke = func(_ context.Context, _ Call) Reply { t.Fatal("unconfirmed dispatch"); return Reply{} }
	if _, err := first.drive(ctx, "create-one", false); !errors.Is(err, store.ErrUncertain) {
		t.Fatal(err)
	}
	if s := state(t, b); s.Operations["create-one"].Status != "running" || s.Operations["create-one"].Pending != nil || s.Version != 2 {
		t.Fatal("changed reserve")
	}
	if err := os.Remove(filepath.Join(dir, "block-effect")); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(b.Path); err != nil {
		t.Fatal(err)
	}
	if _, err := a.ReplicaCommand("sync"); err == nil {
		t.Fatal("later revision reseeded missing reserve")
	}
}

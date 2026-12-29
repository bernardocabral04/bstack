package control

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"fleet/internal/store"
)

// ckptVault is an approved private directory outside every engine state tree.
func ckptVault(t *testing.T) string {
	t.Helper()
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	vault := filepath.Join(dir, "vault")
	if err := os.Mkdir(vault, 0o700); err != nil {
		t.Fatal(err)
	}
	return vault
}

type ckptClock struct {
	mu sync.Mutex
	at time.Time
}

func (c *ckptClock) now() time.Time { c.mu.Lock(); defer c.mu.Unlock(); return c.at }
func (c *ckptClock) add(d time.Duration) {
	c.mu.Lock()
	c.at = c.at.Add(d)
	c.mu.Unlock()
}

// ckptNode is a replacement host with an empty base. Any adapter call fails.
func ckptNode(t *testing.T, like *Engine, clock func() time.Time) *Engine {
	t.Helper()
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	n := &Engine{Path: filepath.Join(root, "state", "fleet.sqlite"), Simulated: like.Simulated, Policy: like.Policy, Now: clock}
	n.Policy.Replica = nil
	n.Policy.Protection = nil
	n.Invoke = func(context.Context, Call) Reply {
		t.Error("restored state reached an adapter")
		return problem("failed", "test")
	}
	return n
}

func ckptDo(t *testing.T, e *Engine, action, path string) map[string]any {
	t.Helper()
	res, err := e.Checkpoint(action, path)
	if err != nil {
		t.Fatalf("%s: %v", action, err)
	}
	return res.(map[string]any)
}

// ckptRewrite changes the stored checkpoint document behind Fleet's back.
func ckptRewrite(t *testing.T, path string, fn func(*ckptFile)) {
	t.Helper()
	err := store.Update(path, func(b []byte) ([]byte, error) {
		var f ckptFile
		if err := json.Unmarshal(b, &f); err != nil {
			return nil, err
		}
		fn(&f)
		return json.Marshal(f)
	})
	if err != nil {
		t.Fatal(err)
	}
}

func ckptFleet(t *testing.T, clock *ckptClock) *Engine {
	t.Helper()
	e := lab(t)
	e.Now = clock.now
	submit(t, e, create("alpha"), "completed")
	submit(t, e, Request{ID: "b", Action: "create", Provider: "openai", Name: "beta"}, "completed")
	if _, err := e.Submit(ctx, create("later"), true); err != nil {
		t.Fatal(err)
	}
	err := e.update(func(s *State) error {
		m := s.Machines["alpha"]
		if m.BootID == "" {
			m.BootID = "boot-alpha"
		}
		intent := hash([]any{"compute", "development", "alpha", []string{"true"}})
		s.Jobs = map[string]Job{"job-1": {JobReply: JobReply{JobIdentity: JobIdentity{Version: 1, ID: "job-1", Name: "alpha", Generation: m.Generation, Environment: m.EnvironmentID, External: m.ExternalID, Boot: m.BootID}, Status: "running"}, Mode: "compute", Profile: "development", Intent: intent, Updated: clock.now()}}
		o := &Operation{Plan: Plan{Request: Request{ID: "inflight", Action: "apply", Name: "beta", Generation: 1}, Steps: []string{"bootstrap", "verify", "mesh"}}, Fingerprint: "x", Created: clock.now(), Stage: "bootstrap"}
		o.Pending = &Call{Version: 1, ID: "step-inflight", Action: "bootstrap"}
		o.Ticket = "t"
		o.Until = clock.now().Add(8 * time.Minute)
		o.set("running", "", clock.now())
		s.Operations[o.ID] = o
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	return e
}

func TestCheckpointRestoreAfterLosingBothNodes(t *testing.T) {
	clock := &ckptClock{at: time.Unix(1600000000, 0).UTC()}
	e := ckptFleet(t, clock)
	vault := ckptVault(t)
	copy1 := filepath.Join(vault, "fleet.ckpt")
	if r := ckptDo(t, e, "save", copy1); r["saved"] != true || r["sequence"] != uint64(1) || r["grants"] != 2 {
		t.Fatal(r)
	}
	if r := ckptDo(t, e, "save", copy1); r["saved"] != false || r["sequence"] != uint64(1) {
		t.Fatal("unchanged state rewritten", r)
	}
	if r := ckptDo(t, e, "verify", copy1); r["base"] != "active" || r["compatible"] != true || r["claimed"] != false {
		t.Fatal(r)
	}
	// The private copy is the only survivor.
	if err := os.RemoveAll(filepath.Dir(e.Path)); err != nil {
		t.Fatal(err)
	}
	n := ckptNode(t, e, clock.now)
	r := ckptDo(t, n, "restore", copy1)
	id := r["quarantine"]
	if r["base"] != "quarantine" || len(r["blockers"].([]string)) != 3 {
		t.Fatal(r)
	}
	if _, err := n.Read(); !errors.Is(err, ErrState) {
		t.Fatal("quarantine opened as a base", err)
	}
	if _, err := n.Submit(ctx, create("gamma"), false); err == nil {
		t.Fatal("quarantine accepted work")
	}
	if err := n.Tick(ctx, NewID()); err == nil {
		t.Fatal("daemon ran on a quarantine")
	}
	if again := ckptDo(t, n, "restore", copy1); again["quarantine"] != id {
		t.Fatal("restore not idempotent")
	}
	res, err := n.Checkpoint("release", copy1)
	if !errors.Is(err, ErrBusy) || len(res.(map[string]any)["blockers"].([]string)) != 3 {
		t.Fatal("released with live grants or lease", err)
	}
	clock.add(2 * time.Hour)
	r = ckptDo(t, n, "release", copy1)
	if r["base"] != "active" {
		t.Fatal(r)
	}
	s := state(t, n)
	if s.Owner != "" || s.Mirror != nil || len(s.Links) != 0 || s.Version != s.schemaVersion() {
		t.Fatal("restored writer, mirror or grants", s.Owner, s.Links)
	}
	for _, m := range s.Machines {
		if m.Phase != "quarantined" || m.Reason != ckptReason {
			t.Fatal(m.Name, m.Phase)
		}
	}
	if o := s.Operations["create-later"]; o.Status != "blocked" || o.Reason != ckptReason {
		t.Fatal("queued work resumes by itself", o.Status)
	}
	if o := s.Operations["inflight"]; o.Status != "uncertain" || o.Pending == nil || o.Ticket != "" {
		t.Fatal("in-flight effect lost or retried", o.Status, o.Reason)
	}
	if j := s.Jobs["job-1"]; j.Status != "running" || j.Intent == "" {
		t.Fatal("job receipt lost")
	}
	// The same request never submits again; a different command conflicts.
	if _, err := n.RunJob(ctx, "compute", "development", "alpha", "job-1", []string{"false"}); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	if reply, err := n.RunJob(ctx, "compute", "development", "alpha", "job-1", []string{"true"}); err != nil || reply.Status == "running" {
		t.Fatal("job resubmitted", reply.Status, err)
	}
	if err := n.Tick(ctx, NewID()); err != nil {
		t.Fatal(err)
	}
	if o, err := n.Resume(ctx, "inflight"); err != nil || o.Status != "uncertain" || o.Reason != "manual_reconciliation_required" {
		t.Fatal("unknown effect repeated", o, err)
	}
	// The claimed copy is closed: no new save and no second restore.
	if _, err := n.Checkpoint("save", copy1); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	if _, err := ckptNode(t, e, clock.now).Checkpoint("restore", copy1); !errors.Is(err, ErrConflict) {
		t.Fatal("second restore from a claimed copy", err)
	}
	if r := ckptDo(t, n, "save", filepath.Join(vault, "next.ckpt")); r["saved"] != true || r["sequence"] != uint64(1) {
		t.Fatal(r)
	}
}

func TestCheckpointCorruptionAndApproval(t *testing.T) {
	clock := &ckptClock{at: time.Unix(1600000000, 0).UTC()}
	e := ckptFleet(t, clock)
	vault := ckptVault(t)
	path := filepath.Join(vault, "fleet.ckpt")
	ckptDo(t, e, "save", path)
	pristine, err := store.Read(path)
	if err != nil {
		t.Fatal(err)
	}
	reset := func() {
		t.Helper()
		if err := store.Update(path, func([]byte) ([]byte, error) { return pristine, nil }); err != nil {
			t.Fatal(err)
		}
	}
	n := ckptNode(t, e, clock.now)
	refuse := func(want error, what string) {
		t.Helper()
		for _, x := range []struct {
			e      *Engine
			action string
		}{{n, "verify"}, {n, "restore"}, {e, "save"}} {
			if _, err := x.e.Checkpoint(x.action, path); !errors.Is(err, want) {
				t.Fatalf("%s %s: %v", what, x.action, err)
			}
		}
		if _, err := os.Stat(n.Path); !os.IsNotExist(err) {
			t.Fatal(what, "created a base")
		}
	}
	ckptRewrite(t, path, func(f *ckptFile) {
		f.State = bytes.Replace(f.State, []byte(`"status":"queued"`), []byte(`"status":"failed"`), 1)
	})
	refuse(store.ErrCorrupt, "flipped state")
	reset()
	ckptRewrite(t, path, func(f *ckptFile) { f.Header.Epoch += 7 })
	refuse(store.ErrCorrupt, "edited header")
	reset()
	ckptRewrite(t, path, func(f *ckptFile) {
		f.State = bytes.Replace(f.State, []byte(`"alpha"`), []byte(`"\u0061lpha"`), 1)
		f.Header.Size = len(f.State)
		f.Header.Digest = textHash(string(f.State))
		f.Seal = hash(f.Header)
	})
	refuse(ErrState, "resealed alternative encoding")
	reset()
	ckptRewrite(t, path, func(f *ckptFile) { f.Header.Version = 2; f.Seal = hash(f.Header) })
	refuse(store.ErrVersion, "newer format")
	reset()
	// A copy of a live base is not a checkpoint and is never overwritten.
	live, err := store.Read(e.Path)
	if err != nil {
		t.Fatal(err)
	}
	if err := store.Update(path, func([]byte) ([]byte, error) { return live, nil }); err != nil {
		t.Fatal(err)
	}
	refuse(ErrState, "foreign document")
	if after, _ := store.Read(path); !bytes.Equal(after, live) {
		t.Fatal("foreign document overwritten")
	}
	// Damaged SQLite bytes.
	if err := os.WriteFile(path, bytes.Repeat([]byte("x"), 4096), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, x := range []*Engine{n, n, e} {
		for _, action := range []string{"verify", "restore", "save"} {
			if _, err := x.Checkpoint(action, path); err == nil {
				t.Fatal("damaged file accepted by", action)
			}
		}
	}
	if b, _ := os.ReadFile(path); !bytes.Equal(b, bytes.Repeat([]byte("x"), 4096)) {
		t.Fatal("damaged file overwritten")
	}
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	if _, err := n.Checkpoint("verify", path); !errors.Is(err, ErrMissing) {
		t.Fatal(err)
	}
	// Approval of the location.
	ckptDo(t, e, "save", path)
	if err := os.Chmod(path, 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := e.Checkpoint("verify", path); !errors.Is(err, store.ErrUnsafe) {
		t.Fatal("shared file", err)
	}
	if err := os.Chmod(path, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(vault, 0o750); err != nil {
		t.Fatal(err)
	}
	if _, err := e.Checkpoint("verify", path); !errors.Is(err, store.ErrUnsafe) {
		t.Fatal("shared directory", err)
	}
	if err := os.Chmod(vault, 0o700); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(filepath.Dir(vault), "alias")
	if err := os.Symlink(vault, link); err != nil {
		t.Fatal(err)
	}
	for path, want := range map[string]error{
		filepath.Join(link, "fleet.ckpt"):                      store.ErrUnsafe,
		"relative/fleet.ckpt":                                  store.ErrPath,
		vault + "/../vault/fleet.ckpt":                         store.ErrPath,
		filepath.Join(vault, "missing", "fleet.ckpt"):          ErrMissing,
		filepath.Join(filepath.Dir(e.Path), "copy.ckpt"):       ErrInput,
		filepath.Join(filepath.Dir(filepath.Dir(e.Path)), "x"): ErrInput,
	} {
		if _, err := e.Checkpoint("save", path); !errors.Is(err, want) {
			t.Fatal(path, err)
		}
	}
	if _, err := e.Checkpoint("rollback", path); !errors.Is(err, ErrInput) {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(vault, "missing")); !os.IsNotExist(err) {
		t.Fatal("created an unapproved directory")
	}
}

func TestCheckpointContinuityAndWriters(t *testing.T) {
	clock := &ckptClock{at: time.Unix(1600000000, 0).UTC()}
	a := ckptFleet(t, clock)
	vault := ckptVault(t)
	older, newer, shared := filepath.Join(vault, "older.ckpt"), filepath.Join(vault, "newer.ckpt"), filepath.Join(vault, "shared.ckpt")
	ckptDo(t, a, "save", older)
	ckptDo(t, a, "save", shared)
	clock.add(9 * time.Minute)
	submit(t, a, create("delta"), "completed")
	ckptDo(t, a, "save", newer)
	if r := ckptDo(t, a, "save", shared); r["sequence"] != uint64(2) {
		t.Fatal(r)
	}
	// Another lineage cannot silently replace the copy.
	b := lab(t)
	b.Now = clock.now
	submit(t, b, create("omega"), "completed")
	if _, err := b.Checkpoint("save", shared); !errors.Is(err, ErrConflict) {
		t.Fatal("concurrent copy overwritten", err)
	}
	// An active base is never replaced by a restore.
	before, _ := store.Read(a.Path)
	if _, err := a.Checkpoint("restore", newer); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	if after, _ := store.Read(a.Path); !bytes.Equal(before, after) {
		t.Fatal("active base changed")
	}
	// A quarantine accepts a newer copy of the same lineage, never an older one.
	q := ckptNode(t, a, clock.now)
	id := ckptDo(t, q, "restore", newer)["quarantine"]
	if _, err := q.Checkpoint("restore", older); !errors.Is(err, ErrConflict) {
		t.Fatal("rollback of the quarantine", err)
	}
	p := ckptNode(t, a, clock.now)
	ckptDo(t, p, "restore", older)
	if _, err := p.Checkpoint("restore", newer); !errors.Is(err, ErrConflict) {
		t.Fatal("copy claimed by another restore reused", err)
	}
	clock.add(2 * time.Hour)
	if _, err := p.Checkpoint("release", newer); !errors.Is(err, ErrConflict) {
		t.Fatal("released with a copy claimed elsewhere", err)
	}
	ckptDo(t, q, "release", newer)
	if _, err := q.Checkpoint("release", newer); !errors.Is(err, ErrConflict) {
		t.Fatal("released twice", err)
	}
	if v := ckptDo(t, q, "verify", newer); v["quarantine"] != nil || v["base"] != "active" || v["claimed"] != true {
		t.Fatal(v, id)
	}
	// The released base can only continue, never roll the shared copy back.
	ckptDo(t, p, "release", older)
	if _, err := p.Checkpoint("save", shared); !errors.Is(err, ErrConflict) {
		t.Fatal("rollback saved over a newer copy", err)
	}
	if r := ckptDo(t, q, "save", shared); r["saved"] != true || r["sequence"] != uint64(3) {
		t.Fatal(r)
	}
	if _, err := a.Checkpoint("save", shared); !errors.Is(err, ErrConflict) {
		t.Fatal("old writer diverged after the restore", err)
	}
}

func TestCheckpointConcurrentRestoreSingleWinner(t *testing.T) {
	clock := &ckptClock{at: time.Unix(1600000000, 0).UTC()}
	a := ckptFleet(t, clock)
	path := filepath.Join(ckptVault(t), "fleet.ckpt")
	var wg sync.WaitGroup
	saves := make([]error, 2)
	for i := range saves {
		wg.Add(1)
		go func() { defer wg.Done(); _, saves[i] = a.Checkpoint("save", path) }()
	}
	wg.Wait()
	if saves[0] != nil || saves[1] != nil {
		t.Fatal(saves)
	}
	nodes := []*Engine{ckptNode(t, a, clock.now), ckptNode(t, a, clock.now)}
	errs := make([]error, 2)
	for i, n := range nodes {
		wg.Add(1)
		go func() { defer wg.Done(); _, errs[i] = n.Checkpoint("restore", path) }()
	}
	wg.Wait()
	won := 0
	for i, err := range errs {
		if err == nil {
			won++
			continue
		}
		if !errors.Is(err, ErrConflict) {
			t.Fatal(err)
		}
		clock.add(2 * time.Hour)
		if _, err := nodes[i].Checkpoint("release", path); !errors.Is(err, ErrConflict) {
			t.Fatal("losing restore released", err)
		}
	}
	if won != 1 {
		t.Fatal("two restores claimed one copy")
	}
}

func TestCheckpointReplicaPairLost(t *testing.T) {
	a, b, _ := replicated(t)
	seed(t, a)
	submit(t, a, create("queued"), "queued")
	first := elected(t, a, nil)
	err := first.update(func(s *State) error {
		o := s.Operations["create-queued"]
		o.Ticket = NewID()
		o.Epoch = first.leader.Epoch
		o.Until = time.Now().Add(-time.Second)
		o.Pending = &Call{Version: 1, Action: "bootstrap", ID: "attempt"}
		o.set("running", "", time.Now())
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	vault := ckptVault(t)
	path := filepath.Join(vault, "pair.ckpt")
	if r := ckptDo(t, a, "save", path); r["site"] != "source" || r["pair"] != "copy-a" || r["manager"] != "pool" {
		t.Fatal(r)
	}
	if r := ckptDo(t, b, "save", path); r["saved"] != false {
		t.Fatal("reserve and source images differ", r)
	}
	submit(t, a, create("second"), "queued")
	if r := ckptDo(t, b, "save", path); r["saved"] != true || r["site"] != "reserve" || r["sequence"] != uint64(2) {
		t.Fatal(r)
	}
	if r := ckptDo(t, a, "save", path); r["saved"] != false {
		t.Fatal(r)
	}
	snap, _ := store.Read(b.Path)
	// Both nodes and their disks are gone.
	for _, p := range []string{a.Path, b.Path} {
		if err := os.Remove(p); err != nil {
			t.Fatal(err)
		}
	}
	n := ckptNode(t, a, nil)
	for _, bad := range []Policy{
		{Version: 1, Manager: &Manager{ID: "other", FailoverSeconds: 4}},
		{Version: 1, Manager: &Manager{ID: "pool", FailoverSeconds: 4}, Replica: &Replica{ID: "copy-a", Site: "reserve"}},
		{Version: 1, Manager: &Manager{ID: "pool", FailoverSeconds: 4}, Replica: &Replica{ID: "copy-a", Site: "source", Path: a.Policy.Replica.Path, SHA: a.Policy.Replica.SHA}},
	} {
		x := *n
		x.Policy = bad
		if _, err := x.Checkpoint("restore", path); !errors.Is(err, ErrPolicy) {
			t.Fatal("lost pair or other manager accepted", err)
		}
	}
	ckptDo(t, n, "restore", path)
	// A resurrected peer cannot import into the quarantine.
	old := *n
	old.Policy.Replica = &Replica{ID: "copy-a", Site: "reserve"}
	if _, err := old.receive(copyRequest{"pool", "copy-a", 4, snap}); err == nil {
		t.Fatal("old pair imported into quarantine")
	}
	ckptDo(t, n, "release", path)
	s := state(t, n)
	if s.Version != 1 || s.Mirror != nil || s.Owner != "" || s.Leadership.ID != "pool" || s.Leadership.Epoch != 1 {
		t.Fatal(s.Version, s.Leadership)
	}
	if o := s.Operations["create-queued"]; o.Status != "uncertain" || o.Pending == nil || o.Receipt != nil {
		t.Fatal(o.Status, o.Reason)
	}
	if o := s.Operations["create-second"]; o.Status != "blocked" || o.Reason != ckptReason {
		t.Fatal(o.Status)
	}
	leader := elected(t, n, nil)
	if err := leader.Tick(ctx, leader.leader.Writer); err != nil {
		t.Fatal(err)
	}
	if o, err := leader.drive(ctx, "create-queued", true); err != nil || o.Status != "uncertain" || !strings.Contains(o.Reason, "manual") {
		t.Fatal("unknown effect repeated", o, err)
	}
}

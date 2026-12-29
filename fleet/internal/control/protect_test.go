package control

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"fleet/internal/store"
)

func protectedPair(t *testing.T) (*Engine, *Engine, string) {
	t.Helper()
	a, b, _ := replicated(t)
	seed(t, a)
	elected(t, a, nil)
	next, c, dir := replacement(t, b)
	path := filepath.Join(dir, "provision")
	script := `#!/usr/bin/env python3
import sys,json,pathlib
root=pathlib.Path(__file__).parent
q=json.load(sys.stdin)
stage=q["stage"]
with (root/"calls").open("a") as out:
    print(q["action"],stage,q["requestId"],file=out)
reply={k:q[k] for k in ("version","stage","requestId","manager","pair")}
reply.update(status="ok",bootId="a"*64,watching=stage=="activate",digest=q.get("digest",""))
if (root/("lose-"+stage)).exists(): sys.exit(5)
if (root/"wrong").exists(): reply["bootId"]="b"*64
if (root/"stopped").exists(): reply["watching"]=False
print(json.dumps(reply))
`
	if err := os.WriteFile(path, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	b.Policy.Protection = &Protection{Target: "fresh", Next: *next.Policy.Replica, Path: path, SHA: sha}
	if !b.Policy.Protection.valid(b.Policy.Replica, b.Policy.Manager) {
		t.Fatal("plan")
	}
	if _, err := b.elect(NewID(), state(t, b)); err != nil {
		t.Fatal(err)
	}
	return b, c, dir
}

func TestReplicaProtectResumesByLookupOnly(t *testing.T) {
	b, c, dir := protectedPair(t)
	if _, err := b.elect(NewID(), nil); err != ErrBusy {
		t.Fatal(err)
	}
	marker := filepath.Join(dir, "lose-create")
	if err := os.WriteFile(marker, nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := b.Protect(ctx, true); !errors.Is(err, store.ErrUncertain) {
		t.Fatal(err)
	}
	if err := os.Remove(marker); err != nil {
		t.Fatal(err)
	}
	if err := b.Protect(ctx, true); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(filepath.Join(dir, "calls"))
	if err != nil {
		t.Fatal(err)
	}
	lines := strings.Fields(string(raw))
	if len(lines) != 12 || lines[0] != "create" || lines[3] != "lookup" || lines[2] != lines[5] || lines[6] != "configure" || lines[9] != "activate" {
		t.Fatal(lines)
	}
	if s := state(t, c); s.Mirror.Transition != nil || s.Leadership.Epoch != 3 || s.Owner != "" {
		t.Fatal(s)
	}
}

func TestReplicaProtectRejectsDivergence(t *testing.T) {
	b, c, dir := protectedPair(t)
	if err := b.protectStep(ctx); err != nil {
		t.Fatal(err)
	}
	marker := filepath.Join(dir, "wrong")
	if err := os.WriteFile(marker, nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := b.protectStep(ctx); err != store.ErrUncertain {
		t.Fatal(err)
	}
	if _, err := c.Read(); err != ErrMissing {
		t.Fatal(err)
	}
	if err := os.Remove(marker); err != nil {
		t.Fatal(err)
	}
	b.Policy.Protection.Target = "other"
	if err := b.protectStep(ctx); err != ErrPolicy {
		t.Fatal(err)
	}
	b.Policy.Protection.Target = "fresh"
	if err := os.WriteFile(filepath.Join(dir, "stopped"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := b.Protect(ctx, true); err != store.ErrUncertain {
		t.Fatal(err)
	}
	if s := state(t, c); s.Owner != "" || s.Mirror.Transition != nil || s.Mirror.Revision != 1 {
		t.Fatal(s)
	}
	if _, err := b.elect(NewID(), nil); err != ErrBusy {
		t.Fatal(err)
	}
}

func TestReplicaProtectLostSeed(t *testing.T) {
	b, c, dir := protectedPair(t)
	marker := filepath.Join(dir, "lose-data")
	if err := os.WriteFile(marker, nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := b.Protect(ctx, true); err != store.ErrUncertain {
		t.Fatal(err)
	}
	if err := os.Remove(marker); err != nil {
		t.Fatal(err)
	}
	if err := b.selectPair(); err != nil {
		t.Fatal(err)
	}
	if !b.source() || state(t, c).Mirror.Revision != 1 {
		t.Fatal("lost seed")
	}
	if err := b.Protect(ctx, true); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(filepath.Join(dir, "calls"))
	if err != nil || len(strings.Fields(string(raw))) != 9 {
		t.Fatal(err, string(raw))
	}
}

func TestWatchReadyRefusesAnOngoingPromotion(t *testing.T) {
	b, _, _ := protectedPair(t)
	err := b.WatchReady(ctx, true, func() error { t.Fatal("already elected"); return nil })
	if !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
}

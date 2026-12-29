package control

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"testing"

	"fleet/internal/store"
)

func replacement(t *testing.T, old *Engine) (*Engine, *Engine, string) {
	t.Helper()
	next, peer, dir := replicated(t)
	next.Path = old.Path
	next.Policy.Replica.ID = "copy-b"
	next.Policy.Replica.Replaces = "copy-a"
	peer.Policy.Replica.ID = "copy-b"
	b, err := json.Marshal(peer.Policy)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(dir, "reserve", ".config", "fleet", "policy.json"), b, 0600); err != nil {
		t.Fatal(err)
	}
	return next, peer, dir
}

func TestReplicaRebuildFencesOldPair(t *testing.T) {
	a, b, _ := replicated(t)
	seed(t, a)
	submit(t, a, create("one"), "queued")
	elected(t, a, nil)
	next, c, _ := replacement(t, b)
	if _, err := next.ReplicaCommand("rebuild"); err != ErrConflict {
		t.Fatal("unpromoted", err)
	}
	electedB := elected(t, b, state(t, b))
	if _, err := next.ReplicaCommand("rebuild"); err != ErrBusy {
		t.Fatal("active", err)
	}
	if _, err := b.exchangeManager(ctx, "release", *electedB.leader); err != nil {
		t.Fatal(err)
	}
	if _, err := next.ReplicaCommand("seed"); err != ErrPolicy {
		t.Fatal("seed", err)
	}
	if _, err := next.ReplicaCommand("rebuild"); err != nil {
		t.Fatal(err)
	}
	if s := state(t, c); s.Mirror.Revision != 1 || s.Mirror.Promoted || s.Leadership.Epoch != 2 || s.Operations["create-one"].Status != "queued" {
		t.Fatal(s)
	}
	if _, err := b.Read(); err != ErrPolicy {
		t.Fatal("stale handle", err)
	}
	if _, err := a.Read(); err == nil {
		t.Fatal("old pair still active")
	}
	if _, err := next.ReplicaCommand("rebuild"); err == nil {
		t.Fatal("repeated transition")
	}
	elected(t, next, nil)
	elected(t, c, state(t, c))
	if s := state(t, c); s.Leadership.Epoch != 4 || !s.Mirror.Promoted {
		t.Fatal(s)
	}
	if _, err := next.Read(); err != ErrConflict {
		t.Fatal("second stale writer", err)
	}
}

func TestReplicaRebuildLostConfirmation(t *testing.T) {
	a, b, _ := replicated(t)
	seed(t, a)
	elected(t, a, nil)
	leader := elected(t, b, state(t, b))
	if _, err := b.exchangeManager(ctx, "release", *leader.leader); err != nil {
		t.Fatal(err)
	}
	next, c, dir := replacement(t, b)
	marker := filepath.Join(dir, "lose-data")
	if err := os.WriteFile(marker, nil, 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := next.ReplicaCommand("rebuild"); !errors.Is(err, store.ErrUncertain) {
		t.Fatal(err)
	}
	if s := state(t, c); s.Mirror.Revision != 1 {
		t.Fatal(s)
	}
	if err := os.Remove(marker); err != nil {
		t.Fatal(err)
	}
	if _, err := next.ReplicaCommand("sync"); err != nil {
		t.Fatal(err)
	}
	if s := state(t, next); s.Mirror.Revision != 1 || s.Mirror.Pending {
		t.Fatal(s)
	}
}

func TestReplicaRebuildOccupied(t *testing.T) {
	a, b, _ := replicated(t)
	seed(t, a)
	elected(t, a, nil)
	leader := elected(t, b, state(t, b))
	if _, err := b.exchangeManager(ctx, "release", *leader.leader); err != nil {
		t.Fatal(err)
	}
	next, c, _ := replacement(t, b)
	occupied := *next
	occupied.Path = filepath.Join(filepath.Dir(c.Path), "other.sqlite")
	r := *next.Policy.Replica
	r.Replaces = ""
	occupied.Policy.Replica = &r
	seed(t, &occupied)
	if _, err := next.ReplicaCommand("rebuild"); err != ErrConflict {
		t.Fatal(err)
	}
	if !state(t, b).Mirror.Promoted || state(t, c).Leadership.Epoch != 0 {
		t.Fatal("overwritten")
	}
	for _, bad := range []string{"copy-b", "Bad!"} {
		next.Policy.Replica.Replaces = bad
		if next.Policy.Replica.valid(next.Policy.Manager) {
			t.Fatal(bad)
		}
	}
}

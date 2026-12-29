package control

import (
	"errors"
	"os"
	"path/filepath"
	"testing"

	"fleet/internal/store"
)

func protectionOf(t *testing.T, e *Engine) map[string]any {
	t.Helper()
	v, err := e.ReplicaCommand("health")
	if err != nil {
		t.Fatal(err)
	}
	return v.(map[string]any)
}

func mark(t *testing.T, path string) {
	t.Helper()
	if err := os.WriteFile(path, nil, 0600); err != nil {
		t.Fatal(err)
	}
}

// The first grant after a replacement can be staged and never delivered. The
// reserve still names no owner, so it waits forever: only the source can move.
func TestSupervisedSourceSettlesAnUndeliveredGrant(t *testing.T) {
	a, b, dir := replicated(t)
	if p := protectionOf(t, a)["protection"]; p != protectionUnseeded {
		t.Fatal(p)
	}
	seed(t, a)
	if p := protectionOf(t, a); p["protection"] != protectionConfirmed || p["planned"] != false {
		t.Fatal(p)
	}
	offline := filepath.Join(dir, "offline")
	mark(t, offline)
	if _, err := a.elect(NewID(), nil); !errors.Is(err, store.ErrUncertain) {
		t.Fatal(err)
	}
	if p := protectionOf(t, a)["protection"]; p != protectionUnreachable {
		t.Fatal(p)
	}
	if err := os.Remove(offline); err != nil {
		t.Fatal(err)
	}
	if p := protectionOf(t, a)["protection"]; p != protectionPending {
		t.Fatal(p)
	}
	if err := a.Daemon(ctx, true); !errors.Is(err, store.ErrUncertain) {
		t.Fatal("changed without the opt-in", err)
	}
	if s := state(t, b); s.Owner != "" || s.Mirror.Revision != 1 {
		t.Fatal(s.Mirror)
	}
	t.Setenv(ManagerResumeEnv, resumeReport(t))
	// An unavailable reserve keeps the source stopped, with the intent intact.
	mark(t, offline)
	if err := a.Daemon(ctx, true); !errors.Is(err, store.ErrUncertain) {
		t.Fatal(err)
	}
	if err := os.Remove(offline); err != nil {
		t.Fatal(err)
	}
	if err := a.Daemon(ctx, true); err != nil {
		t.Fatal(err)
	}
	// The undelivered grant was honoured, observed as lost and then replaced.
	if s := state(t, b); s.Leadership.Epoch != 2 || s.Owner != "" || s.Mirror.Promoted {
		t.Fatal(s.Leadership)
	}
	if p := protectionOf(t, a)["protection"]; p != protectionConfirmed {
		t.Fatal(p)
	}
}

func TestSupervisedSourceNeverSettlesPastAPromotion(t *testing.T) {
	a, b, dir := replicated(t)
	seed(t, a)
	first := elected(t, a, nil)
	seen := state(t, b)
	offline := filepath.Join(dir, "offline")
	mark(t, offline)
	if _, err := first.exchangeManager(ctx, "pulse", *first.leader); !errors.Is(err, store.ErrUncertain) {
		t.Fatal(err)
	}
	elected(t, b, seen)
	if err := os.Remove(offline); err != nil {
		t.Fatal(err)
	}
	before, err := store.Read(b.Path)
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv(ManagerResumeEnv, resumeReport(t))
	if err := a.Daemon(ctx, true); err == nil {
		t.Fatal("fenced source became a writer")
	}
	after, err := store.Read(b.Path)
	if err != nil || string(before) != string(after) {
		t.Fatal("promoted copy changed", err)
	}
	if p := protectionOf(t, a)["protection"]; p != protectionSuperseded {
		t.Fatal(p)
	}
	if p := protectionOf(t, b)["protection"]; p != protectionSingle {
		t.Fatal(p)
	}
}

func TestReplacedPairIsAnsweredButNeverWritten(t *testing.T) {
	a, b, _ := replicated(t)
	seed(t, a)
	elected(t, a, nil)
	last := state(t, b)
	stale, err := image(*last)
	if err != nil {
		t.Fatal(err)
	}
	leader := elected(t, b, last)
	if _, err := b.exchangeManager(ctx, "release", *leader.leader); err != nil {
		t.Fatal(err)
	}
	next, c, _ := replacement(t, b)
	if _, err := next.receive(copyRequest{"pool", "copy-a", 4, nil}); err == nil {
		t.Fatal("answered before the rebuild")
	}
	if _, err := next.ReplicaCommand("rebuild"); err != nil {
		t.Fatal(err)
	}
	ack, err := next.receive(copyRequest{"pool", "copy-a", 4, nil})
	if err != nil || !ack.Promoted || ack.ID != "copy-a" || ack.Digest != "" {
		t.Fatal(ack, err)
	}
	if _, err := next.receive(copyRequest{"pool", "copy-a", 4, stale}); err != ErrConflict {
		t.Fatal(err)
	}
	for _, q := range []copyRequest{{"other", "copy-a", 4, nil}, {"pool", "copy-z", 4, nil}, {"pool", "copy-b", 4, nil}, {"pool", "copy-a", 5, nil}} {
		if _, err := next.receive(q); err != ErrPolicy {
			t.Fatal(q.ID, err)
		}
	}
	if p := protectionOf(t, next); p["protection"] != protectionConfirmed || p["revision"] != uint64(1) {
		t.Fatal(p)
	}
	if p := protectionOf(t, c); p["protection"] != protectionPassive || p["digest"] != protectionOf(t, next)["digest"] {
		t.Fatal(p)
	}
}

func TestReplacementIsReportedUntilTheSuccessorIsArmed(t *testing.T) {
	b, c, dir := protectedPair(t)
	if p := protectionOf(t, b); p["protection"] != protectionReplacing || p["replacementStage"] != "create" || p["awaitingEvidence"] != false || p["planned"] != true {
		t.Fatal(p)
	}
	mark(t, filepath.Join(dir, "lose-create"))
	t.Setenv(ManagerResumeEnv, resumeReport(t))
	for range 2 {
		if err := b.Protect(ctx, true); !errors.Is(err, store.ErrUncertain) {
			t.Fatal(err)
		}
		if p := protectionOf(t, b); p["awaitingEvidence"] != true || p["epoch"] != uint64(2) {
			t.Fatal(p)
		}
	}
	if _, err := b.Submit(ctx, create("early"), true); err != ErrBusy {
		t.Fatal("queue opened with a single copy", err)
	}
	if err := os.Remove(filepath.Join(dir, "lose-create")); err != nil {
		t.Fatal(err)
	}
	if err := b.Protect(ctx, true); err != nil {
		t.Fatal(err)
	}
	if err := b.selectPair(); err != nil {
		t.Fatal(err)
	}
	if p := protectionOf(t, b); p["protection"] != protectionConfirmed || p["planned"] != false {
		t.Fatal(p)
	}
	if p := protectionOf(t, c); p["protection"] != protectionPassive || p["planned"] != false {
		t.Fatal(p)
	}
}

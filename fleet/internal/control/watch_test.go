package control

import (
	"context"
	"encoding/json"
	"net/http"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func arm(a, b *Engine) {
	for _, e := range []*Engine{a, b} {
		j := e.Policy.Journals["trial"]
		j.FailoverSeconds = 3
		e.Policy.Journals["trial"] = j
	}
}

func TestWatchElection(t *testing.T) {
	a, b, q, dir, count := journalPair(t, message)
	arm(a, b)
	c := *b
	c.Path = filepath.Join(dir, "other", "fleet.sqlite")
	done := make(chan bool, 2)
	for _, candidate := range []*Engine{b, &c} {
		go func() {
			r, err := runInference(candidate, "watch", q)
			done <- err == nil && r.Status == "saved"
		}()
	}
	if r, err := runInference(a, "start", q); err != nil || r.Reason != "effect_unconfirmed" {
		t.Fatal(r, err)
	}
	j := a.Policy.Journals["trial"]
	key := hash([]string{q.Environment, q.Thread, q.Run})
	first, err := transact(j.Directory, "primary", journalRequest{Action: "read", Key: key})
	if err != nil {
		t.Fatal(err)
	}
	beat := journalRequest{Action: "pulse", Key: key, Intent: first.Intent, Writer: first.Writer}
	for range 4 {
		time.Sleep(time.Second)
		if _, err := transact(j.Directory, "primary", beat); err != nil {
			t.Fatal(err)
		}
		if count() != 1 {
			t.Fatal("healthy owner lost")
		}
	}
	if _, err := transact(j.Directory, "standby", journalRequest{Action: "takeover", Key: key, Intent: first.Intent, Writer: first.Writer, Expected: first.token("takeover")}); err != ErrConflict {
		t.Fatal("stale election", err)
	}
	start := time.Now()
	if <-done == <-done || count() != 2 || time.Since(start) < 2800*time.Millisecond {
		t.Fatal("election failed", count())
	}
	if _, err := transact(j.Directory, "primary", beat); err != ErrConflict {
		t.Fatal("old heartbeat accepted", err)
	}
}

func TestWatchNoBlindRetry(t *testing.T) {
	a, b, q, _, count := journalPair(t, "")
	if _, err := runInference(b, "watch", q); err != ErrPolicy {
		t.Fatal(err)
	}
	arm(a, b)
	for _, action := range []string{"start", "reconcile"} {
		if r, err := runInference(a, action, q); err != nil || r.Status != "uncertain" {
			t.Fatal(r, err)
		}
	}
	if r, err := runInference(b, "watch", q); err != nil || r.Reason != "inference_unconfirmed" || count() != 2 {
		t.Fatal(r, err)
	}
}

func TestWatchCancellation(t *testing.T) {
	a, b, q, _, _ := journalPair(t, message)
	arm(a, b)
	ctx, cancel := context.WithTimeout(context.Background(), 150*time.Millisecond)
	defer cancel()
	raw, _ := json.Marshal(q)
	if _, err := b.Infer(ctx, "watch", "trial", 1, strings.NewReader(string(raw))); err != context.DeadlineExceeded {
		t.Fatal(err)
	}
}

func TestPulseDuringSlowPost(t *testing.T) {
	a, q, dir, count := toolLab(t, func(_ int, r *http.Request) string { time.Sleep(2200 * time.Millisecond); return message })
	j := Journal{ID: "rc9", Directory: filepath.Join(dir, "authority"), FailoverSeconds: 3}
	a.Policy.Journals = map[string]Journal{"trial": j}
	if r, err := runInference(a, "start", q); err != nil || r.Status != "saved" {
		t.Fatal(r, err)
	}
	row, err := transact(j.Directory, "primary", journalRequest{Action: "read", Key: hash([]string{q.Environment, q.Thread, q.Run})})
	if err != nil || row.Pulse < 1 || row.Revision != 2 || count.Load() != 1 {
		t.Fatal(err, row.Pulse, row.Revision)
	}
}

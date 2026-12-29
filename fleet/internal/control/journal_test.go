package control

import (
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"testing"

	"fleet/internal/inference"
	"fleet/internal/store"
)

func journalPair(t *testing.T, answer string) (*Engine, *Engine, inferenceInput, string, func() int32) {
	t.Helper()
	a, q, dir, n := toolLab(t, func(i int, _ *http.Request) string {
		if i == 1 {
			return function
		}
		return answer
	})
	if err := os.WriteFile(filepath.Join(dir, "after"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	j := Journal{ID: "rc8", Directory: filepath.Join(dir, "authority")}
	a.Policy.Journals = map[string]Journal{"trial": j}
	m := state(t, a).Machines["trial"]
	j.Standby = &Standby{Endpoint: m.Endpoint, Profile: m.Profile.Name, Digest: m.Profile.Digest}
	b := &Engine{Path: filepath.Join(dir, "second", "fleet.sqlite"), Policy: Policy{Profiles: a.Policy.Profiles, Inference: a.Policy.Inference, Journals: map[string]Journal{"trial": j}}}
	return a, b, q, dir, n.Load
}

func TestJournalHandover(t *testing.T) {
	a, b, q, dir, count := journalPair(t, message)
	if _, err := runInference(b, "start", q); err == nil {
		t.Fatal("standby started")
	}
	if r, err := runInference(a, "start", q); err != nil || r.Reason != "effect_unconfirmed" {
		t.Fatal(r, err)
	}
	if _, err := runInference(b, "reconcile", q); err == nil {
		t.Fatal("standby acted before transfer")
	}
	wrong := q
	wrong.Messages = []inference.Message{{Role: "user", Text: "wrong"}}
	if _, err := runInference(b, "takeover", wrong); err != ErrConflict {
		t.Fatal(err)
	}
	j := b.Policy.Journals["trial"]
	j.Standby.ExternalID += "x"
	if _, err := runInference(b, "takeover", q); err != ErrConflict {
		t.Fatal(err)
	}
	j.Standby.ExternalID = state(t, a).Machines["trial"].ExternalID
	key := hash([]string{q.Environment, q.Thread, q.Run})
	stale, err := transact(j.Directory, "primary", journalRequest{Key: key, Action: "read"})
	if err != nil {
		t.Fatal(err)
	}
	results := make(chan bool, 2)
	for range 2 {
		go func() { r, err := runInference(b, "takeover", q); results <- err == nil && r.Status == "transferred" }()
	}
	if <-results == <-results {
		t.Fatal("need exactly one owner")
	}
	if _, err := transact(j.Directory, "primary", journalRequest{Action: "write", Key: key, Intent: stale.Intent, Writer: stale.Writer, Expected: hash(stale), Next: stale.Data}); err != ErrConflict {
		t.Fatal("stale writer", err)
	}
	for _, op := range []string{"start", "reconcile", "takeover"} {
		if _, err := runInference(a, op, q); err == nil {
			t.Fatal("stale primary", op)
		}
	}
	if _, err := runInference(b, "takeover", q); err == nil {
		t.Fatal("second transfer")
	}
	if count() != 1 {
		t.Fatal(count())
	}
	a.Policy.Journals = nil
	if _, err := runInference(a, "start", q); err != ErrConflict {
		t.Fatal("local fallback", err)
	}
	if err := os.Remove(a.Path); err != nil {
		t.Fatal(err)
	}
	if r, err := runInference(b, "reconcile", q); err != nil || r.Status != "saved" {
		t.Fatal(r, err)
	}
	prefix := ""
	q.Persisted = &prefix
	if r, err := runInference(b, "resume", q); err != nil || r.Suffix == nil || *r.Suffix != "done" {
		t.Fatal(r, err)
	}
	if r, err := runInference(b, "resume", q); err != nil || r.Reason != "delivery_unconfirmed" || r.Suffix != nil {
		t.Fatal(r, err)
	}
	prefix = "done"
	if r, err := runInference(b, "confirm", q); err != nil || r.Status != "confirmed" {
		t.Fatal(r, err)
	}
	trace, err := os.ReadFile(filepath.Join(dir, "trace"))
	if err != nil || string(trace) != "apply\nlookup\n" || count() != 2 || len(state(t, b).Machines) != 0 {
		t.Fatal(string(trace), count(), err)
	}
	row, err := transact(j.Directory, "standby", journalRequest{Key: key, Action: "read"})
	var saved savedAnswer
	if err != nil || row.Owner != "standby" || json.Unmarshal(row.Data, &saved) != nil || saved.Text != "" || !saved.Confirmed {
		t.Fatal(err)
	}
}

func TestJournalUnknownPostAndMissingLedger(t *testing.T) {
	a, b, q, _, count := journalPair(t, "")
	for _, action := range []string{"start", "reconcile"} {
		if r, err := runInference(a, action, q); err != nil || r.Status != "uncertain" {
			t.Fatal(r, err)
		}
	}
	if _, err := runInference(b, "takeover", q); err == nil {
		t.Fatal("POST already reserved")
	}
	j := a.Policy.Journals["trial"]
	key := hash([]string{q.Environment, q.Thread, q.Run})
	if err := os.Remove(filepath.Join(j.Directory, key+".sqlite")); err != nil {
		t.Fatal(err)
	}
	if _, err := runInference(a, "start", q); err == nil || count() != 2 {
		t.Fatal(err, count())
	}
}
func TestJournalLostAck(t *testing.T) {
	a, _, q, dir, count := journalPair(t, message)
	path := filepath.Join(dir, "nop")
	if err := os.WriteFile(path, []byte("#!/bin/sh\nexit 1\n"), 0700); err != nil {
		t.Fatal(err)
	}
	sha, _ := AdapterDigest(path)
	a.Policy.Journals["trial"] = Journal{ID: "rc8", Path: path, SHA: sha}
	if _, err := runInference(a, "start", q); err != store.ErrUncertain || count() != 0 {
		t.Fatal(err, count())
	}
}

func TestIndependentStandbyRace(t *testing.T) {
	a, b, q, dir, count := journalPair(t, message)
	c := *b
	c.Path = filepath.Join(dir, "third", "fleet.sqlite")
	if r, err := runInference(a, "start", q); err != nil || r.Reason != "effect_unconfirmed" {
		t.Fatal(r, err)
	}
	type attempt struct {
		e   *Engine
		won bool
	}
	results := make(chan attempt, 2)
	for _, e := range []*Engine{b, &c} {
		go func() {
			r, err := runInference(e, "takeover", q)
			results <- attempt{e, err == nil && r.Status == "transferred"}
		}()
	}
	win, lose := <-results, <-results
	if !win.won {
		win, lose = lose, win
	}
	if !win.won || lose.won {
		t.Fatal("two independent candidates did not elect one writer")
	}
	if _, err := runInference(lose.e, "reconcile", q); err == nil || count() != 1 {
		t.Fatal("losing standby accepted", err)
	}
	if r, err := runInference(win.e, "reconcile", q); err != nil || r.Status != "saved" || count() != 2 {
		t.Fatal(r, err)
	}
}

func TestTransferredDeliveryKeepsReservation(t *testing.T) {
	a, b, q, _, count := journalPair(t, message)
	if _, err := runInference(a, "start", q); err != nil {
		t.Fatal(err)
	}
	if r, err := runInference(a, "reconcile", q); err != nil || r.Status != "saved" {
		t.Fatal(r, err)
	}
	prefix := ""
	q.Persisted = &prefix
	if r, err := runInference(a, "resume", q); err != nil || r.Suffix == nil {
		t.Fatal(r, err)
	}
	q.Persisted = nil
	if r, err := runInference(b, "takeover", q); err != nil || r.Status != "transferred" {
		t.Fatal(r, err)
	}
	q.Persisted = &prefix
	if r, err := runInference(b, "resume", q); err != nil || r.Reason != "delivery_unconfirmed" || r.Suffix != nil {
		t.Fatal(r, err)
	}
	prefix = "do"
	if r, err := runInference(b, "resume", q); err != nil || r.Suffix == nil || *r.Suffix != "ne" || count() != 2 {
		t.Fatal(r, err)
	}
}

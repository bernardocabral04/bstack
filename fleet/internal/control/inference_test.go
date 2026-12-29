package control

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"

	"fleet/internal/inference"
	"fleet/internal/store"
)

func testInput(t *testing.T, e *Engine) inferenceInput {
	t.Helper()
	submit(t, e, create("trial"), "completed")
	return inferenceInput{Environment: state(t, e).Machines["trial"].EnvironmentID, Thread: "thread", Run: "run", Messages: []inference.Message{{Role: "user", Text: "private"}}}
}
func runInference(e *Engine, action string, q inferenceInput) (InferenceReceipt, error) {
	if action == "status" {
		q.Persisted = nil
		q.Messages = nil
	}
	b, _ := json.Marshal(q)
	return e.Infer(ctx, action, "trial", 1, strings.NewReader(string(b)))
}
func TestInference(t *testing.T) {
	e := lab(t)
	q := testInput(t, e)
	check := func(action, status, suffix string) {
		t.Helper()
		r, err := runInference(e, action, q)
		if err != nil || r.Status != status || suffix == "" && r.Suffix != nil || suffix != "" && (r.Suffix == nil || *r.Suffix != suffix) {
			t.Fatal(action, r, err)
		}
	}
	check("start", "saved", "")
	check("start", "saved", "")
	check("status", "saved", "")
	changed := q
	changed.Messages = []inference.Message{{Role: "user", Text: "other"}}
	if _, err := runInference(e, "start", changed); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	prefix := "wrong"
	q.Persisted = &prefix
	check("resume", "blocked", "")
	prefix = "Resposta "
	check("resume", "issued", "simulada pelo Fleet.")
	check("resume", "uncertain", "")
	prefix = ""
	check("resume", "uncertain", "")
	prefix = "Resposta simulada"
	check("resume", "issued", " pelo Fleet.")
	if _, err := runInference(e, "confirm", q); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
	prefix += " pelo Fleet."
	check("resume", "complete", "")
	check("confirm", "confirmed", "")
	check("confirm", "confirmed", "")
	check("status", "confirmed", "")
	check("resume", "confirmed", "")
	path := filepath.Join(filepath.Dir(e.Path), "inference", hash([]string{q.Environment, q.Thread, q.Run})+".sqlite")
	for _, file := range []string{path, e.Path} {
		b, err := store.Read(file)
		if err != nil || strings.Contains(string(b), "private") || strings.Contains(string(b), prefix) {
			t.Fatal("unexpected data", err)
		}
	}
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	q.Persisted = nil
	check("start", "uncertain", "")
}
func TestInferenceSingleConsumer(t *testing.T) {
	e := lab(t)
	q := testInput(t, e)
	if _, err := runInference(e, "start", q); err != nil {
		t.Fatal(err)
	}
	q.Persisted = new(string)
	results := make(chan string, 2)
	for range 2 {
		go func() {
			r, err := runInference(e, "resume", q)
			if err != nil {
				t.Error(err)
			}
			results <- r.Status
		}()
	}
	a, b := <-results, <-results
	if !(a == "issued" && b == "uncertain" || b == "issued" && a == "uncertain") {
		t.Fatal(a, b)
	}
}
func TestInferenceNoRetry(t *testing.T) {
	var count atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		count.Add(1)
		w.WriteHeader(500)
	}))
	defer server.Close()
	e := lab(t)
	q := testInput(t, e)
	s := state(t, e)
	s.Simulated = false
	b, _ := json.Marshal(s)
	if err := store.Update(e.Path, func([]byte) ([]byte, error) { return b, nil }); err != nil {
		t.Fatal(err)
	}
	e.Simulated = false
	if _, err := runInference(e, "start", q); err != ErrPolicy {
		t.Fatal(err)
	}
	key := filepath.Join(filepath.Dir(e.Path), "key")
	if err := os.WriteFile(key, []byte("fake"), 0600); err != nil {
		t.Fatal(err)
	}
	p := s.Machines["trial"].Profile
	e.Policy.Profiles = map[string]string{p.Name: p.Digest}
	e.Policy.Inference = map[string]inference.Config{"trial": {Environment: q.Environment, Generation: 1, Pool: p.CPA, Model: "test", KeyFile: key, Address: server.Listener.Addr().String()}}
	for _, action := range []string{"start", "start", "status", "resume"} {
		if action == "resume" {
			q.Persisted = new(string)
		}
		r, err := runInference(e, action, q)
		if err != nil || r.Status != "uncertain" || r.Suffix != nil || count.Load() != 1 {
			t.Fatal(action, err, r, count.Load(), p.CPA)
		}
	}
}

func TestInferenceScopeAndInput(t *testing.T) {
	e := lab(t)
	q := testInput(t, e)
	b, _ := json.Marshal(q)
	if _, err := e.Infer(ctx, "start", "trial", 2, strings.NewReader(string(b))); err != ErrConflict {
		t.Fatal(err)
	}
	for _, bad := range []string{
		strings.Replace(string(b), "user", "assistant", 1),
		strings.Replace(string(b), "{", `{"RUNID":"other",`, 1),
		strings.Replace(string(b), "{", `{"tools":[],`, 1),
		string(b) + "{}",
	} {
		if _, err := e.Infer(ctx, "start", "trial", 1, strings.NewReader(bad)); err != ErrInput {
			t.Fatal("ambiguous request", err)
		}
	}
	if len(state(t, e).Inferences) != 0 {
		t.Fatal("unexpected claim")
	}
	if _, err := runInference(e, "start", q); err != nil {
		t.Fatal(err)
	}
	other := q
	other.Thread = "new"
	if _, err := runInference(e, "status", other); err != ErrMissing {
		t.Fatal(err)
	}
	other = q
	other.Environment = "different"
	if _, err := runInference(e, "status", other); err != ErrConflict {
		t.Fatal(err)
	}
	if err := e.update(func(s *State) error { s.Machines["trial"].ExternalID = "moved"; return nil }); err != nil {
		t.Fatal(err)
	}
	if _, err := runInference(e, "start", q); err != ErrConflict {
		t.Fatal(err)
	}
}

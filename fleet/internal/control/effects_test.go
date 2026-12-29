package control

import (
	"encoding/json"
	"fmt"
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

const sampleTool = `#!/usr/bin/python3 -IB
import os,json,sys
q=json.load(sys.stdin)
assert "CPA_POOL_KEY" not in os.environ and "HOME" not in os.environ
with open("trace","a") as f: print(q["action"],file=f)
key=q["requestId"]
if q["action"]=="apply":
    assert q["arguments"]["note"]
    if os.path.exists("before"): sys.exit(1)
    with open(key,"x") as f: f.write(q["arguments"]["note"])
    if os.path.exists("after"): sys.exit(1)
else:
    assert "arguments" not in q and os.path.exists(key)
if os.path.exists("wrong"): key="other"
print(json.dumps(dict(version=1,status="applied",requestId=key,output="private result")))
`

func toolLab(t *testing.T, step func(int, *http.Request) string) (*Engine, inferenceInput, string, *atomic.Int32) {
	t.Helper()
	t.Setenv("CPA_POOL_KEY", "sentinel")
	var count atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		output := step(int(count.Add(1)), r)
		if output == "" {
			w.WriteHeader(503)
			return
		}
		fmt.Fprintf(w, `data: {"type":"response.completed","response":{"status":"completed","id":"response","model":"test","output":[%s]}}`, output)
	}))
	t.Cleanup(server.Close)
	e := lab(t)
	q := testInput(t, e)
	s := state(t, e)
	s.Simulated = false
	b, _ := json.Marshal(s)
	if err := store.Update(e.Path, func([]byte) ([]byte, error) { return b, nil }); err != nil {
		t.Fatal(err)
	}
	e.Simulated = false
	dir := filepath.Dir(e.Path)
	path := filepath.Join(dir, "record")
	if err := os.WriteFile(path, []byte(sampleTool), 0700); err != nil {
		t.Fatal(err)
	}
	key := filepath.Join(dir, "key")
	if err := os.WriteFile(key, []byte("fake"), 0600); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	p := s.Machines["trial"].Profile
	e.Policy.Profiles = map[string]string{p.Name: p.Digest}
	e.Policy.Inference = map[string]inference.Config{"trial": {Environment: q.Environment, Generation: 1, Pool: p.CPA, Model: "test", KeyFile: key, Address: server.Listener.Addr().String(), Tools: []inference.Tool{{Name: "record", Description: "record", Parameters: map[string]string{"note": "text"}, Threads: []string{q.Thread}, Path: path, SHA: sha}}}}
	return e, q, dir, &count
}

const function = `{"type":"function_call","status":"completed","name":"record","call_id":"call_1","arguments":"{\"note\":\"private note\"}"}`
const message = `{"type":"message","role":"assistant","content":[{"type":"output_text","text":"done"}]}`

func TestEffectBoundaries(t *testing.T) {
	for _, tc := range []struct{ name, output, status string }{
		{"unknown", strings.Replace(function, "record", "shell", 1), "blocked"},
		{"extra", strings.Replace(function, `private note`, `note\",\"path\":\"bad`, 1), "blocked"},
		{"duplicate", strings.Replace(function, `private note`, `note\",\"note\":\"bad`, 1), "blocked"},
		{"multi", function + "," + function, "uncertain"},
		{"partial", strings.Replace(function, "completed", "in_progress", 1), "uncertain"},
		{"unapproved", function, "uncertain"},
		{"modified", function, "blocked"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			e, q, dir, n := toolLab(t, func(_ int, r *http.Request) string {
				var body map[string]any
				if json.NewDecoder(r.Body).Decode(&body) != nil || (body["tools"] == nil) != (tc.name == "unapproved") {
					t.Error("wrong scope")
				}
				return tc.output
			})
			if tc.name == "unapproved" {
				q.Thread = "elsewhere"
			}
			if tc.name == "modified" {
				if err := os.WriteFile(filepath.Join(dir, "record"), []byte(sampleTool+"\n"), 0700); err != nil {
					t.Fatal(err)
				}
			}
			for _, action := range []string{"start", "status", "reconcile"} {
				result, err := runInference(e, action, q)
				if err != nil || result.Status != tc.status || len(result.Effects) != 0 || n.Load() != 1 {
					t.Fatal(action, result, err, n.Load())
				}
			}
			if _, err := os.Stat(filepath.Join(dir, "trace")); !os.IsNotExist(err) {
				t.Fatal("tool ran")
			}
		})
	}
}

func TestEffectReconciliation(t *testing.T) {
	for _, mode := range []string{"before", "after", "wrong", "lost-post", "duplicate-call", "duplicate-effect", "limit"} {
		t.Run(mode, func(t *testing.T) {
			e, q, dir, n := toolLab(t, func(i int, r *http.Request) string {
				if i == 1 {
					return function
				}
				var body struct {
					Input []json.RawMessage
					Tools []json.RawMessage
				}
				if json.NewDecoder(r.Body).Decode(&body) != nil || len(body.Input) != 1+2*(i-1) || !strings.Contains(string(body.Input[len(body.Input)-1]), "private result") {
					t.Error("missing tool output")
				}
				switch mode {
				case "lost-post":
					return ""
				case "duplicate-call":
					return strings.Replace(function, "private note", "other", 1)
				case "duplicate-effect":
					return strings.Replace(function, "call_1", "call_2", 1)
				case "limit":
					if i <= inference.MaxCalls {
						return strings.NewReplacer("call_1", fmt.Sprintf("call_%d", i), "private note", fmt.Sprintf("note %d", i)).Replace(function)
					}
					if len(body.Tools) > 0 {
						t.Error("limit not enforced")
					}
				}
				return message
			})
			if err := os.WriteFile(filepath.Join(dir, mode), nil, 0600); err != nil {
				t.Fatal(err)
			}
			check := func(action, status string) InferenceReceipt {
				t.Helper()
				result, err := runInference(e, action, q)
				if err != nil || result.Status != status || len(result.Effects) == 0 {
					t.Fatal(action, result, err)
				}
				raw, _ := json.Marshal(result)
				if strings.Contains(string(raw), "private") {
					t.Fatal("receipt leak")
				}
				return result
			}
			trace := "apply\n"
			calls := int32(1)
			switch mode {
			case "before", "wrong", "after":
				check("start", "uncertain")
				check("start", "uncertain")
				check("status", "uncertain")
				altered := q
				altered.Messages = []inference.Message{{Role: "user", Text: "other"}}
				if _, err := runInference(e, "reconcile", altered); err != ErrConflict {
					t.Fatal(err)
				}
				trace += "lookup\n"
				if mode == "after" {
					results := make(chan InferenceReceipt, 2)
					for range 2 {
						go func() {
							r, err := runInference(e, "reconcile", q)
							if err != nil {
								t.Error(err)
							}
							results <- r
						}()
					}
					for range 2 {
						r := <-results
						if r.Status != "saved" && r.Status != "uncertain" {
							t.Fatal(r)
						}
					}
					check("reconcile", "saved")
					calls = 2
					end := "done"
					q.Persisted = &end
					check("confirm", "confirmed")
					b, err := store.Read(filepath.Join(dir, "inference", hash([]string{q.Environment, q.Thread, q.Run})+".sqlite"))
					if err != nil || strings.Contains(string(b), "private") || strings.Contains(string(b), "done") {
						t.Fatal("payload retained", err)
					}
				} else {
					check("reconcile", "uncertain")
				}
			case "lost-post":
				calls = 2
				check("start", "uncertain")
				check("reconcile", "uncertain")
			case "limit":
				calls = inference.MaxCalls + 1
				trace = strings.Repeat("apply\n", inference.MaxCalls)
				if len(check("start", "saved").Effects) != inference.MaxCalls {
					t.Fatal("wrong effect count")
				}
			default:
				calls = 2
				check("start", "blocked")
				check("reconcile", "blocked")
			}
			got, err := os.ReadFile(filepath.Join(dir, "trace"))
			if err != nil || (string(got) != trace && !(mode == "after" && string(got) == trace+"lookup\n")) || n.Load() != calls {
				t.Fatal(err, string(got), n.Load())
			}
		})
	}
}

func TestEffectPolicyChange(t *testing.T) {
	e, q, dir, n := toolLab(t, func(i int, _ *http.Request) string {
		if i == 1 {
			return function
		}
		return message
	})
	if err := os.WriteFile(filepath.Join(dir, "after"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	if r, err := runInference(e, "start", q); err != nil || r.Reason != "effect_unconfirmed" {
		t.Fatal(r, err)
	}
	tool := &e.Policy.Inference["trial"].Tools[0]
	tool.Threads = []string{"other"}
	if _, err := runInference(e, "reconcile", q); err != ErrConflict {
		t.Fatal(err)
	}
	tool.Threads = append(tool.Threads, q.Thread)
	if r, err := runInference(e, "reconcile", q); err != nil || r.Status != "saved" {
		t.Fatal(r, err)
	}
	got, err := os.ReadFile(filepath.Join(dir, "trace"))
	if err != nil || string(got) != "apply\nlookup\n" || n.Load() != 2 {
		t.Fatal(err, string(got), n.Load())
	}
}

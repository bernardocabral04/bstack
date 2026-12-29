package inference

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
)

const final = `data: {"type":"response.completed","response":{"status":"completed","id":"x","model":"test-2026-01-02","output":[{"type":"reasoning"},{"type":"message","role":"assistant","content":[{"type":"output_text","text":"Olá!\n"}]}]}}`
const stream = `event: response.created
data: {"type":"response.created","response":{"id":"x"}}

data: {"type":"response.output_text.delta","delta":"Olá"}
data: {"type":"response.output_text.delta","delta":"!\n"}
`

func TestStream(t *testing.T) {
	for _, s := range []string{final, stream + final} {
		r, err := readStream(strings.NewReader(s), "test")
		if err != nil || r.Text != "Olá!\n" || r.ID != "x" {
			t.Fatal(r, err)
		}
	}
	for _, s := range []string{
		"", stream, stream + "data: [DONE]", stream + "data: {", stream + "data: {\"type\":\"response.failed\"}\n" + final,
		strings.Replace(final, `"id":"x"`, `"ID":"bad","id":"x"`, 1), stream + strings.Replace(final, "Olá", "Bye", 1), strings.Replace(final, "test", "other", 1),
		strings.Replace(final, "completed\",\"id", "incomplete\",\"id", 1),
		strings.Replace(final, "reasoning", "function_call", 1),
		strings.Replace(final, "output_text", "refusal", 1),
		stream + strings.Replace(final, "\"x\"", "\"z\"", 1), strings.Replace(final, "Olá", strings.Repeat("a", MaxText), 1),
	} {
		if _, err := readStream(strings.NewReader(s), "test"); err == nil {
			t.Fatal("invalid stream accepted", len(s))
		}
	}
}
func TestPost(t *testing.T) {
	var calls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := calls.Add(1)
		if r.URL.Path != "/v1/responses" || r.Method != "POST" || r.Header.Get("Authorization") != "Bearer test-key" {
			t.Error("wrong request")
		}
		raw, _ := io.ReadAll(r.Body)
		var payload struct {
			Store, Stream bool
			Model         string
			Input         []struct {
				Role    string
				Content []struct{ Type, Text string }
			}
		}
		if json.Unmarshal(raw, &payload) != nil || payload.Store || !payload.Stream || payload.Model != "test" || len(payload.Input) != 3 || payload.Input[1].Content[0].Type != "output_text" {
			t.Error("history")
		}
		switch n {
		case 1:
			fmt.Fprint(w, stream+final)
		case 2:
			http.Redirect(w, r, "/other", 307)
		default:
			w.WriteHeader(503)
		}
	}))
	defer server.Close()
	dir, _ := filepath.EvalSymlinks(t.TempDir())
	path := filepath.Join(dir, "key")
	if err := os.WriteFile(path, []byte("test-key\n"), 0600); err != nil {
		t.Fatal(err)
	}
	c := Config{Address: server.Listener.Addr().String(), Model: "test", KeyFile: path}
	client, err := Open(c)
	if err != nil {
		t.Fatal(err)
	}
	for i := 1; i <= 3; i++ {
		_, err := client.Run(context.Background(), []Message{{"user", "a"}, {"assistant", "b"}, {"user", "c"}})
		if (err == nil) != (i == 1) || int(calls.Load()) != i {
			t.Fatal(i, err)
		}
	}
	os.Chmod(path, 0644)
	if _, err := Open(c); err == nil {
		t.Fatal("public key file")
	}
	for _, bad := range []string{"example.com:8318", "127.0.0.1:0", "1.1.1.1:8318", "127.0.0.1:80@evil"} {
		c.Address = bad
		if c.Valid() {
			t.Fatal(bad)
		}
	}
}

func TestFunctionStream(t *testing.T) {
	const args = `data: {"type":"response.function_call_arguments.delta","item_id":"fc","delta":"{}"}
data: {"type":"response.function_call_arguments.done","item_id":"fc","arguments":"{}"}
`
	const done = `data: {"type":"response.completed","response":{"status":"completed","model":"test","id":"resp","output":[{"type":"function_call","name":"record","id":"fc","status":"completed","call_id":"c","arguments":"{}"}]}}`
	for _, s := range []string{args + done, done} {
		r, err := parseStream(strings.NewReader(s), "test", true)
		if err != nil || r.Call == nil || r.Call.ID != "c" || r.Call.Arguments != "{}" || len(r.Items) != 1 {
			t.Fatal(r, err)
		}
		if _, err := readStream(strings.NewReader(s), "test"); err == nil {
			t.Fatal("unexpected function in text mode")
		}
	}
	for _, s := range []string{args, args + final, args + strings.Replace(done, `"id":"fc"`, `"id":"other"`, 1), strings.Replace(args, "{}", "[]", 1) + done, args + strings.Replace(done, "{}", "[]", 1)} {
		if _, err := parseStream(strings.NewReader(s), "test", true); err == nil {
			t.Fatal("ambiguous call accepted")
		}
	}
}

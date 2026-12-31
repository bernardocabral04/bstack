package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"

	"fleet/executor"
	"fleet/internal/fleet"
)

const receiptPool = `{"pools":{"boxes":{"members":["station"],"strategy":"capacity"},"remote":{"members":["other"],"strategy":"priority"}},"runFrom":{"other":["station"]}}`

func TestPoolSendExclusive(t *testing.T) {
	h := poolHome(t, receiptPool)
	inv, err := fleet.ActiveInventory(h)
	if err != nil {
		t.Fatal(err)
	}
	req := executor.PoolRequest{RequestID: "probe-1", Source: "station", Target: "other", Environment: "test-other", Pool: "remote", Home: true, Args: []string{"echo", "private synthetic argument"}}
	q := req.ReceiptQuery()
	var wg sync.WaitGroup
	var wins atomic.Int32
	for range 12 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			err := reservePoolSend(h, *inv, q)
			if err == nil {
				wins.Add(1)
			} else if !os.IsExist(err) {
				t.Error(err)
			}
		}()
	}
	wg.Wait()
	if wins.Load() != 1 {
		t.Fatal("reservations", wins.Load())
	}
	m, err := readPoolSend(h, req.RequestID)
	if err != nil || m.Query != q || m.Route != poolSendRoute(*inv, q) {
		t.Fatal(m, err)
	}
	path, err := poolSendPath(h, q.RequestID, false)
	if err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(path)
	if err != nil || bytes.Contains(data, []byte(req.Args[1])) || bytes.Contains(data, []byte("other.invalid")) {
		t.Fatal(err, "private input retained")
	}
	for _, bad := range []string{"", `{}`, strings.Replace(string(data), `"version":1`, `"version":1,"version":1`, 1), string(data) + `{}`} {
		if err := os.WriteFile(path, []byte(bad), 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := readPoolSend(h, q.RequestID); err == nil {
			t.Fatal("bad record accepted")
		}
		if err := reservePoolSend(h, *inv, q); !os.IsExist(err) {
			t.Fatal(err)
		}
	}
}

func TestPoolSendStatusLocal(t *testing.T) {
	h := poolHome(t, receiptPool)
	const id = "finished.255"
	args := []string{"run", "--machine", "station", "--request-id", id, "--home", "--", "/bin/sh", "-c", "printf proof; printf e >&2; exit 255"}
	var out, stderr bytes.Buffer
	dry := append([]string{"run", "--dry-run"}, args[1:]...)
	if code := run(dry, &out, &stderr); code != 0 || !strings.Contains(out.String(), `"state":"missing"`) {
		t.Fatal(code, out.String(), stderr.String())
	}
	if _, err := readPoolSend(h, id); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("dry run wrote a record", err)
	}
	out.Reset()
	stderr.Reset()
	if code := run(args, &out, &stderr); code != 255 || out.String() != "proof" || stderr.String() != "e" {
		t.Fatal(code, out.String(), stderr.String())
	}
	for _, attempt := range [][]string{args, dry, {"run", "--pool", "boxes", "--home", "--request-id", id, "--", "/bin/echo", "other"}} {
		out.Reset()
		stderr.Reset()
		if code := run(attempt, &out, &stderr); code != 3 || out.Len() != 0 || !strings.Contains(stderr.String(), "pool receipt") {
			t.Fatal(code, out.String(), stderr.String())
		}
	}
	r := command(t, 0, "pool", "receipt", id)
	data := r.Data.(map[string]any)
	if data["state"] != "completed" || data["exitCode"] != float64(255) || data["target"] != "station" || data["requestId"] != id {
		t.Fatal(r)
	}
	out.Reset()
	stderr.Reset()
	if code := run([]string{"pool", "receipt", id}, &out, &stderr); code != 0 || out.String() != "Pedido finished.255 · station · código 255\n" || stderr.Len() != 0 {
		t.Fatal(code, out.String(), stderr.String())
	}
	if r := command(t, 5, "pool", "receipt", "absent"); r.Reasons[0].Code != "request_not_found" {
		t.Fatal(r)
	}
	args = []string{"run", "--pool", "boxes", "--home", "--request-id", "pool.0", "--", "/usr/bin/printf", "%s\n", "--help"}
	out.Reset()
	stderr.Reset()
	if code := run(args, &out, &stderr); code != 0 || out.String() != "--help\n" {
		t.Fatal(code, out.String(), stderr.String())
	}
	if r := command(t, 0, "pool", "receipt", "pool.0"); r.Data.(map[string]any)["exitCode"] != float64(0) {
		t.Fatal(r)
	}
}

func TestPoolSendRefusesUnknownReceiver(t *testing.T) {
	h := waitHome(t, "unsupported")
	var out, stderr bytes.Buffer
	for _, flags := range [][]string{{}, {"--dry-run"}} {
		args := append([]string{"run", "--machine", "other", "--home", "--request-id", "safe-01"}, flags...)
		args = append(args, "--", "/usr/bin/true")
		if code := run(args, &out, &stderr); code != 3 {
			t.Fatal(code, stderr.String())
		}
	}
	if _, err := readPoolSend(h, "safe-01"); !os.IsNotExist(err) {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(h, "calls")); !os.IsNotExist(err) {
		t.Fatal("unexpected dispatch", err)
	}
}

func TestPoolSendMalformedInputs(t *testing.T) {
	h := poolHome(t, receiptPool)
	for _, opts := range [][]string{{"--request-id", ".."}, {"--request-id", "bad/id"}, {"--request-id", "a", "--request-id", "b"}, {"--request-id", ""}, {"--request-id", strings.Repeat("x", 97)}} {
		args := append([]string{"run", "--machine", "station", "--home"}, opts...)
		args = append(args, "--", "/bin/true")
		if code := run(args, io.Discard, io.Discard); code != 2 {
			t.Fatal(args, code)
		}
	}
	for _, args := range [][]string{{"pool", "receipt"}, {"pool", "receipt", "a", "--", "echo"}, {"pool", "receipt", "a", "--machine", "station"}, {"pool", "receipt", "a", "--json", "--json"}} {
		if code := run(args, io.Discard, io.Discard); code != 2 {
			t.Fatal(args, code)
		}
	}
	dir := filepath.Join(h, ".local", "state", "fleet")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	dest := t.TempDir()
	if err := os.Symlink(dest, filepath.Join(dir, "pool-sends")); err != nil {
		t.Fatal(err)
	}
	if code := run([]string{"run", "--machine", "station", "--home", "--request-id", "safe", "--", "/bin/true"}, io.Discard, io.Discard); code != 3 {
		t.Fatal(code)
	}
	if files, err := os.ReadDir(dest); err != nil || len(files) != 0 {
		t.Fatal(files, err)
	}
}

func TestPoolReceiptNoCommand(t *testing.T) {
	h := poolHome(t, `{"pools":{"boxes":{"members":["station"],"strategy":"capacity"}},"runFrom":{"station":["other"]}}`)
	req := executor.PoolRequest{RequestID: "read-only", Source: "other", Target: "station", Environment: "test-local", Pool: "boxes", Home: true, Args: []string{"/bin/echo", "payload"}}
	b, err := json.Marshal(req.ReceiptQuery())
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	runQuery := func(raw string) int {
		out.Reset()
		return machinePoolCommand([]string{"pool-receipt"}, strings.NewReader(raw), &out, io.Discard)
	}
	if code := runQuery(string(b)); code != 0 || !strings.Contains(out.String(), `"state":"missing"`) {
		t.Fatal(code, out.String())
	}
	for _, raw := range []string{
		`{"args":["exec"],` + string(b[1:]), `{"requestId":"other-id",` + string(b[1:]), string(b) + "{}",
		strings.Replace(string(b), "test-local", "other", 1), strings.Replace(string(b), "boxes", "missing", 1),
		strings.Replace(string(b), "other", "station", 1), strings.Repeat("x", 8193),
	} {
		if code := runQuery(raw); code == 0 || out.Len() != 0 {
			t.Fatal(code, out.String())
		}
	}
	if _, err := readPoolSend(h, req.RequestID); !os.IsNotExist(err) {
		t.Fatal("query wrote an intent", err)
	}
}
func TestPoolSendLostResponseStaysPinned(t *testing.T) {
	h := waitHome(t, "ordinary")
	ssh := filepath.Join(h, "ssh")
	b, err := os.ReadFile(ssh)
	if err != nil {
		t.Fatal(err)
	}
	handler := `'"$HOME/.local/bin/fleet" pool-receipt')
	printf r >>"$HOME/reads"
	if [ -f "$HOME/calls" ]; then
		case "$MODE" in
			unreachable) exit 255 ;;
			missing) state='"state":"missing"' ;;
			tampered) state='"state":"completed","exitCode":0,"requestId":"other"' ;;
			*) state='"state":"completed","exitCode":7,"reservedAt":"2026-12-29T15:00:00Z","finishedAt":"2026-12-29T15:00:01Z"' ;;
		esac
	else
		state='"state":"missing"'
	fi
	/usr/bin/printf '{"version":1,%s,%s\n' "$state" "${request#?}"
	exit 0 ;;
`
	const hook = `'"$HOME/.local/bin/fleet" pool-exec')`
	if err := os.WriteFile(ssh, []byte(strings.Replace(string(b), hook, handler+hook, 1)), 0700); err != nil {
		t.Fatal(err)
	}
	const id = "lost-connection"
	args := []string{"run", "--pool", "boxes", "--home", "--request-id", id, "--wait-ready", "7", "--", "/usr/bin/true"}
	var stderr bytes.Buffer
	if code := run(args, io.Discard, &stderr); code != 255 || !strings.Contains(stderr.String(), "pool receipt "+id) {
		t.Fatal(code, stderr.String())
	}
	for _, mode := range []string{"unreachable", "missing", "tampered", "ordinary"} {
		t.Setenv("MODE", mode)
		want := 5
		if mode == "ordinary" {
			want = 0
		}
		r := command(t, want, "pool", "receipt", id)
		if want == 0 && r.Data.(map[string]any)["exitCode"] != float64(7) {
			t.Fatal(r)
		}
		if code := run(args, io.Discard, io.Discard); code != 3 {
			t.Fatal("repeated", mode, code)
		}
	}
	// A send made before the remote SSH address changed is not evidence
	// about the current destination. Do not query either machine.
	previous, err := fleet.ActiveInventory(h)
	if err != nil || previous == nil {
		t.Fatal(err)
	}
	other := previous.Machines["other"]
	other.SSH = "prior.invalid"
	previous.Machines["other"] = other
	prior := executor.PoolRequest{RequestID: "previous-route", Pool: "boxes", Source: "station", Target: "other", Environment: "test-other", Home: true, Args: []string{"/usr/bin/true"}}
	if err := reservePoolSend(h, *previous, prior.ReceiptQuery()); err != nil {
		t.Fatal(err)
	}
	if r := command(t, 5, "pool", "receipt", prior.RequestID); r.Reasons[0].Code != "route_changed" {
		t.Fatal(r)
	}
	path := os.Getenv("POOL_PATH")
	if err := os.WriteFile(path, []byte(`{"pools":{"boxes":{"strategy":"priority","members":["other"]}}}`), 0600); err != nil {
		t.Fatal(err)
	}
	if r := command(t, 5, "pool", "receipt", id); r.Reasons[0].Code != "receipt_unconfirmed" {
		t.Fatal(r)
	}
	if calls, err := os.ReadFile(filepath.Join(h, "calls")); err != nil || bytes.Count(calls, []byte("\n")) != 1 {
		t.Fatal("dispatch count", err, string(calls))
	}
	if reads, err := os.ReadFile(filepath.Join(h, "reads")); err != nil || string(reads) != "rrrrr" {
		t.Fatal("unexpected status traffic", err, string(reads))
	}
}

func TestPoolReceiptCannotRunStatusProgram(t *testing.T) {
	h := poolHome(t, receiptPool)
	program := filepath.Join(h, "status")
	if err := os.WriteFile(program, []byte("#!/bin/sh\nprintf unexpected > \"$HOME/ran-status\"\nexit 79\n"), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", h+string(os.PathListSeparator)+os.Getenv("PATH"))
	for _, tc := range []struct {
		args []string
		code int
	}{
		{[]string{"run", "status", "req", "--json"}, 2},
		{[]string{"run", "status", "req"}, 2},
		{[]string{"run", "--suite", "status", "req"}, 2},
		{[]string{"run", "--runtime-seconds", "42", "status", "req", "--json"}, 2},
		{[]string{"run", "status", "req", "--", "/usr/bin/true"}, 2},
		{[]string{"pool", "receipt", "req", "--json"}, 5},
		{[]string{"pool", "receipt", "req", "--", "status"}, 2},
	} {
		if got := run(tc.args, io.Discard, io.Discard); got != tc.code {
			t.Fatalf("%q: %d", tc.args, got)
		}
	}
	if _, err := os.Lstat(filepath.Join(h, "ran-status")); !os.IsNotExist(err) {
		t.Fatal("status was executed", err)
	}
	var stderr bytes.Buffer
	if code := run([]string{"run", "--", "status", "req"}, io.Discard, &stderr); code != 79 {
		t.Fatal("explicit program", code, stderr.String())
	}
	if _, err := os.Stat(filepath.Join(h, "ran-status")); err != nil {
		t.Fatal(err)
	}
}

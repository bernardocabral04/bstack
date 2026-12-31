//go:build unix

package executor

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

// Exercise fd 2 in a process of its own. A bytes.Buffer does not reproduce
// the SIGPIPE raised when sshd stops reading diagnostics after a reservation.
func TestPoolReceiptClosedDiagnostics(t *testing.T) {
	if os.Getenv("FLEET_TEST_CLOSED_STDERR") == "1" {
		for _, mode := range []string{"missing", "checkout", "busy"} {
			e, req := receiptExecutor(t, false)
			want := 1
			switch mode {
			case "missing":
				req.Args = []string{filepath.Join(e.home, "missing")}
			case "checkout":
				req.Home = false
				req.Checkout = &PoolCheckout{Dir: "absent"}
				want = 3
			case "busy":
				slot, err := e.slot(0, true)
				if err != nil {
					t.Fatal(err)
				}
				defer slot.Close()
			}
			code := e.RunInPool(req, nil, io.Discard, os.Stderr)
			r, err := e.ReadPoolReceipt(req.ReceiptQuery())
			if code != want || err != nil || r.State != "refused" || r.ExitCode == nil || *r.ExitCode != want {
				t.Fatal(mode, code, r, err)
			}
		}
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
	defer cancel()
	reader, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	reader.Close()
	defer writer.Close()
	cmd := exec.CommandContext(ctx, os.Args[0], "-test.run=^TestPoolReceiptClosedDiagnostics$")
	cmd.Env = append(gitEnv(dir(t)), "TMPDIR="+dir(t), "FLEET_TEST_CLOSED_STDERR=1", "GORACE=atexit_sleep_ms=0")
	var b bytes.Buffer
	cmd.Stdout, cmd.Stderr = &b, writer
	if err := cmd.Run(); err != nil {
		t.Fatalf("receiver lost the refusal: %v %s", err, b.String())
	}
}

type disconnectedOutput struct {
	err   error
	calls int
}

func (w *disconnectedOutput) Write(p []byte) (int, error) {
	w.calls++
	return len(p) / 2, w.err
}

func TestPoolOutputDrainStreams(t *testing.T) {
	for _, cause := range []error{syscall.EPIPE, syscall.ECONNRESET, io.ErrClosedPipe, &os.PathError{Op: "write", Err: syscall.EPIPE}, syscall.ENOSPC, io.ErrShortWrite} {
		w := &disconnectedOutput{err: cause}
		var healthy bytes.Buffer
		stdout, stderr := drainPoolOutput(w, &healthy)
		n, err := io.WriteString(stdout, "first!")
		if cause == syscall.ENOSPC || cause == io.ErrShortWrite {
			if n != 3 || !errors.Is(err, cause) {
				t.Fatal("hid output failure", cause, n, err)
			}
			continue
		}
		if n != 6 || err != nil {
			t.Fatal("propagated disconnect", cause, n, err)
		}
		n, err = io.WriteString(stdout, "second")
		if n != 6 || err != nil || w.calls != 1 {
			t.Fatal("retried failed stream", cause, w.calls, n, err)
		}
		if _, err := io.WriteString(stderr, "healthy"); err != nil || healthy.String() != "healthy" {
			t.Fatal("lost other stream")
		}
	}
	var combined bytes.Buffer
	o, e := drainPoolOutput(&combined, &combined)
	if o != e {
		t.Fatal("racing writers")
	}
}

func TestPoolOutputDrainVerifiedOnly(t *testing.T) {
	e, req := receiptExecutor(t, false)
	original := req.ReceiptQuery()
	req.DrainOutput = true
	if q := req.ReceiptQuery(); !q.Valid() || q.IntentSHA256 == original.IntentSHA256 {
		t.Fatal("missing intent binding")
	}
	if e.RunInPool(req, nil, io.Discard, io.Discard) != 2 {
		t.Fatal("accepted on pool-exec")
	}
	for _, invalid := range []func(*PoolRequest){
		func(r *PoolRequest) { r.RequestID = "" },
		func(r *PoolRequest) { r.Source = r.Target },
		func(r *PoolRequest) { r.Home = false },
	} {
		bad := req
		invalid(&bad)
		if e.RunVerifiedInPool(bad, nil, io.Discard, io.Discard) != 2 {
			t.Fatal("accepted invalid request")
		}
	}
	if r, err := e.ReadPoolReceipt(original); err != nil || r.State != "missing" {
		t.Fatal(r, err)
	}
}

func TestPoolOutputDrainReceipt(t *testing.T) {
	for _, tc := range []string{"stdout", "stderr", "both", "combined", "heavy", "signal"} {
		t.Run(tc, func(t *testing.T) {
			e, req := receiptExecutor(t, tc == "heavy")
			req.DrainOutput = true
			req.Args = []string{"/bin/sh", "-ec", `
printf 'entered\n' >>effect
/bin/dd if=/dev/zero bs=16384 count=80 2>/dev/null
/bin/dd if=/dev/zero bs=16384 count=80 >&2 2>/dev/null
printf 'finished\n' >>effect
exit 7`}
			want := 7
			if tc == "signal" {
				req.Args[2] = "printf 'entered\\n' >>effect; kill -TERM $$"
				want = 143
			}
			var good bytes.Buffer
			var out, diag io.Writer = &disconnectedOutput{err: syscall.EPIPE}, &disconnectedOutput{err: syscall.EPIPE}
			switch tc {
			case "stdout":
				diag = &good
			case "stderr":
				out = &good
			case "combined":
				out, diag = &good, &good
			}
			q := req.ReceiptQuery()
			run := func() int { return e.RunVerifiedInPool(req, nil, out, diag) }
			if tc == "heavy" {
				if _, err := e.reservePoolReceipt(q); err != nil {
					t.Fatal(err)
				}
				key, err := e.queueKey(7462)
				if err != nil {
					t.Fatal(err)
				}
				launch := poolLaunch{Key: key, Ticket: strings.Repeat("b", 64), Request: req}
				p, err := e.poolTicketPath(q, launch.Ticket)
				if err != nil || os.Mkdir(p, 0700) != nil {
					t.Fatal("no launch ticket", err)
				}
				measure, _ := idle()
				measure.scope, measure.Scopes = "heavy-sh-7462.scope", 1
				e.resources = func() (Resources, error) { return measure, nil }
				b, err := json.Marshal(launch)
				if err != nil {
					t.Fatal(err)
				}
				run = func() int { return e.receivePoolLaunch(b, nil, out, diag) }
			}
			if code := run(); code != want {
				t.Fatal("unexpected code", code, good.Len())
			}
			if tc == "combined" && good.Len() != 2*16384*80 || (tc == "stdout" || tc == "stderr") && good.Len() != 16384*80 {
				t.Fatal("wrong number of bytes", good.Len())
			}
			if r, err := e.ReadPoolReceipt(q); err != nil || r.State != "completed" || r.ExitCode == nil || *r.ExitCode != want {
				t.Fatal("terminal receipt", r, err)
			}
			if code := run(); code != 3 {
				t.Fatal("duplicate", code)
			}
			wantEffect := "entered\nfinished\n"
			if tc == "signal" {
				wantEffect = "entered\n"
			}
			b, err := os.ReadFile(filepath.Join(e.home, "effect"))
			if err != nil || string(b) != wantEffect {
				t.Fatal("effect", string(b), err)
			}
			if n, err := e.occupied(1); n != 0 || err != nil {
				t.Fatal("slot leak", n, err)
			}
		})
	}
}

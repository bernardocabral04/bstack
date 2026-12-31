package executor

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os/exec"
	"sync"
	"time"
)

// PoolAdmission binds a verified receipt query to one still-open SSH channel.
// Before Dispatch, the remote end has no executable payload. After Dispatch
// the only allowed recovery is a receipt query, even if the SSH client fails.
type PoolAdmission struct {
	query    PoolReceiptQuery
	receiver *PoolReceiver
	cmd      *exec.Cmd
	input    io.WriteCloser
	output   *io.PipeReader
	log      admissionStream
	done     chan struct{}
	waitErr  error
}

// Receiver returns only evidence already compared with the caller's pins.
func (a *PoolAdmission) Receiver() *PoolReceiver {
	if a == nil || a.receiver == nil {
		return nil
	}
	copy := *a.receiver
	return &copy
}

// Accept an error writer only after the handshake. The caller may use the
// same non-thread-safe writer for stdout and stderr.
type admissionStream struct {
	mu  *sync.Mutex
	dst io.Writer
}

func (w *admissionStream) Write(p []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.dst.Write(p)
}

func (a *PoolAdmission) interrupt() {
	_ = a.cmd.Process.Kill()
	_ = a.input.Close()
	_ = a.output.Close()
}

// Close abandons an unused admission. It never writes a command.
func (a *PoolAdmission) Close() {
	if a != nil && a.cmd != nil {
		a.interrupt()
		<-a.done
		a.cmd = nil
	}
}

// Pending means SSH has not already exited. A later exit may still race
// the sender's reservation and must then be reconciled via the receipt.
func (a *PoolAdmission) Pending() bool {
	if a == nil || a.cmd == nil {
		return false
	}
	select {
	case <-a.done:
		return false
	default:
		return true
	}
}

// OpenPoolAdmission sends only the query, as one bounded JSON line. An
// affirmative reply is not a reservation. The caller still needs to check
// policy and persist the exclusive sender record before calling Dispatch.
func (e *Executor) OpenPoolAdmission(ctx context.Context, q PoolReceiptQuery) (PoolReceipt, *PoolAdmission, error) {
	return e.openPoolAdmission(ctx, q, q, nil)
}

func (e *Executor) openPoolAdmission(ctx context.Context, q PoolReceiptQuery, probe any, expected *PoolReceiver) (PoolReceipt, *PoolAdmission, error) {
	var empty PoolReceipt
	m, ok := e.inv.Machines[q.Target]
	if !ok || !q.Valid() || q.Target == e.inv.Local || q.Source != e.inv.Local || q.Environment != m.Environment || ctx.Err() != nil {
		return empty, nil, errPoolReceipt
	}
	header, err := json.Marshal(probe)
	if err != nil || len(header) > poolReceiptLimit {
		return empty, nil, errPoolReceipt
	}
	// The readiness timeout must never kill a command that the caller has
	// already sent. Only this initial exchange is cancellable by that context.
	ctx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	cmd := exec.Command("ssh", sshArgs(m.SSH, `"$HOME/.local/bin/fleet" pool-admit`, true)...)
	input, err := cmd.StdinPipe()
	if err != nil {
		return empty, nil, errPoolReceipt
	}
	r, w := io.Pipe()
	a := &PoolAdmission{query: q, cmd: cmd, input: input, output: r, done: make(chan struct{}), log: admissionStream{mu: &sync.Mutex{}, dst: io.Discard}}
	cmd.Stdout, cmd.Stderr, cmd.WaitDelay = w, &a.log, time.Second
	if err := cmd.Start(); err != nil {
		input.Close()
		r.Close()
		w.Close()
		return empty, nil, errPoolReceipt
	}
	go func() {
		a.waitErr = cmd.Wait()
		w.Close()
		close(a.done)
	}()
	stopped := make(chan struct{})
	stop := context.AfterFunc(ctx, func() {
		a.interrupt()
		close(stopped)
	})
	n, writeErr := input.Write(append(header, '\n'))
	reader := bufio.NewReaderSize(r, poolReceiptLimit+1)
	line, readErr := reader.ReadSlice('\n')
	if !stop() {
		<-stopped
	}
	if ctx.Err() != nil || writeErr != nil || n != len(header)+1 || readErr != nil || reader.Buffered() != 0 {
		a.Close()
		// The reader gets EOF only after Wait has reaped SSH. A partial reply,
		// malformed frame, expiry or application-level refusal is never retried.
		if ctx.Err() == nil && readErr == io.EOF && len(line) == 0 && cmd.ProcessState != nil && cmd.ProcessState.ExitCode() == 255 {
			return empty, nil, ErrPoolReceiptTransport
		}
		return empty, nil, errPoolReceipt
	}
	var receipt PoolReceipt
	if expected != nil {
		receipt, err = decodeVerifiedReply(line[:len(line)-1], q, *expected)
	} else {
		receipt, err = decodePoolReceipt(line[:len(line)-1], q)
	}
	if err != nil || receipt.State != "missing" {
		a.Close()
		return receipt, nil, err
	}
	a.receiver = expected
	return receipt, a, nil
}

// Dispatch consumes this channel. An interrupted write, copy or wait leaves
// the sender record in place. There is deliberately no reconnect path here.
func (a *PoolAdmission) Dispatch(req PoolRequest, out, errOut io.Writer) int {
	if a == nil || a.cmd == nil {
		return 3
	}
	defer a.Close()
	if req.ReceiptQuery() != a.query || req.DrainOutput != (a.receiver != nil && a.receiver.DrainOutput) {
		return 3
	}
	body, err := json.Marshal(req)
	if err != nil || len(body) > PoolRequestLimit {
		return 2
	}
	a.log.mu.Lock()
	a.log.dst = errOut
	a.log.mu.Unlock()
	// Bound delivery of the body separately from runtime. The receiver
	// requires EOF and an exact match to the acknowledged intent.
	timeout := time.AfterFunc(20*time.Second, func() { _ = a.input.Close() })
	n, writeErr := a.input.Write(body)
	timeout.Stop()
	closeErr := a.input.Close()
	if writeErr != nil || n != len(body) || closeErr != nil {
		return 255
	}
	_, copyErr := io.Copy(&admissionStream{mu: a.log.mu, dst: out}, a.output)
	if copyErr != nil {
		_, _ = io.Copy(io.Discard, a.output)
	}
	<-a.done
	status := a.cmd.ProcessState
	a.cmd = nil
	if copyErr != nil || status == nil || status.ExitCode() < 0 || status.ExitCode() == 255 || a.waitErr != nil && status.ExitCode() == 0 {
		fmt.Fprintln(errOut, "Resultado SSH incerto. Confirma o recibo no destino.")
		return 255
	}
	return status.ExitCode()
}

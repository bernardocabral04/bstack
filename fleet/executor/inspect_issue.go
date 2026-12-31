package executor

import (
	"bytes"
	"context"
	"os/exec"
)

// ProbeIssue is a local diagnosis of a failed capacity read. Keep SSH
// diagnostics (including interactive verification links) out of the result.
// None of these hints establishes a machine's identity or authorizes a job.
type ProbeIssue string

const (
	SSHClient       ProbeIssue = "ssh_client"
	SSHConfirmation ProbeIssue = "ssh_confirmation"
	SSHAccess       ProbeIssue = "ssh_access"
	SSHHostKey      ProbeIssue = "ssh_host_key"
	SSHTimeout      ProbeIssue = "ssh_timeout"
	SSHTransport    ProbeIssue = "ssh_transport"
	SSHPartial      ProbeIssue = "ssh_partial"
	WorkerExit      ProbeIssue = "worker_exit"
	WorkerReply     ProbeIssue = "worker_reply"
)

func (i ProbeIssue) Error() string { return string(i) }

// Allow the existing single retry for a missing reading or a lost transport
// with no response. A partial response, refusal or invalid reply is final.
func (i ProbeIssue) RetryRead() bool {
	return i == "" || i == SSHTimeout || i == SSHTransport
}

// ProbeTimeout identifies the signal the client observed, not the stage or
// endpoint that caused the delay. Both signals remain the same ProbeIssue.
type ProbeTimeout string

const (
	LocalDeadline ProbeTimeout = "local_deadline"
	SSHReported   ProbeTimeout = "ssh_reported"
)

type probeTimeoutError struct{ source ProbeTimeout }

func (probeTimeoutError) Error() string { return SSHTimeout.Error() }
func (probeTimeoutError) Unwrap() error { return SSHTimeout }

// ProbeFailure only accepts diagnoses from the local inspection transport.
// Other failures, including malformed replies, carry no timeout detail.
func ProbeFailure(err error) (ProbeIssue, ProbeTimeout) {
	switch failure := err.(type) {
	case ProbeIssue:
		return failure, ""
	case probeTimeoutError:
		return SSHTimeout, failure.source
	default:
		return WorkerReply, ""
	}
}

// Always drain both pipes, but bound the bytes retained for a read-only
// probe. An oversized response is never accepted, even with a valid prefix.
type probeBuffer struct {
	data     []byte
	limit    int
	overflow bool
}

func (b *probeBuffer) Write(p []byte) (int, error) {
	n := min(len(p), b.limit-len(b.data))
	b.data = append(b.data, p[:n]...)
	b.overflow = b.overflow || n != len(p)
	return len(p), nil
}

// A batch probe can't answer an interactive check. Recognize the complete
// two-line prompt, even across writes, and cancel just this read. Never
// follow the link or pass the challenge to a caller.
type probeDiagnostics struct {
	probeBuffer
	stop      context.CancelFunc
	next      int
	checkLine bool
}

func (d *probeDiagnostics) Write(p []byte) (int, error) {
	n, err := d.probeBuffer.Write(p)
	const visit = "# To authenticate, visit: https://login.tailscale.com/a/"
	for d.stop != nil {
		line, _, complete := bytes.Cut(d.data[d.next:], []byte{'\n'})
		if !complete {
			break
		}
		d.next += len(line) + 1
		line = bytes.TrimSuffix(line, []byte{'\r'})
		if d.checkLine && bytes.HasPrefix(line, []byte(visit)) && len(line) > len(visit) &&
			!bytes.ContainsAny(line[len(visit):], " \t\r") {
			d.stop()
			d.stop = nil
			break
		}
		d.checkLine = bytes.Equal(line, []byte("# Tailscale SSH requires an additional check."))
	}
	return n, err
}

func runProbe(ctx context.Context, stop context.CancelFunc, cmd *exec.Cmd) ([]byte, error) {
	out := probeBuffer{limit: 1 << 20}
	diag := probeDiagnostics{probeBuffer: probeBuffer{limit: 16 << 10}, stop: stop}
	cmd.Stdout, cmd.Stderr = &out, &diag
	err := cmd.Run()
	if err == nil && ctx.Err() == nil {
		if out.overflow {
			return nil, WorkerReply
		}
		return out.data, nil
	}
	if len(out.data) != 0 {
		return nil, SSHPartial
	}
	if cmd.ProcessState == nil {
		return nil, SSHClient
	}
	// A check may still be waiting for approval when the deadline fires.
	// Treat text only as a hint to stop, never as proof of authorization.
	switch {
	case bytes.Contains(diag.data, []byte("Host key verification failed")),
		bytes.Contains(diag.data, []byte("REMOTE HOST IDENTIFICATION HAS CHANGED")):
		return nil, SSHHostKey
	case bytes.Contains(diag.data, []byte("Tailscale SSH requires an additional check")):
		return nil, SSHConfirmation
	case bytes.Contains(diag.data, []byte("Permission denied (")):
		return nil, SSHAccess
	case ctx.Err() == context.DeadlineExceeded:
		return nil, probeTimeoutError{LocalDeadline}
	case ctx.Err() != nil:
		return nil, ctx.Err()
	case cmd.ProcessState.ExitCode() != 255:
		return nil, WorkerExit
	case bytes.Contains(diag.data, []byte("timed out")):
		return nil, probeTimeoutError{SSHReported}
	default:
		return nil, SSHTransport
	}
}

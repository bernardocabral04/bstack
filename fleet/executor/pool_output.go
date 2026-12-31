package executor

import (
	"errors"
	"io"
	"os"
	"os/signal"
	"reflect"
	"syscall"
)

// A diagnostic written to fd 2 after disconnect must never interrupt the
// publication of a receipt. A remote entry serves just one request. Restore
// the previous disposition when that request ends. The child gets the usual
// POSIX disposition on exec, and the other terminal signals are unchanged.
func protectPoolReceipt(remote bool) func() {
	if !remote {
		return func() {}
	}
	ch := make(chan os.Signal, 1)
	signal.Notify(ch, syscall.SIGPIPE)
	return func() { signal.Stop(ch) }
}

// A non-file Writer makes os/exec copy from a pipe instead of passing the
// SSH descriptor to the child. Discard only the disconnected stream. Do not
// hide filesystem errors, save output or buffer a transcript.
type poolOutput struct{ dst io.Writer }

func (w *poolOutput) Write(p []byte) (int, error) {
	if w.dst != nil {
		n, err := w.dst.Write(p)
		if !errors.Is(err, syscall.EPIPE) && !errors.Is(err, syscall.ECONNRESET) && !errors.Is(err, io.ErrClosedPipe) {
			return n, err
		}
		w.dst = nil
	}
	return len(p), nil
}

func drainPoolOutput(out, errOut io.Writer) (io.Writer, io.Writer) {
	stdout := &poolOutput{dst: out}
	// Preserve os/exec's serialized writes when both streams have one sink.
	if out != nil && reflect.ValueOf(out).Comparable() && out == errOut {
		return stdout, stdout
	}
	return stdout, &poolOutput{dst: errOut}
}

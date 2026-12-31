// Package store keeps one JSON document in a private SQLite file.
//
// Each call runs the embedded helper with `python3 -I -B` and the standard
// sqlite3 module. Update holds BEGIN IMMEDIATE while mutate runs, so
// concurrent processes serialise their read-modify-write cycles. The helper
// rolls back on EOF, a partial frame, a hold timeout or its own death.
// Errors are fixed values and never contain the document.
package store

import (
	"bytes"
	"context"
	_ "embed"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"time"
)

// MaxSize is the largest document accepted or returned.
const MaxSize = 16 << 20

var (
	ErrPath      = errors.New("store: path must be absolute and clean")
	ErrUnsafe    = errors.New("store: unsafe directory or file")
	ErrCorrupt   = errors.New("store: corrupt state")
	ErrVersion   = errors.New("store: state written by a newer version")
	ErrBusy      = errors.New("store: lock wait exceeded")
	ErrTimeout   = errors.New("store: transaction time limit exceeded")
	ErrInvalid   = errors.New("store: document is not a valid JSON object")
	ErrTooLarge  = errors.New("store: document exceeds 16 MiB")
	ErrUncertain = errors.New("store: commit outcome unknown")
	ErrFailed    = errors.New("store: helper failed")
)

// Limits. Tests shorten them.
var (
	lockWait  = 10 * time.Second // waiting for another writer
	holdLimit = 30 * time.Second // mutate plus the write, while holding the lock
	heldHook  func(*os.Process)  // test-only: called while the lock is held
)

//go:embed helper.py
var script string

var codes = map[int]error{
	20: ErrFailed, 21: ErrUnsafe, 22: ErrCorrupt, 23: ErrVersion, 24: ErrBusy,
	25: ErrInvalid, 26: ErrTooLarge, 27: ErrTimeout, 28: ErrFailed, 29: ErrFailed,
}

// Read returns the committed document, or nil, nil when no state exists.
// It never creates the directory or the file.
func Read(path string) ([]byte, error) {
	return ReadContext(context.Background(), path)
}

// ReadContext is like Read, but cancellation interrupts the SQLite helper.
func ReadContext(ctx context.Context, path string) ([]byte, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	exists, err := check(path, false)
	if err != nil {
		return nil, err
	}
	if !exists {
		return nil, ctx.Err()
	}
	h, err := start(ctx, "read", path)
	if err != nil {
		return nil, err
	}
	defer h.finish()
	doc, err := h.doc()
	if err != nil {
		return nil, err
	}
	if err := h.finish(); err != nil {
		return nil, err
	}
	return doc, nil
}

// Update applies mutate to the current document under a BEGIN IMMEDIATE
// transaction. mutate receives nil when no state exists. Returning an error
// rolls back and returns that error unchanged. Returning the same bytes
// writes nothing. The result must be a JSON object of at most MaxSize bytes.
func Update(path string, mutate func([]byte) ([]byte, error)) error {
	return UpdateContext(context.Background(), path, mutate)
}

// UpdateContext is like Update, but cancellation interrupts the SQLite helper.
// mutate runs synchronously and must return before UpdateContext can return.
// Once a full write has been sent, a lost commit reply can mean ErrUncertain
// even if the caller's context has expired.
func UpdateContext(ctx context.Context, path string, mutate func([]byte) ([]byte, error)) error {
	return updateContext(ctx, "update", path, mutate)
}

// UpdateExclusiveContext is like UpdateContext but uses BEGIN EXCLUSIVE.
// In rollback journal mode it waits for readers before calling mutate, so
// checks in mutate do not precede a second wait for readers at commit.
func UpdateExclusiveContext(ctx context.Context, path string, mutate func([]byte) ([]byte, error)) error {
	return updateContext(ctx, "exclusive", path, mutate)
}

func updateContext(ctx context.Context, op, path string, mutate func([]byte) ([]byte, error)) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if mutate == nil {
		return ErrFailed
	}
	if _, err := check(path, true); err != nil {
		return err
	}
	h, err := start(ctx, op, path)
	if err != nil {
		return err
	}
	defer h.finish()
	cur, err := h.doc()
	if err != nil {
		return err
	}
	if heldHook != nil {
		heldHook(h.cmd.Process)
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	next, err := mutate(cur)
	if err != nil {
		return err
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	if err := validate(next); err != nil {
		return err
	}
	if cur != nil && bytes.Equal(cur, next) {
		if _, err := h.in.Write([]byte{'A'}); err != nil {
			return h.fail(ErrFailed)
		}
		return h.finish()
	}
	frame := make([]byte, 9, 9+len(next))
	frame[0] = 'W'
	binary.BigEndian.PutUint64(frame[1:], uint64(len(next)))
	frame = append(frame, next...)
	if err := ctx.Err(); err != nil {
		return err
	}
	// A partial frame cannot commit. With a complete frame only the helper
	// can tell us whether the transaction committed.
	if n, _ := h.in.Write(frame); n != len(frame) {
		return h.fail(ErrFailed)
	}
	h.sent = true
	h.in.Close()
	var ack [1]byte
	if _, err := io.ReadFull(h.out, ack[:]); err != nil || ack[0] != 'C' {
		return h.fail(ErrUncertain)
	}
	// The acknowledgement is authoritative even if cancellation races Wait.
	return nil
}

func validate(doc []byte) error {
	if len(doc) > MaxSize {
		return ErrTooLarge
	}
	b := bytes.TrimLeft(doc, " \t\r\n")
	if len(b) == 0 || b[0] != '{' || !json.Valid(doc) {
		return ErrInvalid
	}
	return nil
}

// check verifies the private directory and any existing files. With create,
// it makes the final directory component when it is missing.
func check(path string, create bool) (bool, error) {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return false, ErrPath
	}
	dir, base := filepath.Split(path)
	dir = filepath.Clean(dir)
	if base == "" || dir == path {
		return false, ErrPath
	}
	if _, err := os.Lstat(dir); errors.Is(err, fs.ErrNotExist) {
		if !create {
			return false, nil
		}
		if real, err := filepath.EvalSymlinks(filepath.Dir(dir)); err != nil || real != filepath.Dir(dir) {
			return false, ErrUnsafe
		}
		if err := os.Mkdir(dir, 0o700); err != nil && !errors.Is(err, fs.ErrExist) {
			return false, ErrUnsafe
		}
	} else if err != nil {
		return false, ErrUnsafe
	}
	if real, err := filepath.EvalSymlinks(dir); err != nil || real != dir {
		return false, ErrUnsafe
	}
	if ok, _ := private(dir, true); !ok {
		return false, ErrUnsafe
	}
	exists, err := private(path, false)
	if err != nil {
		return false, err
	}
	for _, suffix := range []string{"-journal", "-wal", "-shm"} {
		if _, err := private(path+suffix, false); err != nil {
			return false, err
		}
	}
	return exists, nil
}

// private reports whether name exists, failing when it is not a directory or
// regular file as expected, not owned by us, or open to group or others.
func private(name string, dir bool) (bool, error) {
	fi, err := os.Lstat(name)
	if errors.Is(err, fs.ErrNotExist) {
		return false, nil
	}
	if err != nil || fi.IsDir() != dir || (!dir && !fi.Mode().IsRegular()) || !owned(fi) {
		return false, ErrUnsafe
	}
	perm := fi.Mode().Perm()
	if perm&0o077 != 0 || (dir && perm != 0o700) {
		return false, ErrUnsafe
	}
	return true, nil
}

type helper struct {
	cmd    *exec.Cmd
	parent context.Context
	ctx    context.Context
	cancel context.CancelFunc
	in     io.WriteCloser
	out    io.ReadCloser
	sent   bool
	done   bool
	err    error
}

func start(parent context.Context, op, path string) (*helper, error) {
	ctx, cancel := context.WithTimeout(parent, lockWait+holdLimit+15*time.Second)
	secs := func(d time.Duration) string { return strconv.FormatFloat(d.Seconds(), 'f', 3, 64) }
	cmd := exec.CommandContext(ctx, "python3", "-I", "-B", "-c", script, op, path, secs(lockWait), secs(holdLimit))
	cmd.WaitDelay = time.Second
	h := &helper{cmd: cmd, parent: parent, ctx: ctx, cancel: cancel}
	var err error
	if h.in, err = cmd.StdinPipe(); err == nil {
		if h.out, err = cmd.StdoutPipe(); err == nil {
			err = cmd.Start()
		}
	}
	if err != nil {
		cancel()
		if err := parent.Err(); err != nil {
			return nil, err
		}
		return nil, ErrFailed
	}
	return h, nil
}

// doc reads the N or D frame written after the helper opened its transaction.
func (h *helper) doc() ([]byte, error) {
	var head [9]byte
	if _, err := io.ReadFull(h.out, head[:1]); err != nil {
		return nil, h.fail(ErrFailed)
	}
	switch head[0] {
	case 'N':
		return nil, nil
	case 'D':
		if _, err := io.ReadFull(h.out, head[1:]); err != nil {
			return nil, h.fail(ErrFailed)
		}
		n := binary.BigEndian.Uint64(head[1:])
		if n > MaxSize {
			h.cmd.Process.Kill()
			return nil, ErrCorrupt
		}
		b := make([]byte, n)
		if _, err := io.ReadFull(h.out, b); err != nil {
			return nil, h.fail(ErrFailed)
		}
		return b, nil
	}
	h.cmd.Process.Kill()
	return nil, ErrFailed
}

// fail prefers the helper's own exit reason over the caller's fallback.
func (h *helper) fail(fallback error) error {
	if err := h.finish(); err != nil {
		return err
	}
	return fallback
}

// finish closes stdin, which rolls back any open transaction, then reaps
// the helper. It is safe to call more than once.
func (h *helper) finish() error {
	if h.done {
		return h.err
	}
	h.done = true
	h.in.Close()
	io.Copy(io.Discard, h.out)
	err := h.cmd.Wait()
	expired := errors.Is(h.ctx.Err(), context.DeadlineExceeded)
	h.cancel()
	var exit *exec.ExitError
	switch {
	case err == nil:
		if !h.sent {
			h.err = h.parent.Err()
		}
	case errors.As(err, &exit) && exit.Exited():
		code := exit.ExitCode()
		h.err = codes[code]
		// ABORTED (28) can mean send(C) failed after COMMIT. IO (29)
		// and unknown exits cannot prove rollback either.
		if h.sent && (code == 28 || code == 29 || h.err == nil) {
			h.err = ErrUncertain
		} else if h.err == nil {
			h.err = ErrFailed
		}
	case h.sent:
		// Only the caller that actually read 'C' can confirm this write.
		h.err = ErrUncertain
	case h.parent.Err() != nil:
		h.err = h.parent.Err()
	case expired:
		h.err = ErrTimeout
	default:
		h.err = ErrFailed
	}
	return h.err
}

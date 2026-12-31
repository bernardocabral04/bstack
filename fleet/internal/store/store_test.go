package store

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
)

// statePath returns a path inside a fresh, not yet created private directory.
func statePath(t *testing.T) string {
	t.Helper()
	base, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	return filepath.Join(base, "state", "fleet.db")
}

func limits(t *testing.T, wait, hold time.Duration) {
	t.Helper()
	w, h := lockWait, holdLimit
	lockWait, holdLimit = wait, hold
	t.Cleanup(func() { lockWait, holdLimit = w, h })
}

func put(t *testing.T, path, doc string) {
	t.Helper()
	if err := Update(path, func([]byte) ([]byte, error) { return []byte(doc), nil }); err != nil {
		t.Fatal(err)
	}
}

func want(t *testing.T, path, doc string) {
	t.Helper()
	got, err := Read(path)
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != doc {
		t.Fatalf("state = %q, want %q", got, doc)
	}
}

func counter(b []byte) int {
	var v struct{ N int }
	if b != nil && json.Unmarshal(b, &v) != nil {
		panic("bad counter")
	}
	return v.N
}

func increment(path string) error {
	return Update(path, func(b []byte) ([]byte, error) {
		return []byte(fmt.Sprintf(`{"n":%d}`, counter(b)+1)), nil
	})
}

// sqlExec tampers with the file through the same stdlib, outside the package.
func sqlExec(t *testing.T, path string, stmts ...string) {
	t.Helper()
	code := "import sqlite3,sys\ndb=sqlite3.connect(sys.argv[1],isolation_level=None)\nfor s in sys.argv[2:]: db.execute(s)\ndb.close()"
	if out, err := exec.Command("python3", append([]string{"-I", "-B", "-c", code, path}, stmts...)...).CombinedOutput(); err != nil {
		t.Fatalf("%v: %s", err, out)
	}
}

// child runs inside a re-executed test binary for the multi-process tests.
func child(t *testing.T, mode string, env ...string) *exec.Cmd {
	t.Helper()
	cmd := exec.Command(os.Args[0], "-test.run=^TestChild$")
	cmd.Env = append(os.Environ(), append([]string{"STORE_CHILD=" + mode}, env...)...)
	return cmd
}

func TestChild(t *testing.T) {
	path := os.Getenv("STORE_PATH")
	switch os.Getenv("STORE_CHILD") {
	case "":
		t.Skip("helper process only")
	case "increment":
		n, _ := strconv.Atoi(os.Getenv("STORE_N"))
		for range n {
			if err := increment(path); err != nil {
				fmt.Fprintln(os.Stderr, err)
				os.Exit(3)
			}
		}
	case "hold":
		Update(path, func([]byte) ([]byte, error) {
			os.WriteFile(os.Getenv("STORE_READY"), nil, 0o600)
			time.Sleep(time.Hour)
			return []byte(`{"lost":true}`), nil
		})
	}
	os.Exit(0)
}

func TestReadWithoutStateCreatesNothing(t *testing.T) {
	path := statePath(t)
	if b, err := Read(path); b != nil || err != nil {
		t.Fatal(b, err)
	}
	if _, err := os.Lstat(filepath.Dir(path)); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("Read created the directory")
	}
	if err := os.Mkdir(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if b, err := Read(path); b != nil || err != nil {
		t.Fatal(b, err)
	}
	if entries, _ := os.ReadDir(filepath.Dir(path)); len(entries) != 0 {
		t.Fatal("Read created files")
	}
}

func TestContextCancelledBeforeWrite(t *testing.T) {
	path := statePath(t)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	unexpected := func([]byte) ([]byte, error) {
		t.Fatal("mutate called after cancellation")
		return nil, nil
	}
	if b, err := ReadContext(ctx, path); b != nil || err != context.Canceled {
		t.Fatalf("read: %q, %v", b, err)
	}
	if err := UpdateContext(ctx, path, unexpected); err != context.Canceled {
		t.Fatalf("update: %v", err)
	}
	if _, err := os.Stat(filepath.Dir(path)); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("cancelled update created a directory: %v", err)
	}

	put(t, path, `{"v":1}`)
	ctx, cancel = context.WithCancel(context.Background())
	defer cancel()
	var helper *os.Process
	heldHook = func(p *os.Process) {
		helper = p
		cancel()
	}
	defer func() { heldHook = nil }()
	if err := UpdateContext(ctx, path, unexpected); err != context.Canceled {
		t.Fatalf("before mutate: %v", err)
	}
	heldHook = nil
	if helper == nil || !errors.Is(helper.Signal(syscall.Signal(0)), os.ErrProcessDone) {
		t.Fatal("helper not reaped")
	}

	ctx, cancel = context.WithCancel(context.Background())
	defer cancel()
	err := UpdateContext(ctx, path, func([]byte) ([]byte, error) {
		cancel()
		return []byte(`{"v":2}`), nil
	})
	if err != context.Canceled {
		t.Fatalf("after mutate: %v", err)
	}
	want(t, path, `{"v":1}`)
}

// holdTransaction waits until a separate SQLite process has read the state.
// Closing its stdin releases the transaction.
func holdTransaction(t *testing.T, path, begin string) func() {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	t.Cleanup(cancel)
	cmd := exec.CommandContext(ctx, "python3", "-I", "-B", "-c", `
import sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute(sys.argv[2])
db.execute("SELECT doc FROM state").fetchall()
print("1", end="", flush=True)
sys.stdin.read()
db.close()
`, path, begin)
	in, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	out, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		in.Close()
		if err := cmd.Wait(); err != nil {
			t.Error(err)
		}
	})
	var ready [1]byte
	if _, err := io.ReadFull(out, ready[:]); err != nil || ready[0] != '1' {
		t.Fatalf("%s: %v", begin, err)
	}
	return func() { in.Close() }
}

func TestContextInterruptsSQLiteLock(t *testing.T) {
	path := statePath(t)
	put(t, path, `{"v":1}`)
	release := holdTransaction(t, path, "BEGIN EXCLUSIVE")
	for _, action := range []string{"read", "update"} {
		t.Run(action, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
			defer cancel()
			start := time.Now()
			var err error
			if action == "read" {
				var doc []byte
				doc, err = ReadContext(ctx, path)
				if doc != nil {
					t.Fatal("returned a document while locked")
				}
			} else {
				err = UpdateContext(ctx, path, func([]byte) ([]byte, error) {
					t.Fatal("mutate called while locked")
					return nil, nil
				})
			}
			if elapsed := time.Since(start); err != context.DeadlineExceeded || elapsed > 3*time.Second {
				t.Fatalf("lock wait: %v after %v", err, elapsed)
			}
		})
	}
	release()
	want(t, path, `{"v":1}`)
}

func TestUpdateExclusiveContextWaitsForReader(t *testing.T) {
	path := statePath(t)
	put(t, path, `{"v":1}`)
	release := holdTransaction(t, path, "BEGIN")
	// Normal updates can still read and abort while the reader is active.
	if err := Update(path, func(b []byte) ([]byte, error) { return b, nil }); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	err := UpdateExclusiveContext(ctx, path, func([]byte) ([]byte, error) {
		t.Fatal("mutate ran before the reader released its lock")
		return nil, nil
	})
	if err != context.DeadlineExceeded {
		t.Fatalf("waiting for reader: %v", err)
	}

	// Keep the same reader active for the start of an independent update.
	releasing := make(chan struct{})
	go func() {
		time.Sleep(150 * time.Millisecond)
		close(releasing)
		release()
	}()
	ctx, cancel = context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	calls := 0
	err = UpdateExclusiveContext(ctx, path, func(b []byte) ([]byte, error) {
		select {
		case <-releasing:
		default:
			return nil, errors.New("reader still active")
		}
		calls++
		if string(b) != `{"v":1}` {
			t.Fatalf("unexpected state: %q", b)
		}
		return []byte(`{"v":2}`), nil
	})
	if err != nil || calls != 1 {
		t.Fatalf("after reader: %v, calls=%d", err, calls)
	}
	want(t, path, `{"v":2}`)
}

func TestUpdateContextCommitReply(t *testing.T) {
	type updateFunc func(context.Context, string, func([]byte) ([]byte, error)) error
	for _, test := range []struct {
		name    string
		update  updateFunc
		reply   string
		wantErr error
		expired bool
	}{
		{"missing", UpdateContext, "time.sleep(10)", ErrUncertain, true},
		{"confirmed", UpdateContext, "send(b\"C\")\n        time.sleep(10)", nil, true},
		{"aborted", UpdateContext, "os.close(1)\n        send(b\"C\")", ErrUncertain, false},
		{"io", UpdateContext, "raise OSError()", ErrUncertain, false},
		{"exclusive-aborted", UpdateExclusiveContext, "os.close(1)\n        send(b\"C\")", ErrUncertain, false},
	} {
		t.Run(test.name, func(t *testing.T) {
			path := statePath(t)
			// Delay or lose the reply in a test-only copy of the helper.
			// SQLite commits in every case.
			original := script
			defer func() { script = original }()
			script = strings.Replace(original, `send(b"C")`, test.reply, 1)
			ctx, cancel := context.WithTimeout(context.Background(), time.Second)
			defer cancel()
			err := test.update(ctx, path, func([]byte) ([]byte, error) {
				return []byte(`{"v":1}`), nil
			})
			if err != test.wantErr || (ctx.Err() == context.DeadlineExceeded) != test.expired {
				t.Fatalf("commit: %v, context: %v", err, ctx.Err())
			}
			script = original
			want(t, path, `{"v":1}`)
		})
	}
}

func TestRoundTripAndPermissions(t *testing.T) {
	path := statePath(t)
	err := Update(path, func(b []byte) ([]byte, error) {
		if b != nil {
			t.Errorf("first mutate got %q", b)
		}
		return []byte(`{"a": [1, 2]}`), nil
	})
	if err != nil {
		t.Fatal(err)
	}
	want(t, path, `{"a": [1, 2]}`)
	for name, perm := range map[string]os.FileMode{filepath.Dir(path): 0o700, path: 0o600} {
		if fi, err := os.Stat(name); err != nil || fi.Mode().Perm() != perm {
			t.Errorf("%s: %v %v", name, fi.Mode(), err)
		}
	}
	if entries, _ := os.ReadDir(filepath.Dir(path)); len(entries) != 1 {
		t.Errorf("leftover files: %v", entries)
	}
	err = Update(path, func(b []byte) ([]byte, error) {
		if string(b) != `{"a": [1, 2]}` {
			t.Errorf("mutate got %q", b)
		}
		return []byte(`{"a":3}`), nil
	})
	if err != nil {
		t.Fatal(err)
	}
	want(t, path, `{"a":3}`)
}

func TestUnchangedDocumentWritesNothing(t *testing.T) {
	path := statePath(t)
	put(t, path, `{"a":1}`)
	before, _ := os.Stat(path)
	time.Sleep(20 * time.Millisecond)
	if err := Update(path, func(b []byte) ([]byte, error) { return b, nil }); err != nil {
		t.Fatal(err)
	}
	if after, _ := os.Stat(path); !after.ModTime().Equal(before.ModTime()) {
		t.Fatal("file rewritten")
	}
}

func TestMutateErrorRollsBack(t *testing.T) {
	path := statePath(t)
	put(t, path, `{"a":1}`)
	boom := errors.New("boom")
	if err := Update(path, func([]byte) ([]byte, error) { return []byte(`{"a":2}`), boom }); err != boom {
		t.Fatal(err)
	}
	want(t, path, `{"a":1}`)
}

func TestMutatePanicRollsBack(t *testing.T) {
	path := statePath(t)
	put(t, path, `{"a":1}`)
	func() {
		defer func() { recover() }()
		Update(path, func([]byte) ([]byte, error) { panic("x") })
	}()
	limits(t, time.Second, time.Second)
	put(t, path, `{"a":2}`)
	want(t, path, `{"a":2}`)
}

func TestRejectsInvalidDocuments(t *testing.T) {
	path := statePath(t)
	put(t, path, `{"ok":true}`)
	big := `{"x":"` + strings.Repeat("a", MaxSize) + `"}`
	for doc, wantErr := range map[string]error{
		"":                 ErrInvalid,
		"null":             ErrInvalid,
		"[1]":              ErrInvalid,
		`{"secret":`:       ErrInvalid,
		`{"a":1,"a":2}`:    ErrInvalid, // duplicate keys, caught by the helper
		`{"a":NaN}`:        ErrInvalid,
		"{\"a\":\"\xff\"}": ErrInvalid,
		`{"a":1} {"b":2}`:  ErrInvalid,
		big:                ErrTooLarge,
	} {
		err := Update(path, func([]byte) ([]byte, error) { return []byte(doc), nil })
		if err != wantErr {
			t.Errorf("%.20q: %v", doc, err)
		}
		if err != nil && strings.Contains(err.Error(), "secret") {
			t.Errorf("error leaks content: %v", err)
		}
	}
	if err := Update(path, func([]byte) ([]byte, error) { return nil, nil }); err != ErrInvalid {
		t.Error(err)
	}
	want(t, path, `{"ok":true}`)
	exact := `{"x":"` + strings.Repeat("a", MaxSize-8) + `"}`
	put(t, path, exact)
	if b, err := Read(path); err != nil || len(b) != MaxSize {
		t.Fatal(len(b), err)
	}
}

// Separate processes increment one counter. Any lost write shows as a short count.
func TestConcurrentWritersLoseNothing(t *testing.T) {
	path := statePath(t)
	const goroutines, children, each = 6, 3, 5
	var wg sync.WaitGroup
	errs := make(chan error, goroutines*each+children)
	for range goroutines {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for range each {
				errs <- increment(path)
			}
		}()
	}
	for range children {
		wg.Add(1)
		go func() {
			defer wg.Done()
			out, err := child(t, "increment", "STORE_PATH="+path, "STORE_N="+strconv.Itoa(each)).CombinedOutput()
			if err != nil {
				err = fmt.Errorf("%v: %s", err, out)
			}
			errs <- err
		}()
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		if err != nil {
			t.Fatal(err)
		}
	}
	b, err := Read(path)
	if err != nil || counter(b) != (goroutines+children)*each {
		t.Fatalf("%s %v", b, err)
	}
}

func TestLockWaitIsBoundedAndReadersProceed(t *testing.T) {
	path := statePath(t)
	put(t, path, `{"v":1}`)
	limits(t, 300*time.Millisecond, 10*time.Second)
	held, release := make(chan struct{}), make(chan struct{})
	done := make(chan error)
	go func() {
		done <- Update(path, func([]byte) ([]byte, error) {
			close(held)
			<-release
			return []byte(`{"v":2}`), nil
		})
	}()
	<-held
	start := time.Now()
	if err := increment(path); err != ErrBusy {
		t.Fatalf("second writer: %v", err)
	}
	if d := time.Since(start); d > 5*time.Second {
		t.Fatalf("waited %v", d)
	}
	want(t, path, `{"v":1}`) // a held write lock does not block readers
	close(release)
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	want(t, path, `{"v":2}`)
}

func TestHoldLimitRollsBack(t *testing.T) {
	path := statePath(t)
	put(t, path, `{"v":1}`)
	limits(t, time.Second, 300*time.Millisecond)
	err := Update(path, func([]byte) ([]byte, error) {
		time.Sleep(time.Second)
		return []byte(`{"v":2}`), nil
	})
	if err != ErrTimeout {
		t.Fatal(err)
	}
	want(t, path, `{"v":1}`)
}

// The caller is killed while it holds the lock. The helper sees EOF and rolls back.
func TestCallerDeathRollsBack(t *testing.T) {
	path := statePath(t)
	put(t, path, `{"v":1}`)
	ready := filepath.Join(t.TempDir(), "ready")
	cmd := child(t, "hold", "STORE_PATH="+path, "STORE_READY="+ready)
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	for deadline := time.Now().Add(20 * time.Second); ; time.Sleep(10 * time.Millisecond) {
		if _, err := os.Stat(ready); err == nil {
			break
		}
		if time.Now().After(deadline) {
			cmd.Process.Kill()
			t.Fatal("child never held the lock")
		}
	}
	cmd.Process.Signal(syscall.SIGKILL)
	cmd.Wait()
	limits(t, 5*time.Second, 5*time.Second)
	if err := increment(path); err != nil {
		t.Fatal(err)
	}
	want(t, path, `{"n":1}`)
}

// The helper itself dies mid-transaction. Nothing is written and the lock is freed.
func TestHelperDeathRollsBack(t *testing.T) {
	path := statePath(t)
	put(t, path, `{"v":1}`)
	heldHook = func(p *os.Process) {
		p.Kill()
		time.Sleep(100 * time.Millisecond)
	}
	err := Update(path, func([]byte) ([]byte, error) { return []byte(`{"v":2}`), nil })
	heldHook = nil
	if err != ErrFailed && err != ErrUncertain {
		t.Fatal(err)
	}
	want(t, path, `{"v":1}`)
	put(t, path, `{"v":3}`)
	want(t, path, `{"v":3}`)
}

func TestRejectsCorruptionAndFutureVersions(t *testing.T) {
	for name, c := range map[string]struct {
		setup func(t *testing.T, path string)
		err   error
	}{
		"garbage": {func(t *testing.T, path string) {
			os.WriteFile(path, []byte(strings.Repeat("not sqlite ", 500)), 0o600)
		}, ErrCorrupt},
		"foreign": {func(t *testing.T, path string) {
			os.WriteFile(path, nil, 0o600)
			sqlExec(t, path, "CREATE TABLE other(x)", "INSERT INTO other VALUES (1)")
		}, ErrCorrupt},
		"digest": {func(t *testing.T, path string) {
			put(t, path, `{"v":1}`)
			sqlExec(t, path, `UPDATE state SET doc = CAST('{"v":2}' AS BLOB)`)
		}, ErrCorrupt},
		"stored invalid JSON": {func(t *testing.T, path string) {
			put(t, path, `{"v":1}`)
			// A matching digest leaves only JSON validation to catch it.
			sqlExec(t, path, "UPDATE state SET doc = CAST('[1]' AS BLOB), sha256 = '"+sha("[1]")+"'")
		}, ErrCorrupt},
		"extra table": {func(t *testing.T, path string) {
			put(t, path, `{"v":1}`)
			sqlExec(t, path, "CREATE TABLE extra(x)")
		}, ErrCorrupt},
		"truncated": {func(t *testing.T, path string) {
			put(t, path, `{"v":"`+strings.Repeat("x", 20000)+`"}`)
			os.Truncate(path, 4096)
		}, ErrCorrupt},
		"future version": {func(t *testing.T, path string) {
			put(t, path, `{"v":1}`)
			sqlExec(t, path, "PRAGMA user_version = 2")
		}, ErrVersion},
	} {
		t.Run(name, func(t *testing.T) {
			path := statePath(t)
			os.Mkdir(filepath.Dir(path), 0o700)
			c.setup(t, path)
			before, _ := os.ReadFile(path)
			if b, err := Read(path); err != c.err || b != nil {
				t.Errorf("Read: %v", err)
			}
			called := false
			if err := Update(path, func([]byte) ([]byte, error) { called = true; return []byte(`{}`), nil }); err != c.err || called {
				t.Errorf("Update: %v called=%v", err, called)
			}
			if after, _ := os.ReadFile(path); string(after) != string(before) {
				t.Error("rejected file was modified")
			}
		})
	}
}

func sha(s string) string {
	sum := sha256.Sum256([]byte(s))
	return hex.EncodeToString(sum[:])
}

func TestRejectsUnsafePaths(t *testing.T) {
	ok := func([]byte) ([]byte, error) { return []byte(`{}`), nil }
	for _, p := range []string{"", "fleet.db", "/tmp/../tmp/x/fleet.db", "/tmp/x/", "/fleet.db"} {
		if err := Update(p, ok); err != ErrPath && err != ErrUnsafe {
			t.Errorf("%q: %v", p, err)
		}
		if _, err := Read(p); err != ErrPath && err != ErrUnsafe && err != nil {
			t.Errorf("Read %q: %v", p, err)
		}
	}
	for name, setup := range map[string]func(t *testing.T, path string) string{
		"open directory": func(t *testing.T, path string) string {
			os.Mkdir(filepath.Dir(path), 0o700)
			os.Chmod(filepath.Dir(path), 0o755)
			return path
		},
		"open file": func(t *testing.T, path string) string {
			put(t, path, `{}`)
			os.Chmod(path, 0o644)
			return path
		},
		"symlinked file": func(t *testing.T, path string) string {
			put(t, path, `{}`)
			link := filepath.Join(filepath.Dir(path), "link.db")
			os.Symlink(path, link)
			return link
		},
		"symlinked directory": func(t *testing.T, path string) string {
			put(t, path, `{}`)
			link := filepath.Join(filepath.Dir(filepath.Dir(path)), "link")
			os.Symlink(filepath.Dir(path), link)
			return filepath.Join(link, filepath.Base(path))
		},
		"symlinked ancestor": func(t *testing.T, path string) string {
			put(t, path, `{}`)
			link := filepath.Join(t.TempDir(), "up")
			os.Symlink(filepath.Dir(filepath.Dir(path)), link)
			return filepath.Join(link, "state", filepath.Base(path))
		},
		"symlinked journal": func(t *testing.T, path string) string {
			put(t, path, `{}`)
			os.Symlink(filepath.Join(t.TempDir(), "elsewhere"), path+"-journal")
			return path
		},
		"directory as file": func(t *testing.T, path string) string {
			os.MkdirAll(path, 0o700)
			os.Chmod(filepath.Dir(path), 0o700)
			return path
		},
	} {
		t.Run(name, func(t *testing.T) {
			path := setup(t, statePath(t))
			if _, err := Read(path); err != ErrUnsafe {
				t.Errorf("Read: %v", err)
			}
			if err := Update(path, ok); err != ErrUnsafe {
				t.Errorf("Update: %v", err)
			}
		})
	}
}

// A writer dies after spilling uncommitted pages into the database file.
// The hot journal it leaves behind is rolled back by the next reader.
func TestHotJournalRollsBack(t *testing.T) {
	path := statePath(t)
	doc := `{"v":"` + strings.Repeat("x", 1<<20) + `"}`
	put(t, path, doc)
	code := "import os,sqlite3,sys\ndb=sqlite3.connect(sys.argv[1],isolation_level=None)\n" +
		"db.execute('PRAGMA cache_size=1')\ndb.execute('BEGIN IMMEDIATE')\n" +
		"db.execute('UPDATE state SET doc=zeroblob(2000000)')\nos._exit(9)"
	if err := exec.Command("python3", "-I", "-B", "-c", code, path).Run(); err == nil {
		t.Fatal("writer was expected to die")
	}
	if _, err := os.Lstat(path + "-journal"); err != nil {
		t.Fatalf("no hot journal: %v", err)
	}
	want(t, path, doc)
	if _, err := os.Lstat(path + "-journal"); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("journal not cleared")
	}
}

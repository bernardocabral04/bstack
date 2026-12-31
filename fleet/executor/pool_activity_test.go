//go:build unix

package executor

import (
	"errors"
	"io"
	"os"
	"path/filepath"
	"testing"
)

func TestPoolActivityExclusion(t *testing.T) {
	e, req := receiptExecutor(t, false)
	for _, name := range []string{".lock", ".rollout.lock"} {
		t.Run(name, func(t *testing.T) {
			path := filepath.Join(e.home, ".local/opt/fleet", name)
			write(t, path, "")
			f, err := os.Open(path)
			if err != nil {
				t.Fatal(err)
			}
			defer f.Close()
			if err := tryLock(f); err != nil {
				t.Fatal(err)
			}
			if code := e.RunInPool(req, nil, io.Discard, io.Discard); code != 3 {
				t.Fatalf("receiver ran under installer lock: %d", code)
			}
			if r, err := e.ReadPoolReceipt(req.ReceiptQuery()); err != nil || r.State != "missing" {
				t.Fatal(r, err)
			}
			if err := unlock(f); err != nil {
				t.Fatal(err)
			}
			first, err := LockPoolActivity(e.home)
			if err != nil {
				t.Fatal(err)
			}
			defer first()
			second, err := LockPoolActivity(e.home)
			if err != nil {
				t.Fatal(err)
			}
			defer second()
			first()
			if err := tryLock(f); !errors.Is(err, errBusy) {
				t.Fatalf("installer acquired exclusive lock during second request: %v", err)
			}
			second()
			if err := tryLock(f); err != nil {
				t.Fatalf("installer still blocked: %v", err)
			}
		})
	}
}

func TestPoolActivityRejectsChangedLocks(t *testing.T) {
	for _, kind := range []string{"symlink", "hardlink", "public", "parent"} {
		t.Run(kind, func(t *testing.T) {
			home := dir(t)
			prefix := filepath.Join(home, ".local/opt/fleet")
			lock := filepath.Join(prefix, ".lock")
			other := filepath.Join(home, "other")
			write(t, other, "unchanged")
			if err := os.MkdirAll(prefix, 0700); err != nil {
				t.Fatal(err)
			}
			var err error
			switch kind {
			case "symlink":
				err = os.Symlink(other, lock)
			case "hardlink":
				err = os.Link(other, lock)
			case "public":
				write(t, lock, "")
				err = os.Chmod(lock, 0644)
			case "parent":
				err = os.Chmod(prefix, 0777)
			}
			if err != nil {
				t.Fatal(err)
			}
			if release, err := LockPoolActivity(home); err == nil {
				release()
				t.Fatal("admitted unsafe installation lock")
			}
			if b, err := os.ReadFile(other); err != nil || string(b) != "unchanged" {
				t.Fatal(err)
			}
		})
	}
}

func TestPoolActivityRejectsInactiveClient(t *testing.T) {
	home := dir(t)
	prefix := filepath.Join(home, ".local/opt/fleet")
	exe := filepath.Join(prefix, "versions/v1/bin/fleet")
	write(t, exe, "one")
	write(t, filepath.Join(prefix, "versions/v2/bin/fleet"), "two")
	launched, err := os.Stat(exe)
	if err != nil {
		t.Fatal(err)
	}
	alias := filepath.Join(home, ".local/bin/fleet")
	if err := os.Mkdir(filepath.Dir(alias), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(prefix, "current/bin/fleet"), alias); err != nil {
		t.Fatal(err)
	}
	for _, version := range []string{"v1", "v2"} {
		current := filepath.Join(prefix, "current")
		if err := os.Symlink(filepath.Join("versions", version), current); err != nil {
			t.Fatal(err)
		}
		for _, path := range []string{exe, alias, filepath.Join(current, "bin/fleet")} {
			if activePoolExecutable(home, path, launched) != (version == "v1") {
				t.Fatal(version, path)
			}
		}
		if err := os.Remove(current); err != nil {
			t.Fatal(err)
		}
	}
	if activePoolExecutable(home, exe, launched) || activePoolExecutable(home, alias, launched) {
		t.Fatal("uninstalled client can reserve an ID")
	}
}

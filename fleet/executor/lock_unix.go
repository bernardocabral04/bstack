//go:build unix

package executor

import (
	"errors"
	"os"
	"syscall"
)

var errBusy = errors.New("ocupado")

// tryLock takes an exclusive, non-blocking flock, as fcntl.flock in Agent Home.
// Both executors use the same files, so they share the slots.
func tryLock(f *os.File) error {
	return tryFlock(f, syscall.LOCK_EX)
}

func trySharedLock(f *os.File) error {
	return tryFlock(f, syscall.LOCK_SH)
}

func tryFlock(f *os.File, kind int) error {
	err := syscall.Flock(int(f.Fd()), kind|syscall.LOCK_NB)
	if errors.Is(err, syscall.EWOULDBLOCK) {
		return errBusy
	}
	return err
}

func unlock(f *os.File) error { return syscall.Flock(int(f.Fd()), syscall.LOCK_UN) }

func execve(path string, argv, env []string) error { return syscall.Exec(path, argv, env) }

func signalCode(state *os.ProcessState) (int, bool) {
	if ws, ok := state.Sys().(syscall.WaitStatus); ok && ws.Signaled() {
		return 128 + int(ws.Signal()), true
	}
	return 0, false
}

func inode(info os.FileInfo) uint64 {
	if st, ok := info.Sys().(*syscall.Stat_t); ok {
		return uint64(st.Ino)
	}
	return 0
}

const poolReadFlags = syscall.O_NOFOLLOW | syscall.O_NONBLOCK

func poolOwned(info os.FileInfo) bool {
	st, ok := info.Sys().(*syscall.Stat_t)
	return ok && st.Uid == uint32(os.Getuid()) && (info.IsDir() || st.Nlink == 1)
}

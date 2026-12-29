//go:build darwin || linux || freebsd || openbsd || netbsd || dragonfly

package transport

import (
	"io/fs"
	"os"
	"syscall"
	"time"
)

const noFollow = syscall.O_NOFOLLOW

func owned(fi fs.FileInfo) bool {
	st, ok := fi.Sys().(*syscall.Stat_t)
	return ok && int(st.Uid) == os.Geteuid()
}

// lock takes an exclusive advisory lock on path, waiting up to wait. The
// kernel releases it when the process dies, so a crash leaves no stale holder.
func lock(path string, wait time.Duration) (func(), error) {
	f, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return nil, ErrUnsafe
	}
	if fi, err := f.Stat(); err != nil || !fi.Mode().IsRegular() || !owned(fi) || fi.Mode().Perm()&0o077 != 0 {
		f.Close()
		return nil, ErrUnsafe
	}
	deadline := time.Now().Add(wait)
	for {
		if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err == nil {
			break
		}
		if time.Now().After(deadline) {
			f.Close()
			return nil, ErrBusy
		}
		time.Sleep(25 * time.Millisecond)
	}
	return func() {
		syscall.Flock(int(f.Fd()), syscall.LOCK_UN)
		f.Close()
	}, nil
}

package monitoring

import (
	"bytes"
	"errors"
	"io"
	"os"
	"path/filepath"
	"syscall"
)

const (
	liveName   = "live.json"
	beforeName = "live.rollback.before.json"
	firstName  = "live.rollback.first.json"
)

type rollbackInput struct {
	info os.FileInfo
	raw  []byte
	st   state
}

type rollbackFiles struct {
	dir                 string
	lock                os.FileInfo
	live, before, first rollbackInput
}

func rollbackDir() (string, error) {
	home, err := os.UserHomeDir()
	if err != nil || !filepath.IsAbs(home) || filepath.Clean(home) != home {
		return "", errState
	}
	dir := filepath.Join(home, ".local", "state", "fleet", "monitor")
	if real, err := filepath.EvalSymlinks(dir); err != nil || real != dir {
		return "", errState
	}
	for path := dir; ; path = filepath.Dir(path) {
		fi, err := os.Lstat(path)
		if err != nil || !fi.IsDir() || fi.Mode().Perm()&0o022 != 0 || path == dir && !private(fi) {
			return "", errState
		}
		if st, ok := fi.Sys().(*syscall.Stat_t); !ok || st.Uid != uint32(os.Getuid()) {
			return "", errState
		}
		if path == home {
			return dir, nil
		}
	}
}

func rollbackFile(info os.FileInfo) bool {
	if info == nil || !info.Mode().IsRegular() || !private(info) || info.Size() > maxState {
		return false
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	return ok && st.Nlink == 1
}

// Only operate on existing files created by the monitor in its private
// directory. Never create a live state, a lock or a directory on a bad path.
func openRollbackFile(path string) (*os.File, os.FileInfo, error) {
	info, err := os.Lstat(path)
	if err != nil || !rollbackFile(info) {
		return nil, nil, errState
	}
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, nil, errState
	}
	current, err := f.Stat()
	if err != nil || !rollbackFile(current) || !os.SameFile(info, current) {
		f.Close()
		return nil, nil, errState
	}
	return f, current, nil
}

func readRollback(path string) (rollbackInput, error) {
	f, info, err := openRollbackFile(path)
	if err != nil {
		return rollbackInput{}, err
	}
	defer f.Close()
	b, err := io.ReadAll(io.LimitReader(f, maxState+1))
	if err != nil || int64(len(b)) != info.Size() {
		return rollbackInput{}, errState
	}
	st, err := decodeState(b)
	if err != nil {
		return rollbackInput{}, errState
	}
	return rollbackInput{info, b, st}, nil
}

func openRollback(capture string) (*rollbackFiles, func(), error) {
	dir, err := rollbackDir()
	if err != nil {
		return nil, nil, err
	}
	lock, info, err := openRollbackFile(filepath.Join(dir, liveName+".lock"))
	if err != nil {
		return nil, nil, err
	}
	if err := syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		lock.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, nil, errBusy
		}
		return nil, nil, errState
	}
	files := &rollbackFiles{dir: dir, lock: info}
	files.live, err = readRollback(filepath.Join(dir, liveName))
	if err == nil && capture != "before" {
		files.before, err = readRollback(filepath.Join(dir, beforeName))
	}
	if err == nil && capture == "" {
		files.first, err = readRollback(filepath.Join(dir, firstName))
	}
	if err == nil && capture == "before" {
		if _, e := os.Lstat(filepath.Join(dir, firstName)); !errors.Is(e, os.ErrNotExist) {
			err = errExists
		}
	}
	if err != nil {
		lock.Close()
		return nil, nil, err
	}
	return files, func() { lock.Close() }, nil
}

func (f *rollbackFiles) unchanged() bool {
	dir, err := rollbackDir()
	if err != nil || dir != f.dir {
		return false
	}
	info, err := os.Lstat(filepath.Join(dir, liveName+".lock"))
	if err != nil || !rollbackFile(info) || !os.SameFile(info, f.lock) {
		return false
	}
	for name, input := range map[string]rollbackInput{liveName: f.live, beforeName: f.before, firstName: f.first} {
		if input.info == nil {
			continue
		}
		now, err := readRollback(filepath.Join(dir, name))
		if err != nil || !os.SameFile(now.info, input.info) || now.info.Mode() != input.info.Mode() ||
			!now.info.ModTime().Equal(input.info.ModTime()) || !bytes.Equal(now.raw, input.raw) {
			return false
		}
	}
	return true
}

func (f *rollbackFiles) commit(capture string, data []byte) error {
	tmp, err := os.CreateTemp(f.dir, ".rollback-*")
	if err != nil {
		return errSave
	}
	tempInfo, err := tmp.Stat()
	if err != nil {
		tmp.Close()
		return errSave
	}
	sameTemp := func() bool {
		fi, err := os.Lstat(tmp.Name())
		return err == nil && os.SameFile(fi, tempInfo)
	}
	defer func() {
		if sameTemp() {
			os.Remove(tmp.Name())
		}
	}()
	if _, err = tmp.Write(data); err == nil {
		err = tmp.Sync()
	}
	if cerr := tmp.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		return errSave
	}
	if !f.unchanged() || !sameTemp() {
		return errChanged
	}
	if capture == "" {
		err = os.Rename(tmp.Name(), filepath.Join(f.dir, liveName))
	} else {
		name := beforeName
		if capture == "first" {
			name = firstName
		}
		// Publish only if the name is still vacant. A plain rename would
		// silently replace an older or concurrently created snapshot.
		err = os.Link(tmp.Name(), filepath.Join(f.dir, name))
		if errors.Is(err, os.ErrExist) {
			return errExists
		}
		if err == nil && (!sameTemp() || os.Remove(tmp.Name()) != nil) {
			return errPublish
		}
	}
	if err != nil {
		return errSave
	}
	dir, err := os.Open(f.dir)
	if err != nil {
		return errPublish
	}
	defer dir.Close()
	if dir.Sync() != nil {
		return errPublish
	}
	return nil
}

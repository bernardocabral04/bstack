// Package transport sends one authorised request to one destination, records
// durable receipts, revokes it and recovers through a pre-configured reserve.
//
// The package never resends a request. A claim is written before the only
// submit call. Any loss or ambiguity leaves the record uncertain until the
// reserve proves what happened, or quarantines it.
package transport

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"time"
)

var (
	ErrInput    = errors.New("invalid input")
	ErrUnsafe   = errors.New("transport home insecure")
	ErrMissing  = errors.New("transport home missing")
	ErrBusy     = errors.New("transport busy")
	ErrNotFound = errors.New("operation not found")
)

var (
	nameRe   = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,62}$`)
	idRe     = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`)
	opRe     = regexp.MustCompile(`^[a-f0-9]{32}$`)
	digestRe = regexp.MustCompile(`^[a-f0-9]{64}$`)
)

// ValidName reports whether s is an acceptable destination name.
func ValidName(s string) bool { return nameRe.MatchString(s) }

// ValidID reports whether s is an acceptable request or grant identifier.
func ValidID(s string) bool { return idRe.MatchString(s) }

// Home is the private operator folder. Policy and endpoints are written by
// the operator only; Fleet writes ops/ and the lock.
type Home struct {
	Dir string
	Now func() time.Time
}

// DefaultDir resolves FLEET_TRANSPORT_HOME or ~/.config/fleet/transport.
func DefaultDir() (string, error) {
	if d := os.Getenv("FLEET_TRANSPORT_HOME"); d != "" {
		if !filepath.IsAbs(d) {
			return "", ErrUnsafe
		}
		return filepath.Clean(d), nil
	}
	h, err := os.UserHomeDir()
	if err != nil {
		return "", ErrMissing
	}
	return filepath.Join(h, ".config", "fleet", "transport"), nil
}

func (h Home) now() time.Time {
	if h.Now != nil {
		return h.Now().UTC()
	}
	return time.Now().UTC()
}

func privateDir(dir string) error {
	fi, err := os.Lstat(dir)
	if errors.Is(err, fs.ErrNotExist) {
		return ErrMissing
	}
	if err != nil || !fi.IsDir() || fi.Mode()&fs.ModeSymlink != 0 || !owned(fi) || fi.Mode().Perm()&0o077 != 0 {
		return ErrUnsafe
	}
	return nil
}

// check validates the home folder: absolute, resolved, private, owned and
// outside any Git working tree.
func (h Home) check() error {
	if !filepath.IsAbs(h.Dir) {
		return ErrUnsafe
	}
	if err := privateDir(h.Dir); err != nil {
		return err
	}
	if r, err := filepath.EvalSymlinks(h.Dir); err != nil || r != filepath.Clean(h.Dir) {
		return ErrUnsafe
	}
	for d := h.Dir; ; d = filepath.Dir(d) {
		if _, err := os.Lstat(filepath.Join(d, ".git")); err == nil {
			return ErrUnsafe
		}
		if d == filepath.Dir(d) {
			return nil
		}
	}
}

// readPrivate reads an operator file that must be regular, owned and private.
func readPrivate(path string) ([]byte, error) {
	fi, err := os.Lstat(path)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, ErrMissing
	}
	if err != nil || !fi.Mode().IsRegular() || !owned(fi) || fi.Mode().Perm()&0o077 != 0 || fi.Size() > 1<<20 {
		return nil, ErrUnsafe
	}
	f, err := os.OpenFile(path, os.O_RDONLY|noFollow, 0)
	if err != nil {
		return nil, ErrUnsafe
	}
	defer f.Close()
	return io.ReadAll(io.LimitReader(f, 1<<20))
}

func (h Home) ops() (string, error) {
	d := filepath.Join(h.Dir, "ops")
	if err := os.Mkdir(d, 0o700); err != nil && !errors.Is(err, fs.ErrExist) {
		return "", ErrUnsafe
	}
	return d, privateDir(d)
}

func syncDir(dir string) error {
	f, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer f.Close()
	return f.Sync()
}

// writeAtomic replaces path durably. With exclusive, an existing file is an
// error and is never overwritten: this is the single-send claim.
func writeAtomic(path string, data []byte, exclusive bool) error {
	dir := filepath.Dir(path)
	tmp, err := os.CreateTemp(dir, ".tmp-*")
	if err != nil {
		return err
	}
	name := tmp.Name()
	defer os.Remove(name)
	if _, err = tmp.Write(data); err == nil {
		err = tmp.Sync()
	}
	if cerr := tmp.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		return err
	}
	if exclusive {
		if err = os.Link(name, path); err != nil {
			return err
		}
	} else if err = os.Rename(name, path); err != nil {
		return err
	}
	return syncDir(dir)
}

func newOperation() (string, error) {
	b := make([]byte, 16)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	return hex.EncodeToString(b), nil
}

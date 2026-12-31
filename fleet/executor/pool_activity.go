package executor

import (
	"errors"
	"os"
	"path/filepath"
)

var errPoolActivity = errors.New("Instalação do Fleet em curso ou não confirmada. Pedido recusado.")

// On macOS os.Executable may name the launcher or current/bin/fleet. Capture
// its identity before a capacity wait can outlive a change of active release.
var launchedPoolFile = func() os.FileInfo {
	path, err := os.Executable()
	if err != nil {
		return nil
	}
	st, _ := os.Stat(path)
	return st
}()

// LockPoolActivity excludes both the standalone installer and the whole
// rollout, including nested legacy tools. Readers can run concurrently.
// Close-on-exec keeps the installation locks out of the workload.
func LockPoolActivity(home string) (func(), error) {
	if real, err := filepath.EvalSymlinks(home); err != nil || real != home || !filepath.IsAbs(home) {
		return nil, errPoolActivity
	}
	dir := home
	for _, name := range []string{"", ".local", "opt", "fleet"} {
		if name != "" {
			dir = filepath.Join(dir, name)
			if err := os.Mkdir(dir, 0700); err != nil && !os.IsExist(err) {
				return nil, errPoolActivity
			}
		}
		st, err := os.Lstat(dir)
		if err != nil || !st.IsDir() || !poolOwned(st) || st.Mode().Perm()&0022 != 0 {
			return nil, errPoolActivity
		}
	}
	var held []*os.File
	release := func() {
		for _, f := range held {
			f.Close()
		}
	}
	for _, name := range []string{".rollout.lock", ".lock"} {
		path := filepath.Join(dir, name)
		f, err := os.OpenFile(path, os.O_RDONLY|os.O_CREATE|poolReadFlags, 0600)
		if err != nil {
			release()
			return nil, errPoolActivity
		}
		held = append(held, f)
		info, err := f.Stat()
		if err != nil || !info.Mode().IsRegular() || !poolOwned(info) || info.Mode().Perm() != 0600 || trySharedLock(f) != nil {
			release()
			return nil, errPoolActivity
		}
		current, err := os.Lstat(path)
		if err != nil || !os.SameFile(info, current) {
			release()
			return nil, errPoolActivity
		}
	}
	// A client may have been waiting for capacity while current changed.
	// Never let an inactive installed binary create the first receipt.
	exe, err := os.Executable()
	if err != nil || !activePoolExecutable(home, exe, launchedPoolFile) {
		release()
		return nil, errPoolActivity
	}
	return release, nil
}

func activePoolExecutable(home, exe string, launched os.FileInfo) bool {
	exe, err := filepath.EvalSymlinks(exe)
	if err != nil || launched == nil {
		return false
	}
	got, err := os.Stat(exe)
	if err != nil || !os.SameFile(got, launched) {
		return false
	}
	version := filepath.Dir(filepath.Dir(exe))
	versions := filepath.Dir(version)
	relative, err := filepath.Rel(home, versions)
	if filepath.Base(versions) != "versions" || err != nil || !filepath.IsLocal(relative) {
		return true // development binary or isolated HOME
	}
	active := filepath.Join(filepath.Dir(versions), "current", "bin", "fleet")
	want, err := os.Stat(active)
	return err == nil && os.SameFile(want, got)
}

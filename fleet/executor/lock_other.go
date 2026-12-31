//go:build !unix

package executor

import (
	"errors"
	"os"
)

var errBusy = errors.New("ocupado")

var errUnsupported = errors.New("executor nativo suportado apenas em macOS e Linux")

func tryLock(*os.File) error                  { return errUnsupported }
func trySharedLock(*os.File) error            { return errUnsupported }
func unlock(*os.File) error                   { return errUnsupported }
func execve(string, []string, []string) error { return errUnsupported }
func signalCode(*os.ProcessState) (int, bool) { return 0, false }

func inode(os.FileInfo) uint64 { return 0 }

const poolReadFlags = 0

func poolOwned(os.FileInfo) bool { return false }

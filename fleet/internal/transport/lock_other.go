//go:build !(darwin || linux || freebsd || openbsd || netbsd || dragonfly)

package transport

import (
	"io/fs"
	"time"
)

const noFollow = 0

func owned(fs.FileInfo) bool { return false }

func lock(string, time.Duration) (func(), error) { return nil, ErrUnsafe }

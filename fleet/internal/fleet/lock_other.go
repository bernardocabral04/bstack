//go:build !(darwin || linux || freebsd || openbsd || netbsd || dragonfly)

package fleet

import "io/fs"

// Ownership and locking cannot be verified here, so the native inventory is refused.
func ownedByMe(fs.FileInfo) bool { return false }

func lockFile(string) (func(), error) { return nil, errNativeUnsafe }

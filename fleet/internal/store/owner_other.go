//go:build !unix

package store

import "io/fs"

// Ownership cannot be verified here, so every path is refused.
func owned(fs.FileInfo) bool { return false }

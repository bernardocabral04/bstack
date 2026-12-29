// Package profile loads, validates and resolves declarative Fleet profiles.
//
// A profile file is a proposal: resolving it grants no trust and produces no
// effect. Loading is strict. Unknown or duplicated keys, wrong types, anchors,
// aliases, explicit tags, secret-like fields, missing parents and inheritance
// cycles are rejected before any profile is returned. Every profile in the
// file is resolved, so a broken sibling also rejects the requested one.
package profile

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"unicode/utf8"

	"fleet/examples"
)

// EmbeddedSource names the embedded example in errors.
const EmbeddedSource = "embedded:examples/fleet.yaml"

// MaxFileSize bounds the profile file read from disk.
const MaxFileSize = 256 << 10

// Profile is a fully resolved profile. Empty strings mean "not declared".
type Profile struct {
	Name          string            `json:"name"`
	Digest        string            `json:"digest"`
	OS            string            `json:"os"`
	Tools         map[string]string `json:"tools"`
	Agents        map[string]string `json:"agents"`
	AgentHomeSync bool              `json:"agentHomeSync"`
	Revision      string            `json:"revision"`
	Transport     string            `json:"transport"`
	Server        string            `json:"server"`
	Desktop       string            `json:"desktop"`
	Peers         string            `json:"peers"`
	Scope         string            `json:"scope"`
	CPA           string            `json:"cpa"`
	AutoRecover   bool              `json:"autoRecover"`
	Replace       bool              `json:"replace"`
}

// Error kinds. Every *Error also matches ErrInvalid with errors.Is.
var (
	ErrInvalid      = errors.New("invalid profile file")
	ErrSyntax       = errors.New("yaml syntax")
	ErrUnsafe       = errors.New("unsafe input")
	ErrSecret       = errors.New("secret field")
	ErrUnknownField = errors.New("unknown field")
	ErrDuplicate    = errors.New("duplicate key")
	ErrType         = errors.New("wrong type")
	ErrValue        = errors.New("invalid value")
	ErrMissing      = errors.New("missing field")
	ErrVersion      = errors.New("unsupported version")
	ErrNotFound     = errors.New("profile not found")
	ErrCycle        = errors.New("inheritance cycle")
)

// Error describes why a profile file was rejected. It never contains values
// from the file other than validated names.
type Error struct {
	Source string
	Line   int
	Path   string
	Kind   error
	Detail string
}

func (e *Error) Error() string {
	loc := e.Source
	if e.Line > 0 {
		loc = fmt.Sprintf("%s:%d", loc, e.Line)
	}
	msg := e.Kind.Error()
	if e.Path != "" {
		msg = e.Path + ": " + msg
	}
	if e.Detail != "" {
		msg += ": " + e.Detail
	}
	return loc + ": " + msg
}

// Unwrap exposes both the specific kind and ErrInvalid.
func (e *Error) Unwrap() []error { return []error{e.Kind, ErrInvalid} }

// Load reads the profile file at path, or the embedded example when path is
// empty, and returns the profile called name, or defaultProfile when name is
// empty.
func Load(path, name string) (Profile, error) {
	data, source := examples.FleetYAML(), EmbeddedSource
	if path != "" {
		var err error
		if data, err = readFile(path); err != nil {
			return Profile{}, err
		}
		source = path
	}
	return load(data, source, name)
}

func readFile(path string) ([]byte, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return nil, err
	}
	switch {
	case !info.Mode().IsRegular():
		return nil, &Error{Source: path, Kind: ErrUnsafe, Detail: "not a regular file"}
	case info.Mode().Perm()&0o002 != 0:
		return nil, &Error{Source: path, Kind: ErrUnsafe, Detail: "file is writable by any user"}
	case info.Size() > MaxFileSize:
		return nil, &Error{Source: path, Kind: ErrUnsafe, Detail: fmt.Sprintf("file exceeds %d bytes", MaxFileSize)}
	}
	data, err := io.ReadAll(io.LimitReader(f, MaxFileSize+1))
	if err != nil {
		return nil, err
	}
	if len(data) > MaxFileSize {
		return nil, &Error{Source: path, Kind: ErrUnsafe, Detail: fmt.Sprintf("file exceeds %d bytes", MaxFileSize)}
	}
	return data, nil
}

func load(data []byte, source, name string) (Profile, error) {
	if len(data) > MaxFileSize {
		return Profile{}, &Error{Source: source, Kind: ErrUnsafe, Detail: fmt.Sprintf("file exceeds %d bytes", MaxFileSize)}
	}
	if !utf8.Valid(data) {
		return Profile{}, &Error{Source: source, Kind: ErrUnsafe, Detail: "file is not valid UTF-8"}
	}
	doc, err := parse(data, source)
	if err != nil {
		return Profile{}, err
	}
	all, err := doc.resolveAll()
	if err != nil {
		return Profile{}, err
	}
	if name == "" {
		name = doc.defaultProfile
	}
	p, ok := all[name]
	if !ok {
		detail := "requested profile is not defined"
		if validName(name) {
			detail = fmt.Sprintf("%q is not defined", name)
		}
		return Profile{}, &Error{Source: source, Path: "profiles", Kind: ErrNotFound, Detail: detail}
	}
	return p, nil
}

func digest(p Profile) string {
	p.Digest = ""
	b, err := json.Marshal(p)
	if err != nil {
		panic(err) // Profile only holds strings, bools and string maps.
	}
	sum := sha256.Sum256(b)
	return "sha256:" + hex.EncodeToString(sum[:])
}

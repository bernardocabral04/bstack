package executor

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"fleet/internal/jsoncheck"
)

var (
	// ErrPoolReceiptTransport only covers a failed SSH read with no
	// reply. Never use it to retry a dispatch or ignore malformed data.
	ErrPoolReceiptTransport = errors.New("Ligação interrompida durante a leitura do recibo.")
	poolRequestID           = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}$`)
	poolIntent              = regexp.MustCompile(`^[0-9a-f]{64}$`)
	errPoolReceipt          = errors.New("Não foi possível confirmar o recibo do pedido.")
)

const poolReceiptLimit = 8192

func ValidPoolRequestID(id string) bool { return poolRequestID.MatchString(id) }

// PoolReceiptQuery deliberately excludes command arguments, checkout and I/O.
// An ID has a single owner on each destination, across pools and origins.
type PoolReceiptQuery struct {
	RequestID    string `json:"requestId"`
	Source       string `json:"source"`
	Target       string `json:"target"`
	Environment  string `json:"environment"`
	Pool         string `json:"pool"`
	IntentSHA256 string `json:"intentSha256"`
	Direct       bool   `json:"direct,omitempty"`
}

func (req PoolRequest) ReceiptQuery() PoolReceiptQuery {
	b, err := json.Marshal(req)
	if err != nil || len(b) > PoolRequestLimit {
		return PoolReceiptQuery{}
	}
	for _, a := range req.Args {
		if !utf8.ValidString(a) {
			return PoolReceiptQuery{}
		}
	}
	return PoolReceiptQuery{RequestID: req.RequestID, Source: req.Source, Target: req.Target, Environment: req.Environment,
		Pool: req.Pool, Direct: req.Direct, IntentSHA256: fmt.Sprintf("%x", sha256.Sum256(b))}
}

func (q PoolReceiptQuery) Valid() bool {
	return ValidPoolRequestID(q.RequestID) && poolIntent.MatchString(q.IntentSHA256) &&
		machineName.MatchString(q.Source) && machineName.MatchString(q.Target) && len(q.Source) <= 256 && len(q.Target) <= 256 &&
		q.Environment != "" && len(q.Environment) <= 256 && utf8.ValidString(q.Environment) &&
		strings.TrimSpace(q.Environment) == q.Environment && strings.IndexFunc(q.Environment, unicode.IsControl) == -1 &&
		(q.Direct && q.Pool == "" || !q.Direct && q.Pool != "cloud" && len(q.Pool) <= 64 && machineName.MatchString(q.Pool))
}

// A completed receipt proves the observed process status only. A missing
// receipt cannot disprove an earlier dispatch to an unavailable machine.
type PoolReceipt struct {
	Version int `json:"version"`
	PoolReceiptQuery
	State      string     `json:"state"`
	ExitCode   *int       `json:"exitCode,omitempty"`
	ReservedAt time.Time  `json:"reservedAt"`
	FinishedAt *time.Time `json:"finishedAt,omitempty"`
}

func (r PoolReceipt) Valid() bool {
	if r.Version != 1 || !r.PoolReceiptQuery.Valid() {
		return false
	}
	switch r.State {
	case "missing", "uncertain":
		return (r.State == "missing") == r.ReservedAt.IsZero() && r.FinishedAt == nil && r.ExitCode == nil
	case "refused", "completed":
		return !r.ReservedAt.IsZero() && r.FinishedAt != nil && !r.FinishedAt.IsZero() && !r.FinishedAt.Before(r.ReservedAt) &&
			r.ExitCode != nil && *r.ExitCode >= 0 && *r.ExitCode <= 255 && (r.State != "refused" || *r.ExitCode != 0)
	}
	return false
}

func (e *Executor) receiptTarget(q PoolReceiptQuery) bool {
	_, ok := e.inv.Machines[q.Source]
	return q.Valid() && ok && e.inv.Local == q.Target && q.Environment == e.inv.Machines[q.Target].Environment
}

func (e *Executor) receiptDir(id string, create bool) (string, error) {
	dir := e.home
	if actual, err := filepath.EvalSymlinks(dir); err != nil || actual != dir || !ValidPoolRequestID(id) {
		return "", errPoolReceipt
	}
	if st, err := os.Lstat(dir); err != nil || !st.IsDir() || !poolOwned(st) || st.Mode().Perm()&0022 != 0 {
		return "", errPoolReceipt
	}
	hash := fmt.Sprintf("%x", sha256.Sum256([]byte(id)))
	for _, name := range []string{".local", "state", "fleet", "pool-receipts", hash} {
		dir = filepath.Join(dir, name)
		if create {
			// The directory itself is the durable exclusion marker. A crash
			// before publishing claim.json must not make the ID reusable.
			if err := os.Mkdir(dir, 0700); err != nil && (name == hash || !os.IsExist(err)) {
				return "", err
			}
		}
		st, err := os.Lstat(dir)
		if err != nil {
			return "", err
		}
		if !st.IsDir() || !poolOwned(st) || st.Mode().Perm()&0022 != 0 ||
			((name == hash || name == "pool-receipts") && st.Mode().Perm() != 0700) {
			return "", errPoolReceipt
		}
	}
	return dir, nil
}

func syncPoolDir(path string) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	return errors.Join(f.Sync(), f.Close())
}

func writePoolReceipt(path string, r PoolReceipt) error {
	if !r.Valid() {
		return errPoolReceipt
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	if err = json.NewEncoder(f).Encode(r); err == nil {
		err = f.Sync()
	}
	if err = errors.Join(err, f.Close()); err != nil {
		return err
	}
	return syncPoolDir(filepath.Dir(path))
}

func (e *Executor) reservePoolReceipt(q PoolReceiptQuery) (PoolReceipt, error) {
	if !e.receiptTarget(q) {
		return PoolReceipt{}, errPoolReceipt
	}
	path, err := e.receiptDir(q.RequestID, true)
	if err != nil {
		return PoolReceipt{}, err
	}
	r := PoolReceipt{Version: 1, PoolReceiptQuery: q, State: "uncertain", ReservedAt: e.now().UTC()}
	if err := writePoolReceipt(filepath.Join(path, "claim.json"), r); err != nil {
		return PoolReceipt{}, err
	}
	// Sync all parents even on a concurrent first use. A second reservation
	// may have observed a directory before its creator had time to sync it.
	for d := filepath.Dir(path); ; d = filepath.Dir(d) {
		if err := syncPoolDir(d); err != nil {
			return PoolReceipt{}, err
		}
		if d == e.home {
			break
		}
	}
	return r, nil
}

func (e *Executor) finishPoolReceipt(claim PoolReceipt, state string, code int) error {
	cur, err := e.ReadPoolReceipt(claim.PoolReceiptQuery)
	if err != nil || cur.State != "uncertain" || claim.State != "uncertain" || !claim.Valid() || !cur.ReservedAt.Equal(claim.ReservedAt) {
		return errPoolReceipt
	}
	dir, err := e.receiptDir(claim.RequestID, false)
	if err != nil {
		return err
	}
	now := e.now().UTC()
	claim.State, claim.ExitCode, claim.FinishedAt = state, &code, &now
	return writePoolReceipt(filepath.Join(dir, "done.json"), claim)
}

func decodePoolReceipt(b []byte, q PoolReceiptQuery) (PoolReceipt, error) {
	var r PoolReceipt
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.DisallowUnknownFields()
	if len(b) > poolReceiptLimit || !jsoncheck.Unique(b) || dec.Decode(&r) != nil || dec.Decode(new(any)) != io.EOF ||
		!r.Valid() || r.PoolReceiptQuery != q {
		return PoolReceipt{}, errPoolReceipt
	}
	return r, nil
}

func readPoolFile(path string, q PoolReceiptQuery) (PoolReceipt, error) {
	st, err := os.Lstat(path)
	if err != nil {
		return PoolReceipt{}, err
	}
	if !st.Mode().IsRegular() || !poolOwned(st) || st.Mode().Perm() != 0600 || st.Size() < 2 || st.Size() > poolReceiptLimit {
		return PoolReceipt{}, errPoolReceipt
	}
	f, err := os.OpenFile(path, os.O_RDONLY|poolReadFlags, 0)
	if err != nil {
		return PoolReceipt{}, errPoolReceipt
	}
	defer f.Close()
	if actual, err := f.Stat(); err != nil || !os.SameFile(st, actual) || !poolOwned(actual) || actual.Mode() != st.Mode() {
		return PoolReceipt{}, errPoolReceipt
	}
	b, err := io.ReadAll(io.LimitReader(f, poolReceiptLimit+1))
	if err != nil {
		return PoolReceipt{}, errPoolReceipt
	}
	return decodePoolReceipt(b, q)
}

func (e *Executor) ReadPoolReceipt(q PoolReceiptQuery) (PoolReceipt, error) {
	if !e.receiptTarget(q) {
		return PoolReceipt{}, errPoolReceipt
	}
	d, err := e.receiptDir(q.RequestID, false)
	if os.IsNotExist(err) {
		return PoolReceipt{Version: 1, PoolReceiptQuery: q, State: "missing"}, nil
	}
	if err != nil {
		return PoolReceipt{}, errPoolReceipt
	}
	claim, err := readPoolFile(filepath.Join(d, "claim.json"), q)
	if err != nil || claim.State != "uncertain" {
		return PoolReceipt{}, errPoolReceipt
	}
	done, err := readPoolFile(filepath.Join(d, "done.json"), q)
	if os.IsNotExist(err) {
		return claim, nil
	}
	if err != nil || !done.ReservedAt.Equal(claim.ReservedAt) || (done.State != "completed" && done.State != "refused") {
		return PoolReceipt{}, errPoolReceipt
	}
	return done, nil
}

type limitedReceipt struct {
	buf      bytes.Buffer
	overflow bool
}

func (b *limitedReceipt) Write(p []byte) (int, error) {
	if b.overflow || len(p) > poolReceiptLimit-b.buf.Len() {
		b.overflow = true
		return 0, errPoolReceipt
	}
	return b.buf.Write(p)
}

// One read, one SSH session, no stderr or executable payload on this path.
func (e *Executor) FetchPoolReceipt(ctx context.Context, q PoolReceiptQuery) (PoolReceipt, error) {
	m, ok := e.inv.Machines[q.Target]
	if !ok || !q.Valid() || q.Source != e.inv.Local || q.Environment != m.Environment || ctx.Err() != nil {
		return PoolReceipt{}, errPoolReceipt
	}
	if q.Target == e.inv.Local {
		return e.ReadPoolReceipt(q)
	}
	b, err := json.Marshal(q)
	if err != nil {
		return PoolReceipt{}, errPoolReceipt
	}
	ctx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "ssh", sshArgs(m.SSH, `"$HOME/.local/bin/fleet" pool-receipt`, true)...)
	var buf limitedReceipt
	cmd.Stdin, cmd.Stdout, cmd.WaitDelay = bytes.NewReader(b), &buf, time.Second
	err = cmd.Run()
	if buf.overflow {
		return PoolReceipt{}, errPoolReceipt
	}
	if err != nil || ctx.Err() != nil {
		if ctx.Err() == nil && cmd.ProcessState != nil && cmd.ProcessState.ExitCode() == 255 && buf.buf.Len() == 0 {
			return PoolReceipt{}, ErrPoolReceiptTransport
		}
		return PoolReceipt{}, errPoolReceipt
	}
	return decodePoolReceipt(buf.buf.Bytes(), q)
}

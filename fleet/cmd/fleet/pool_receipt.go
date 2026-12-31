package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"syscall"
	"time"

	"fleet/executor"
	"fleet/internal/fleet"
	"fleet/internal/jsoncheck"
)

// Reserve the request at the sender as well as at the receiver. A second
// invocation of a pool might otherwise select a different eligible machine.
// Only the receiver can prove the result. No input, argv or output is stored.
type poolSend struct {
	Version int                       `json:"version"`
	Query   executor.PoolReceiptQuery `json:"query"`
	Route   string                    `json:"routeSha256"`
}

func poolSendRoute(inv fleet.Inventory, q executor.PoolReceiptQuery) string {
	b, _ := json.Marshal([]any{"fleet-pool-route-v1", q.Source, inv.Machines[q.Source].Environment, q.Target,
		inv.Machines[q.Target].Host, inv.Machines[q.Target].SSH, q.Environment})
	return fmt.Sprintf("%x", sha256.Sum256(b))
}

func poolSendPath(home, id string, create bool) (string, error) {
	if !executor.ValidPoolRequestID(id) || !filepath.IsAbs(home) || filepath.Clean(home) != home {
		return "", os.ErrInvalid
	}
	if real, err := filepath.EvalSymlinks(home); err != nil || real != home {
		return "", os.ErrPermission
	}
	st, err := os.Lstat(home)
	if err != nil || !st.IsDir() || st.Mode().Perm()&0022 != 0 || st.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) {
		return "", os.ErrPermission
	}
	dir := home
	for _, name := range []string{".local", "state", "fleet", "pool-sends"} {
		dir = filepath.Join(dir, name)
		st, err := os.Lstat(dir)
		if errors.Is(err, os.ErrNotExist) && create {
			if err = os.Mkdir(dir, 0700); err != nil && !errors.Is(err, os.ErrExist) {
				return "", err
			}
			st, err = os.Lstat(dir)
		}
		if err != nil {
			return "", err
		}
		if !st.IsDir() || st.Mode().Perm()&0022 != 0 || st.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) ||
			name == "pool-sends" && st.Mode().Perm() != 0700 {
			return "", os.ErrPermission
		}
	}
	return filepath.Join(dir, fmt.Sprintf("%x.json", sha256.Sum256([]byte(id)))), nil
}

func readPoolSend(home, id string) (poolSend, error) {
	var record poolSend
	path, err := poolSendPath(home, id, false)
	if err != nil {
		return record, err
	}
	st, err := os.Lstat(path)
	if err != nil {
		return record, err
	}
	if !st.Mode().IsRegular() || st.Mode().Perm() != 0600 || st.Size() < 2 || st.Size() > 8192 ||
		st.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) || st.Sys().(*syscall.Stat_t).Nlink != 1 {
		return record, os.ErrPermission
	}
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return record, os.ErrPermission
	}
	defer f.Close()
	if actual, err := f.Stat(); err != nil || !os.SameFile(st, actual) || actual.Mode() != st.Mode() ||
		actual.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) || actual.Sys().(*syscall.Stat_t).Nlink != 1 {
		return record, os.ErrPermission
	}
	b, err := io.ReadAll(io.LimitReader(f, 8193))
	if err != nil || int64(len(b)) != st.Size() {
		return record, os.ErrInvalid
	}
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.DisallowUnknownFields()
	if !jsoncheck.Unique(b) || dec.Decode(&record) != nil || dec.Decode(new(any)) != io.EOF ||
		record.Version != 1 || !record.Query.Valid() || record.Query.RequestID != id || len(record.Route) != 64 {
		return poolSend{}, os.ErrInvalid
	}
	return record, nil
}

func reservePoolSend(home string, inv fleet.Inventory, q executor.PoolReceiptQuery) error {
	if !q.Valid() || q.Source != inv.Local || q.Environment != inv.Machines[q.Target].Environment {
		return os.ErrInvalid
	}
	path, err := poolSendPath(home, q.RequestID, true)
	if err != nil {
		return err
	}
	// The exclusive entry is also a tombstone if the process dies during
	// publication. Never remove an ambiguous intent to allow another send.
	f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	record := poolSend{Version: 1, Query: q, Route: poolSendRoute(inv, q)}
	err = json.NewEncoder(f).Encode(record)
	if err == nil {
		err = f.Sync()
	}
	if closeErr := f.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	// Persist the directory entry and every possibly new ancestor before
	// contacting the receiver. This also covers a concurrent first use.
	for p := filepath.Dir(path); ; p = filepath.Dir(p) {
		dir, err := os.Open(p)
		if err != nil {
			return err
		}
		err = dir.Sync()
		if closeErr := dir.Close(); err == nil {
			err = closeErr
		}
		if err != nil {
			return err
		}
		if p == home {
			break
		}
	}
	// A restrictive umask or concurrent state change can leave an exclusive
	// entry that is unreadable. Keep it as a tombstone without dispatch.
	saved, err := readPoolSend(home, q.RequestID)
	if err != nil || saved != record {
		return os.ErrPermission
	}
	return nil
}

func queryPoolReceipt(ctx context.Context, s fleet.Snapshot, c fleet.MachinePools, e *executor.Executor, q executor.PoolReceiptQuery) (executor.PoolReceipt, error) {
	var empty executor.PoolReceipt
	if !q.Valid() || s.Local != q.Source || s.Machines[q.Target].Environment != q.Environment ||
		!validMembership(c, executor.PoolRequest{Target: q.Target, Pool: q.Pool, Direct: q.Direct}) {
		return empty, os.ErrPermission
	}
	if q.Target == s.Local {
		return e.ReadPoolReceipt(q)
	}
	if !slices.Contains(c.RunFrom[q.Target], s.Local) {
		return empty, os.ErrPermission
	}
	return e.FetchPoolReceipt(ctx, q)
}

// An explicit readiness deadline allows one retry of a failed SSH read,
// never a retry of the command. Keep the selected route fixed and check
// for a competing sender both before and after each network operation.
func preflightReceipt(ctx context.Context, home string, s fleet.Snapshot, c fleet.MachinePools, q executor.PoolReceiptQuery, query func() (executor.PoolReceipt, error)) (executor.PoolReceipt, string) {
	var empty executor.PoolReceipt
	guard := func() string {
		if poolConfigGuard(home, s.Inventory, c) != nil {
			return "route_changed"
		}
		if ctx.Err() != nil {
			return "receipt_unconfirmed"
		}
		if _, err := readPoolSend(home, q.RequestID); err == nil {
			return "request_reserved"
		} else if !os.IsNotExist(err) {
			return "sender_record_unconfirmed"
		}
		return ""
	}
	if reason := guard(); reason != "" {
		return empty, reason
	}
	_, timed := ctx.Deadline()
	for attempt := 0; ; attempt++ {
		receipt, err := query()
		if reason := guard(); reason != "" {
			return empty, reason
		}
		if timed && attempt == 0 && errors.Is(err, executor.ErrPoolReceiptTransport) {
			continue
		}
		if err != nil || !receipt.Valid() || receipt.PoolReceiptQuery != q {
			return empty, "receipt_unconfirmed"
		}
		if receipt.State != "missing" {
			return empty, "receipt_reserved"
		}
		return receipt, ""
	}
}

// The status protocol has no command field. Membership on both machines
// must still agree. An unknown receiver is never evidence of a safe retry.
func receivePoolReceipt(s fleet.Snapshot, c fleet.MachinePools, in io.Reader, out io.Writer) int {
	var q executor.PoolReceiptQuery
	b, err := io.ReadAll(io.LimitReader(in, 8193))
	if err != nil || len(b) > 8192 || !jsoncheck.Unique(b) {
		return 2
	}
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if d.Decode(&q) != nil || d.Decode(new(any)) != io.EOF || !q.Valid() {
		return 2
	}
	if !allowsPoolQuery(s, c, q) {
		return 3
	}
	e, err := poolExecutor(s)
	if err != nil {
		return 4
	}
	receipt, err := e.ReadPoolReceipt(q)
	if err != nil || !receipt.Valid() || receipt.PoolReceiptQuery != q || json.NewEncoder(out).Encode(receipt) != nil {
		return 4
	}
	return 0
}

func allowsPoolQuery(s fleet.Snapshot, c fleet.MachinePools, q executor.PoolReceiptQuery) bool {
	return q.Valid() && q.Source != s.Local && q.Target == s.Local && q.Environment == s.Machines[s.Local].Environment &&
		slices.Contains(c.RunFrom[s.Local], q.Source) && validMembership(c, executor.PoolRequest{Target: q.Target, Pool: q.Pool, Direct: q.Direct})
}

func poolReceiptStatus(home string, s fleet.Snapshot, c fleet.MachinePools, args []string, out, errOut io.Writer) int {
	asJSON, wait, ok := receiptOptions(args)
	if !ok {
		fmt.Fprintln(errOut, "fleet pool receipt ID [--wait SEGUNDOS] [--json]")
		return 2
	}
	r := result{Version: 1, Command: "pool receipt", Source: "fleet-inventory", Status: "ok", Reasons: []fleet.Reason{}}
	id := args[2]
	var receipt executor.PoolReceipt
	code := 0
	record, err := readPoolSend(home, id)
	switch {
	case errors.Is(err, os.ErrNotExist):
		code = r.fail("request_not_found", "", 5)
	case err != nil:
		code = r.fail("sender_record_unconfirmed", "", 5)
	case record.Route != poolSendRoute(s.Inventory, record.Query):
		code = r.fail("route_changed", "", 5)
	default:
		var reason string
		receipt, reason = observePoolReceipt(home, s, c, record, wait)
		if reason != "" {
			code = r.fail(reason, record.Query.Target, 5)
		} else {
			r.Data = receipt
			switch receipt.State {
			case "completed":
				// PoolReceipt.Valid already checked the exit code.
			case "refused":
				code = r.fail("execution_refused", record.Query.Target, 3)
			default:
				code = r.fail("result_uncertain", record.Query.Target, 5)
			}
		}
	}
	r.At = time.Now().UTC()
	if asJSON {
		if json.NewEncoder(out).Encode(r) != nil {
			return 4
		}
	} else if code == 0 {
		fmt.Fprintf(out, "Pedido %s · %s · código %d\n", id, receipt.Target, *receipt.ExitCode)
	} else {
		fmt.Fprintln(errOut, describe(r.Reasons))
	}
	return code
}

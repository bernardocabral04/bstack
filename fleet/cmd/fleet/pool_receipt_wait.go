package main

import (
	"context"
	"errors"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"

	"fleet/executor"
	"fleet/internal/fleet"
)

func receiptOptions(args []string) (asJSON bool, wait time.Duration, ok bool) {
	if len(args) < 3 || !executor.ValidPoolRequestID(args[2]) {
		return false, 0, false
	}
	for i := 3; i < len(args); i++ {
		switch {
		case args[i] == "--json" && !asJSON:
			asJSON = true
		case args[i] == "--wait" && wait == 0 && i+1 < len(args):
			i++
			n, err := strconv.ParseUint(args[i], 10, 32)
			if err != nil || n == 0 || n > 86400 {
				return false, 0, false
			}
			wait = time.Duration(n) * time.Second
		default:
			return false, 0, false
		}
	}
	return asJSON, wait, true
}

// Read only from the original destination. The recorded request contains
// neither the command nor its arguments. There is no dispatch on this path.
func observePoolReceipt(home string, s fleet.Snapshot, c fleet.MachinePools, record poolSend, wait time.Duration) (executor.PoolReceipt, string) {
	const unconfirmed = "receipt_unconfirmed"
	var empty executor.PoolReceipt
	ctx := context.Background()
	if wait > 0 {
		signals, unsubscribe := signal.NotifyContext(ctx, os.Interrupt, syscall.SIGTERM)
		defer unsubscribe()
		timed, cancel := context.WithTimeout(signals, wait)
		defer cancel()
		ctx = timed
	}
	e, err := poolExecutor(s)
	if err != nil {
		return empty, unconfirmed
	}
	guard := func() string {
		if poolConfigGuard(home, s.Inventory, c) != nil {
			return "route_changed"
		}
		if current, err := readPoolSend(home, record.Query.RequestID); err != nil || current != record {
			return "sender_record_unconfirmed"
		}
		return ""
	}
	var last executor.PoolReceipt
	retried := false
	delay := 500 * time.Millisecond
	for {
		if reason := guard(); reason != "" {
			return empty, reason
		}
		r, err := queryPoolReceipt(ctx, s, c, e, record.Query)
		if reason := guard(); reason != "" {
			return empty, reason
		}
		switch {
		case err != nil:
			// A single connection loss can be retried, within the same
			// deadline. A denial, partial response or bad record cannot.
			if wait == 0 || retried || !errors.Is(err, executor.ErrPoolReceiptTransport) {
				return empty, unconfirmed
			}
			retried = true
		case !r.Valid() || r.PoolReceiptQuery != record.Query:
			return empty, unconfirmed
		case !last.ReservedAt.IsZero() && !r.ReservedAt.Equal(last.ReservedAt):
			// A reservation cannot disappear or be replaced while we wait.
			return empty, unconfirmed
		case wait == 0 || r.State == "completed" || r.State == "refused":
			return r, ""
		default:
			last = r
		}
		select {
		case <-ctx.Done():
			if err != nil || !last.Valid() {
				return empty, unconfirmed
			}
			if reason := guard(); reason != "" {
				return empty, reason
			}
			return last, ""
		case <-time.After(delay):
			delay = min(2*delay, 15*time.Second)
		}
	}
}

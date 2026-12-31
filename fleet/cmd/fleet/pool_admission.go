package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"io"
	"time"

	"fleet/executor"
	"fleet/internal/fleet"
)

// The two stages share an SSH channel, never a request body. The first
// contains a receipt query and, only on request, a receiver verification
// probe. Neither includes argv. Only the second stage can deliver work.
func receivePoolAdmission(home string, s fleet.Snapshot, c fleet.MachinePools, from string, in io.Reader, out, errOut io.Writer) int {
	return readPoolAdmission(home, s, c, from, in, out, errOut, 40*time.Second)
}

func readPoolAdmission(home string, s fleet.Snapshot, c fleet.MachinePools, from string, in io.Reader, out, errOut io.Writer, timeout time.Duration) int {
	reader := bufio.NewReaderSize(in, 8193)
	end := time.Now().Add(timeout)
	timer := time.NewTimer(time.Until(end))
	defer timer.Stop()
	// Inherited SSH pipes are not necessarily pollable on every platform.
	// Only the foreground goroutine may decide to run a command. An expired
	// read can never run it, even if a late body eventually reaches the pipe.
	read := func(header bool) []byte {
		done := make(chan []byte, 1)
		go func() {
			var b []byte
			var err error
			if header {
				b, err = reader.ReadSlice('\n')
				if err == nil && len(b) <= 8193 && reader.Buffered() == 0 {
					done <- b[:len(b)-1]
					return
				}
			} else {
				b, err = io.ReadAll(io.LimitReader(reader, executor.PoolRequestLimit+1))
				if err == nil && len(b) <= executor.PoolRequestLimit {
					done <- b
					return
				}
			}
			done <- nil
		}()
		select {
		case b := <-done:
			if time.Until(end) <= 0 {
				return nil
			}
			return b
		case <-timer.C:
			if pipe, ok := in.(io.ReadCloser); ok {
				_ = pipe.Close()
			}
			return nil
		}
	}
	var q executor.PoolReceiptQuery
	var check executor.PoolVerification
	header := read(true)
	if !canonicalPoolFrame(header, &q) {
		if !canonicalPoolFrame(header, &check) || !check.Valid() {
			return 2
		}
		q = check.Query
	}
	if !q.Valid() {
		return 2
	}
	if from != "" && q.Source != from || !allowsPoolQuery(s, c, q) || poolConfigGuard(home, s.Inventory, c) != nil {
		return 3
	}
	e, err := poolExecutor(s)
	if err != nil {
		return 4
	}
	// Recheck the active install before acknowledging. Do not retain an
	// installation lock across a stalled network read. RunInPool reacquires
	// it and checks the executable again before creating a receiver claim.
	unlock, err := executor.LockPoolActivity(home)
	if err != nil {
		return 3
	}
	receipt, err := e.ReadPoolReceipt(q)
	unlock()
	if err != nil || !receipt.Valid() || receipt.PoolReceiptQuery != q {
		return 4
	}
	var response any = receipt
	if check.Verify != 0 {
		verified := executor.PoolVerifiedReply{Receipt: receipt}
		if receipt.State == "missing" {
			receiver, ok := verifyPoolReceiver(home, end, e, check)
			if !ok || poolConfigGuard(home, s.Inventory, c) != nil || time.Until(end) <= 0 {
				return 3
			}
			verified.Receiver = receiver
		}
		response = verified
	}
	if json.NewEncoder(out).Encode(response) != nil {
		return 4
	}
	if receipt.State != "missing" {
		return 3
	}
	var req executor.PoolRequest
	if !canonicalPoolFrame(read(false), &req) || req.ReceiptQuery() != q || req.DrainOutput != check.DrainOutput ||
		check.Verify != 0 && (req.Home != (check.Dir == "") || !check.Matches(req.Checkout)) {
		return 2
	}
	if poolConfigGuard(home, s.Inventory, c) != nil || time.Until(end) <= 0 {
		return 3
	}
	if check.Verify != 0 {
		return e.RunVerifiedInPool(req, nil, out, errOut)
	}
	return e.RunInPool(req, nil, out, errOut)
}

// Only an authorized sender can ask about a checkout. Compare its digest
// before returning any project evidence, and never trust a stamp supplied
// by the sender as the local installation's digest.
func verifyPoolReceiver(home string, end time.Time, e *executor.Executor, check executor.PoolVerification) (executor.PoolReceiver, bool) {
	var receiver executor.PoolReceiver
	if check.Dir != "" {
		ctx, cancel := context.WithDeadline(context.Background(), end)
		defer cancel()
		c, err := e.VerifiedPoolCheckout(ctx, check.Dir)
		if err != nil || !check.Matches(&c) {
			return receiver, false
		}
		receiver.Head, receiver.CheckoutSHA256 = c.Head, c.Digest()
	}
	unlock, err := executor.LockPoolActivity(home)
	if err != nil {
		return receiver, false
	}
	defer unlock()
	var r result
	if queryVersion(&r) != 0 {
		return receiver, false
	}
	version, ok := r.Data.(versionInfo)
	if !ok || version.Package != "local_match" || !executor.ValidReceiverDigest(version.FleetSHA256) {
		return receiver, false
	}
	receiver.FleetSHA256 = version.FleetSHA256
	receiver.DrainOutput = check.DrainOutput
	return receiver, true
}

// Both peers use the same explicit wire format. Comparing the complete
// encoding also rejects duplicate or unknown keys and trailing frames.
func canonicalPoolFrame(data []byte, v any) bool {
	if len(data) == 0 || json.Unmarshal(data, v) != nil {
		return false
	}
	encoded, err := json.Marshal(v)
	return err == nil && bytes.Equal(encoded, data)
}

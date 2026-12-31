package main

import (
	"encoding/json"
	"io"
	"slices"

	"fleet/executor"
	"fleet/internal/fleet"
)

// Internal installer protocol. Only local records and inventory are read.
func poolRecordCheck(home string, s fleet.Snapshot, c fleet.MachinePools, args []string, out io.Writer) int {
	if !slices.Equal(args, []string{"pool-record-check", "--json"}) {
		return 2
	}
	report := struct {
		Format int    `json:"format"`
		Kind   string `json:"kind"`
		OK     bool   `json:"ok"`
		executor.PoolRecordCounts
	}{Format: 1, Kind: "fleet-pool-record-check"}
	validSend := func(q executor.PoolReceiptQuery) bool {
		saved, err := readPoolSend(home, q.RequestID)
		return err == nil && saved.Query == q && saved.Route == poolSendRoute(s.Inventory, q)
	}
	allowed := func(q executor.PoolReceiptQuery) bool {
		return q.Environment == s.Machines[q.Target].Environment &&
			validMembership(c, executor.PoolRequest{Target: q.Target, Pool: q.Pool, Direct: q.Direct}) &&
			(q.Source == q.Target || slices.Contains(c.RunFrom[q.Target], q.Source))
	}
	inv, err := s.ExecutionInventory()
	if err == nil {
		e, eerr := executor.New(executor.Config{Home: home, Inventory: inv})
		if eerr == nil {
			report.PoolRecordCounts, err = e.CheckPoolRecords(validSend, allowed)
			report.OK = err == nil
		}
	}
	if json.NewEncoder(out).Encode(report) != nil {
		return 4
	}
	if !report.OK {
		return 5
	}
	return 0
}

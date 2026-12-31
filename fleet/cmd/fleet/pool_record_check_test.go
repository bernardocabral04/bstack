//go:build unix

package main

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"testing"

	"fleet/executor"
	"fleet/internal/fleet"
)

func checkRecordCommand(t *testing.T, status int) executor.PoolRecordCounts {
	t.Helper()
	var out, stderr bytes.Buffer
	if code := run([]string{"pool-record-check", "--json"}, &out, &stderr); code != status || stderr.Len() != 0 {
		t.Fatal(code, out.String(), stderr.String())
	}
	var reply struct {
		Format int
		Kind   string
		OK     bool
		executor.PoolRecordCounts
	}
	dec := json.NewDecoder(&out)
	dec.DisallowUnknownFields()
	if err := dec.Decode(&reply); err != nil || reply.OK != (status == 0) || reply.Format != 1 ||
		reply.Kind != "fleet-pool-record-check" || dec.Decode(new(any)) != io.EOF {
		t.Fatal(reply, err)
	}
	return reply.PoolRecordCounts
}

func TestPoolRecordCheckLocalAndRemote(t *testing.T) {
	h := poolHome(t, receiptPool)
	if counts := checkRecordCommand(t, 0); counts != (executor.PoolRecordCounts{}) {
		t.Fatal(counts)
	}
	const id = "local.no-resubmit"
	args := []string{"run", "--machine", "station", "--request-id", id, "--home", "--", "/bin/sh", "-c", "exit 255"}
	if code := run(args, io.Discard, io.Discard); code != 255 {
		t.Fatal(code)
	}
	inv, err := fleet.ActiveInventory(h)
	if err != nil {
		t.Fatal(err)
	}
	q := executor.PoolRequest{RequestID: "remote", Source: "station", Target: "other", Environment: "test-other", Pool: "remote", Home: true, Args: []string{"private"}}
	if err := reservePoolSend(h, *inv, q.ReceiptQuery()); err != nil {
		t.Fatal(err)
	}
	marker := filepath.Join(h, "ssh-called")
	if err := os.WriteFile(filepath.Join(h, "ssh"), []byte("#!/bin/sh\n: > \"$HOME/ssh-called\"\nexit 1\n"), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", h)
	if counts := checkRecordCommand(t, 0); counts != (executor.PoolRecordCounts{Sends: 2, Receivers: 1, Completed: 1}) {
		t.Fatal(counts)
	}
	if _, err := os.Stat(marker); !os.IsNotExist(err) {
		t.Fatal("contacted another machine")
	}
	if code := run(args, io.Discard, io.Discard); code != 3 {
		t.Fatal("displaced reservation")
	}
	p, err := poolSendPath(h, q.RequestID, false)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.Truncate(p, 0); err != nil {
		t.Fatal(err)
	}
	if counts := checkRecordCommand(t, 0); counts.EmptySends != 1 || counts.Sends != 2 {
		t.Fatal(counts)
	}
	if err = os.WriteFile(p, []byte("{\"version\":1}"), 0600); err != nil {
		t.Fatal(err)
	}
	if counts := checkRecordCommand(t, 5); counts != (executor.PoolRecordCounts{}) {
		t.Fatal(counts)
	}
}

func TestPoolRecordCheckRefusesChangedSender(t *testing.T) {
	for _, kind := range []string{"route", "intent", "file", "membership", "extra", "name", "hardlink", "invalid", "orphan"} {
		t.Run(kind, func(t *testing.T) {
			h := poolHome(t, receiptPool)
			const id = "test-local"
			if code := run([]string{"run", "--machine", "station", "--request-id", id, "--home", "--", "/usr/bin/true"}, io.Discard, io.Discard); code != 0 {
				t.Fatal(code)
			}
			path, err := poolSendPath(h, id, false)
			if err != nil {
				t.Fatal(err)
			}
			record, err := readPoolSend(h, id)
			if err != nil {
				t.Fatal(err)
			}
			switch kind {
			case "route", "intent":
				if kind == "route" {
					record.Route = string(bytes.Repeat([]byte("1"), 64))
				} else {
					record.Query.IntentSHA256 = string(bytes.Repeat([]byte("2"), 64))
				}
				data, _ := json.Marshal(record)
				err = os.WriteFile(path, data, 0600)
			case "file":
				err = os.Chmod(path, 0644)
			case "membership":
				err = os.WriteFile(filepath.Join(filepath.Dir(fleet.NativePath(h)), "machine-pools.json"), []byte("{\"pools\":{}}"), 0600)
			case "extra":
				err = os.WriteFile(filepath.Join(filepath.Dir(path), "other.json"), nil, 0600)
			case "name":
				target, _ := poolSendPath(h, "other", false)
				err = os.Rename(path, target)
			case "hardlink":
				err = os.Link(path, filepath.Join(h, "copy"))
			case "invalid":
				err = os.WriteFile(path, []byte("{\"version\":1}"), 0600)
			case "orphan":
				err = os.Remove(path)
			}
			if err != nil {
				t.Fatal(err)
			}
			checkRecordCommand(t, 5)
		})
	}
}

func TestPoolRecordCheckArguments(t *testing.T) {
	poolHome(t, receiptPool)
	for _, args := range [][]string{{"pool-record-check"}, {"pool-record-check", "--json", "extra"}, {"pool-record-check", "--json", "--", "echo"}} {
		if code := run(args, io.Discard, io.Discard); code != 2 {
			t.Fatal(args, code)
		}
	}
}

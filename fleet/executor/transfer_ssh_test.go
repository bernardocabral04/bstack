package executor

import (
	"errors"
	"strings"
	"testing"
)

func TestTransferSSHWorkerDestination(t *testing.T) {
	m := Machine{SSH: "dedicated", TransferSSH: "files"}
	for _, tc := range []struct{ worker, op, want string }{
		{NativeWorker, "inspect", "dedicated"},
		{NativeWorker, "status", "dedicated"},
		{NativeWorker, "preflight", "files"},
		{NativeWorker, "prepare", "files"},
		{NativeWorker, "gc", "files"},
		{NativeWorker, "collect", "files"},
		{NativeWorker, "finish", "files"},
		{NativeWorker, "other", ""},
		{NativeWorker, "pool-exec", ""},
		{AgentHomeWorker, "gc", ""},
		{AgentHomeWorker, "inspect", ""},
	} {
		got, err := m.workerDestination(tc.worker, tc.op)
		if got != tc.want || (tc.want == "" && !errors.Is(err, ErrInventory)) || (tc.want != "" && err != nil) {
			t.Fatal(tc, got, err)
		}
	}
	m.TransferSSH = ""
	if got, err := m.workerDestination(AgentHomeWorker, "gc"); err != nil || got != m.SSH {
		t.Fatal(got, err)
	}
}

func TestTransferSSHExecutorInventory(t *testing.T) {
	const raw = `{"local":"here","heavy":"here","standalone":true,"machines":{"here":{
		"host":"here","ssh":"dedicated","transferSsh":"files","environment":"env",
		"limits":{"jobs":1,"load_per_cpu":1}
	}}}`
	inv, err := DecodeInventory(strings.NewReader(raw))
	m := inv.Machines["here"]
	if err != nil || inv.Standalone || m.TransferSSH != "" || m.SSH != "dedicated" {
		t.Fatal(err, inv)
	}
	m.TransferSSH = "files"
	inv.Machines["here"] = m
	if err := inv.Validate(); !errors.Is(err, ErrInventory) {
		t.Fatal("legacy split", err)
	}
	inv.Standalone = true
	if err := inv.Validate(); err != nil {
		t.Fatal(err)
	}
	e := &Executor{inv: inv}
	before, err := e.queueKey(123)
	if err != nil {
		t.Fatal(err)
	}
	m.TransferSSH = ""
	inv.Machines["here"] = m
	if after, err := e.queueKey(123); err != nil || after != before {
		t.Fatal("transfer entry changed queued execution", err)
	}
	m.TransferSSH, m.Environment = "files", ""
	inv.Machines["here"] = m
	if err := inv.Validate(); !errors.Is(err, ErrInventory) {
		t.Fatal("split without environment", err)
	}
}

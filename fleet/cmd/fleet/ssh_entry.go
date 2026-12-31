package main

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"

	"fleet/executor"
	"fleet/internal/fleet"
	"fleet/internal/jsoncheck"
	"fleet/internal/legacy"
)

const (
	sshDenied      = 126
	sshPoolExec    = `"$HOME/.local/bin/fleet" pool-exec`
	sshPoolReceipt = `"$HOME/.local/bin/fleet" pool-receipt`
	sshPoolAdmit   = `"$HOME/.local/bin/fleet" pool-admit`
)

// sshEntry is a one-shot forced command. Only the operator's key configuration
// supplies source and target. Never interpret SSH_ORIGINAL_COMMAND as a program.
func sshEntry(args []string, in io.Reader, out, errOut io.Writer) int {
	if len(args) != 3 || args[0] != "ssh-entry" || args[1] == args[2] {
		return sshDenied
	}
	source, target := args[1], args[2]
	cmd := os.Getenv("SSH_ORIGINAL_COMMAND")
	limit := 8192
	switch cmd {
	case executor.NativeWorker, sshPoolReceipt, sshPoolAdmit:
	case sshPoolExec:
		limit = executor.PoolRequestLimit
	default:
		return sshDenied
	}
	for _, k := range []string{fleet.InventoryEnv, legacy.InventoryEnv, legacy.ModeEnv, legacy.BridgeEnv, "FLEET_REMOTE_WORKER"} {
		if os.Getenv(k) != "" {
			return sshDenied
		}
	}
	home, err := os.UserHomeDir()
	if err != nil || !filepath.IsAbs(home) || filepath.Clean(home) != home || strings.Contains(home, ":") {
		return sshDenied
	}

	// A stalled sender must not pin an old runFrom grant while writing the
	// request. Admission owns its complete stream and validates the bound source.
	var body []byte
	var req map[string]any
	if cmd != sshPoolAdmit {
		body, err = io.ReadAll(io.LimitReader(in, int64(limit)+1))
		if err != nil || len(body) > limit || !jsoncheck.Unique(body) || json.Unmarshal(body, &req) != nil || req == nil {
			return sshDenied
		}
	}
	inv, err := fleet.ActiveInventory(home)
	if err != nil || inv == nil || inv.Roles == nil || inv.Local == "" || inv.Local != target {
		return sshDenied
	}
	if _, known := inv.Machines[source]; !known {
		return sshDenied
	}
	c, err := fleet.LoadMachinePools(home, *inv)
	if err != nil || cmd != executor.NativeWorker && !slices.Contains(c.RunFrom[target], source) {
		return sshDenied
	}
	if cmd != sshPoolAdmit {
		if req["environment"] != inv.Machines[target].Environment {
			return sshDenied
		}
		if cmd == executor.NativeWorker {
			if !sshWorkerBody(req, target) {
				return sshDenied
			}
		} else if req["source"] != source || req["target"] != target || !sshPoolBody(cmd, req) {
			return sshDenied
		}
	}

	// Keep the fixed working directory and search path of the original launcher.
	prev, err := os.Open(".")
	if err != nil {
		return sshDenied
	}
	defer prev.Close()
	if os.Chdir(home) != nil {
		return sshDenied
	}
	defer prev.Chdir()
	path, wasSet := os.LookupEnv("PATH")
	if os.Setenv("PATH", home+"/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin") != nil {
		return sshDenied
	}
	if wasSet {
		defer os.Setenv("PATH", path)
	} else {
		defer os.Unsetenv("PATH")
	}
	s := fleet.Snapshot{Inventory: *inv, Observations: map[string]fleet.Observation{}}
	switch cmd {
	case sshPoolAdmit:
		return receivePoolAdmission(home, s, c, source, in, out, errOut)
	case executor.NativeWorker:
		e, err := poolExecutor(s)
		if err != nil {
			return sshDenied
		}
		return e.Serve(bytes.NewReader(body), out, errOut)
	case sshPoolReceipt:
		return receivePoolReceipt(s, c, bytes.NewReader(body), out)
	case sshPoolExec:
		return receivePoolRun(home, s, c, bytes.NewReader(body), out, errOut)
	}
	return sshDenied
}

func sshWorkerBody(req map[string]any, target string) bool {
	data, present := req["data"]
	obj, object := data.(map[string]any)
	return len(req) == 4 && req["machine"] == target && (req["op"] == "inspect" || req["op"] == "status") &&
		present && (data == nil || object && len(obj) == 0)
}

// Struct decoding alone accepts case variants and null for scalar fields.
// Check the exact wire keys before the receiver validates pool membership,
// checkout identity and receipt semantics.
func sshPoolBody(cmd string, req map[string]any) bool {
	if _, ok := req["pool"].(string); !ok {
		return false
	}
	n := 4 // source, target, environment, pool
	if direct, present := req["direct"]; present {
		if _, ok := direct.(bool); !ok {
			return false
		}
		n++
	}
	if id, present := req["requestId"]; present || cmd == sshPoolReceipt {
		if value, ok := id.(string); !ok || !executor.ValidPoolRequestID(value) {
			return false
		}
		n++
	}
	if cmd == sshPoolReceipt {
		_, ok := req["intentSha256"].(string)
		return ok && len(req) == n+1
	}
	home, homeOK := req["home"].(bool)
	args, argsOK := req["args"].([]any)
	if !homeOK || !argsOK || len(args) == 0 || args[0] == "" {
		return false
	}
	for _, arg := range args {
		if s, ok := arg.(string); !ok || strings.ContainsRune(s, 0) {
			return false
		}
	}
	if !home {
		checkout, ok := req["checkout"].(map[string]any)
		if !ok || len(checkout) != 3 {
			return false
		}
		for _, k := range []string{"dir", "origin", "head"} {
			if v, ok := checkout[k].(string); !ok || v == "" {
				return false
			}
		}
		n++
	}
	return len(req) == n+2 // home, args
}

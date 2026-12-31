//go:build unix

package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"fleet/executor"
	"fleet/internal/fleet"
)

// The dedicated entry (other.invalid) never carries a transfer unless ACCEPTS
// names it. The transfer entry never carries anything else. Every call is
// logged before the answer, so a second attempt on either entry is visible.
const transferSSHScript = `#!/bin/sh
set -eu
while [ "$1" != "--" ]; do shift; done
[ "$#" = 3 ] || exit 2
op=${3##* }
request=
if [ "$op" = worker ]; then
  [ "$3" = '"$HOME/.local/bin/fleet" worker' ] || exit 2
  read -r request || :
  op=${request#*\"op\":\"}
  op=${op%%\"*}
fi
printf '%s %s\n' "$2" "$op" >>"$HOME/ssh-log"
case "$op" in
gc|preflight|prepare|collect|finish)
  [ "$2" = "$ACCEPTS" ] || exit 255
  printf '%s\n' "$request" >"$HOME/transfer-request"
  printf '{"synthetic-task":"expirada"}\n' ;;
pool-receipt)
  [ "$2" = other.invalid ] || exit 126
  read -r request || :
  printf '{"version":1,"state":"completed","exitCode":7,"reservedAt":"2026-12-29T15:00:00Z","finishedAt":"2026-12-29T15:00:01Z",%s\n' "${request#?}" ;;
pool-*) exec "$HOME/ssh-base" "$@" ;;
*) printf '%s\n' "$request" | "$HOME/ssh-base" "$@" ;;
esac
`

func transferSSHHome(t *testing.T) string {
	t.Helper()
	h := admissionHome(t, "ordinary")
	path := filepath.Join(h, "ssh")
	if err := os.Rename(path, filepath.Join(h, "ssh-base")); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(transferSSHScript), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("ACCEPTS", "transfer.invalid")
	return h
}

// Replace the active definition as an operator would. An empty transfer
// entry removes the field.
func setSSHEntries(t *testing.T, h, ssh, transfer string) {
	t.Helper()
	path := filepath.Join(h, "inventory.json")
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var doc map[string]any
	if err := json.Unmarshal(b, &doc); err != nil {
		t.Fatal(err)
	}
	other := doc["machines"].(map[string]any)["other"].(map[string]any)
	other["ssh"] = ssh
	delete(other, "transferSsh")
	if transfer != "" {
		other["transferSsh"] = transfer
	}
	if b, err = json.Marshal(doc); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, b, 0600); err != nil {
		t.Fatal(err)
	}
	command(t, 0, "inventory", "rollback")
	command(t, 0, "inventory", "init", path)
	command(t, 0, "inventory", "activate")
}

// Exact comparison also rejects a retry. Each check starts a new log.
func wantSSHCalls(t *testing.T, h string, want ...string) {
	t.Helper()
	path := filepath.Join(h, "ssh-log")
	b, err := os.ReadFile(path)
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		t.Fatal(err)
	}
	if got := strings.Split(strings.TrimSuffix(string(b), "\n"), "\n"); len(b) == 0 && len(want) != 0 || len(b) != 0 && !slices.Equal(got, want) {
		t.Fatalf("SSH calls %q, want %q", b, want)
	}
	if err := os.Remove(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
		t.Fatal(err)
	}
}

func TestTransferSSHGarbageCollection(t *testing.T) {
	for _, tc := range []struct {
		name, transfer, accepts string
		code                    int
		call                    string
	}{
		{"transfer entry", "transfer.invalid", "transfer.invalid", 0, "transfer.invalid gc"},
		{"previous default", "", "other.invalid", 0, "other.invalid gc"},
		{"restricted default", "", "transfer.invalid", 1, "other.invalid gc"},
		// The dedicated entry would accept this request. It must not be tried.
		{"no fallback", "transfer.invalid", "other.invalid", 1, "transfer.invalid gc"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			h := transferSSHHome(t)
			setSSHEntries(t, h, "other.invalid", tc.transfer)
			t.Setenv("ACCEPTS", tc.accepts)
			var out, stderr bytes.Buffer
			code := run([]string{"gc", "other"}, &out, &stderr)
			wantSSHCalls(t, h, tc.call)
			if code != tc.code {
				t.Fatal(code, out.String(), stderr.String())
			}
			b, err := os.ReadFile(filepath.Join(h, "transfer-request"))
			if tc.code != 0 {
				if !errors.Is(err, fs.ErrNotExist) || out.Len() != 0 || stderr.Len() == 0 {
					t.Fatal(err, out.String(), stderr.String())
				}
				return
			}
			var req executor.Request
			if err != nil || json.Unmarshal(b, &req) != nil || req.Machine != "other" || req.Environment != "test-other" ||
				req.Op != "gc" || string(req.Data) != `{"apply":false}` {
				t.Fatal(err, string(b))
			}
			var reply map[string]string
			if json.Unmarshal(out.Bytes(), &reply) != nil || reply["synthetic-task"] != "expirada" || stderr.Len() != 0 {
				t.Fatal(out.String(), stderr.String())
			}
		})
	}
}

// Covers the remaining operations without building a Git transfer for each.
func TestTransferSSHWorkerOperations(t *testing.T) {
	h := transferSSHHome(t)
	setSSHEntries(t, h, "other.invalid", "transfer.invalid")
	active, err := fleet.ActiveInventory(h)
	if err != nil || active == nil {
		t.Fatal(active, err)
	}
	inv, err := active.ExecutionInventory()
	if err != nil {
		t.Fatal(err)
	}
	e, err := executor.New(executor.Config{Home: h, Inventory: inv})
	if err != nil {
		t.Fatal(err)
	}
	transfers := []string{"gc", "preflight", "prepare", "collect", "finish"}
	for _, op := range executor.WorkerOps {
		t.Run(op, func(t *testing.T) {
			entry := "other.invalid "
			if slices.Contains(transfers, op) {
				entry = "transfer.invalid "
			}
			_, err := e.Call("other", op, map[string]any{})
			wantSSHCalls(t, h, entry+op)
			if err != nil {
				t.Fatal(err)
			}
		})
	}
}

func TestTransferSSHKeepsDedicatedReceipts(t *testing.T) {
	h := transferSSHHome(t)
	setSSHEntries(t, h, "other.invalid", "transfer.invalid")
	command(t, 0, "inspect", "other")
	wantSSHCalls(t, h, "other.invalid inspect")

	var out, stderr bytes.Buffer
	if code := run([]string{"run", "--machine", "other", "--home", "--request-id", "job", "--require-handshake", "--", "/bin/true"}, &out, &stderr); code != 7 {
		t.Fatal(code, out.String(), stderr.String())
	}
	wantSSHCalls(t, h, "other.invalid inspect", "other.invalid pool-admit")

	// The simulated receiver drops this delivery. No other entry may repeat it.
	if code := run([]string{"run", "--machine", "other", "--home", "--", "/bin/true"}, &out, &stderr); code != 255 {
		t.Fatal(code, out.String(), stderr.String())
	}
	wantSSHCalls(t, h, "other.invalid inspect", "other.invalid pool-exec")

	// The transfer entry is not part of the route recorded with the ID.
	for _, transfer := range []string{"transfer.invalid", "moved.invalid", ""} {
		setSSHEntries(t, h, "other.invalid", transfer)
		r := command(t, 0, "pool", "receipt", "job")
		if data, ok := r.Data.(map[string]any); !ok || data["state"] != "completed" || data["exitCode"] != float64(7) || data["requestId"] != "job" {
			t.Fatal(transfer, r)
		}
		wantSSHCalls(t, h, "other.invalid pool-receipt")
	}

	setSSHEntries(t, h, "moved.invalid", "transfer.invalid")
	if r := command(t, 5, "pool", "receipt", "job"); len(r.Reasons) != 1 || r.Reasons[0].Code != "route_changed" || r.Data != nil {
		t.Fatal(r)
	}
	wantSSHCalls(t, h)
}

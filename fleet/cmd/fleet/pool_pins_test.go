//go:build unix

package main

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"fleet/executor"
	"fleet/internal/fleet"
)

func TestVerifiedPoolNamedPinArguments(t *testing.T) {
	h := admissionHome(t, "ordinary")
	pin := strings.Repeat("a", 64)
	named := "other=" + pin
	for _, flags := range [][]string{
		{"--pool", "boxes", "--receiver-sha256", "nonmember=" + pin},
		{"--pool", "boxes", "--receiver-sha256", "station=" + pin},
		{"--pool", "boxes", "--receiver-sha256", named, "--receiver-sha256", named},
		{"--pool", "boxes", "--receiver-sha256", named, "--receiver-sha256", "other=" + strings.Repeat("b", 64)},
		{"--pool", "boxes", "--receiver-sha256", named, "--receiver-sha256", pin},
		{"--pool", "boxes", "--receiver-sha256", strings.ToUpper(named)},
		{"--pool", "boxes", "--receiver-sha256", "other=" + strings.ToUpper(pin)},
		{"--pool", "boxes", "--receiver-sha256", "other="},
		{"--pool", "boxes", "--receiver-sha256", "=" + pin},
		{"--pool", "boxes", "--receiver-sha256", "other==" + pin},
		{"--pool", "cloud", "--receiver-sha256", named},
		{"--pool", "boxes", "--receiver-sha256", named, "--machine", "other"},
		{"--machine", "other", "--receiver-sha256", named},
		{"--machine", "other", "--receiver-sha256", pin, "--receiver-sha256", named},
		{"--machine", "other", "--receiver-sha256", named, "--receiver-sha256", pin},
	} {
		opts := append([]string{"run", "--request-id", "job", "--require-handshake", "--home"}, flags...)
		if code := run(append(opts, "--", "/bin/true"), io.Discard, io.Discard); code != 2 {
			t.Fatal("invalid named pin", flags, code)
		}
	}
	for _, partial := range [][]string{{"--request-id", "job"}, {"--require-handshake"}, {"--request-id", "job", "--require-handshake", "--expect-head", strings.Repeat("b", 40)}} {
		args := append([]string{"run", "--pool", "boxes", "--receiver-sha256", named, "--home"}, partial...)
		if code := run(append(args, "--", "/bin/true"), io.Discard, io.Discard); code != 2 {
			t.Fatal("unsafe combination", partial, code)
		}
	}
	if _, err := os.Stat(filepath.Join(h, "probes")); !os.IsNotExist(err) {
		t.Fatal("inspected before validating pins", err)
	}
}

// Include the requesting machine in the pool and give it higher priority.
// Never run there or even probe it when the remote pin is mandatory.
func TestVerifiedPoolRestrictsSelection(t *testing.T) {
	pin := strings.Repeat("f", 64)
	for _, tc := range []struct {
		name, block string
		want        int
		enabled     bool
	}{
		{"valid", "", 0, true},
		{"not-approved", "receiver_mismatch", 3, true},
		{"no-drain", "output_drain_unsupported", 0, false},
		{"no-verification", "receiver_unsupported", 0, false},
		{"lost", "receiver_unconfirmed", 3, true},
		{"changed", "route_changed", 3, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			h := admissionHome(t, "ordinary")
			const cfg = `{"pools":{"mixed":{"members":["station","other"],"strategy":"priority"}},"runFrom":{"other":["station"]}}`
			if err := os.WriteFile(os.Getenv("POOL_PATH"), []byte(cfg), 0600); err != nil {
				t.Fatal(err)
			}
			req := executor.PoolRequest{RequestID: "job", Source: "station", Target: "other", Environment: "test-other",
				Pool: "mixed", Home: true, Args: []string{"/bin/echo", "work"}, DrainOutput: true}
			query := req.ReceiptQuery()
			reply := executor.PoolVerifiedReply{Receipt: executor.PoolReceipt{Version: 1, State: "missing", PoolReceiptQuery: query},
				Receiver: executor.PoolReceiver{FleetSHA256: pin, DrainOutput: true}}
			if tc.name == "not-approved" {
				reply.Receiver.FleetSHA256 = strings.Repeat("e", 64)
			}
			path := filepath.Join(h, "ssh")
			b, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			script := string(b)
			if tc.name != "no-verification" {
				script = strings.Replace(script, `"pool_admission":1`, `"pool_admission":1,"pool_verification":1`, 1)
			}
			if tc.enabled {
				script = strings.Replace(script, `"pool_admission":1`, `"pool_admission":1,"pool_output_drain":1`, 1)
			}
			const hook = `'"$HOME/.local/bin/fleet" pool-admit')`
			const respond = `
    printf '%s\n' "$request" >>"$HOME/headers"
    case "$BRANCH" in
      lost) printf 'ssh private https://example.invalid/check\n' >&2; exit 255 ;;
      changed) printf '{}' >"$POOL_PATH" ;;
    esac
    printf '%s\n' "$REPLY"
    read -r payload || :
    [ -n "$payload" ] || exit 3
    [ -s "$RECORD" ] || exit 46
    printf '%s\n' "$payload" >>"$HOME/delivered"
    exit 255
`
			raw, _ := json.Marshal(reply)
			t.Setenv("REPLY", string(raw))
			t.Setenv("BRANCH", tc.name)
			if err = os.WriteFile(path, []byte(strings.Replace(script, hook, hook+respond, 1)), 0700); err != nil {
				t.Fatal(err)
			}
			args := []string{"run", "--request-id", "job", "--require-handshake", "--drain-output", "--home",
				"--receiver-sha256", "other=" + pin, "--pool", "mixed"}
			work := append([]string{"--"}, req.Args...)
			if code := run(append(slices.Clone(args), "--prefer", "station", "--", "/bin/true"), io.Discard, io.Discard); code != 2 {
				t.Fatal("accepted explicit unpinned preference", code)
			}
			var out, diag bytes.Buffer
			planArgs := append(append(slices.Clone(args), "--dry-run"), work...)
			if code := run(planArgs, &out, &diag); code != tc.want {
				t.Fatal(code, out.String(), diag.String())
			}
			var plan struct {
				fleet.PoolReport
				Receiver *executor.PoolReceiver
				Receipt  *executor.PoolReceipt
			}
			if json.Unmarshal(out.Bytes(), &plan) != nil || len(plan.Members) != 2 ||
				plan.Members[0].Name != "station" || strings.Join(plan.Members[0].Blockers, ",") != "receiver_not_pinned" ||
				plan.Members[1].Name != "other" || strings.Join(plan.Members[1].Blockers, ",") != tc.block {
				t.Fatal("incorrect filtering", out.String())
			}
			if _, err := readPoolSend(h, "job"); !os.IsNotExist(err) {
				t.Fatal("plan reserved request", err)
			}
			if tc.block != "" {
				if plan.Target != "" || plan.Receiver != nil || plan.Receipt != nil {
					t.Fatal("unexpected target", out.String())
				}
				if tc.name != "changed" {
					diag.Reset()
					if run(append(args, work...), io.Discard, &diag) != 3 {
						t.Fatal("did not stop after refusal")
					}
					if tc.enabled && (!strings.Contains(diag.String(), tc.block) ||
						strings.Contains(diag.String(), "ssh_255_no_reply") != (tc.name == "lost") ||
						strings.Contains(diag.String(), "ssh private") || strings.Contains(diag.String(), "https://") ||
						strings.Contains(diag.String(), pin)) {
						t.Fatal("unexpected admission reason", diag.String())
					}
				}
				if _, err := os.Stat(filepath.Join(h, "delivered")); !os.IsNotExist(err) {
					t.Fatal("sent despite failure", err)
				}
				if _, err := readPoolSend(h, "job"); !os.IsNotExist(err) {
					t.Fatal("reserved despite failure", err)
				}
				return
			}
			if plan.Target != "other" || plan.Receiver == nil || *plan.Receiver != reply.Receiver ||
				plan.Receipt == nil || plan.Receipt.PoolReceiptQuery != query {
				t.Fatal("wrong pin or receipt", out.String())
			}
			execute := append(args, work...)
			diag.Reset()
			if code := run(execute, io.Discard, &diag); code != 255 || !strings.Contains(diag.String(), "pool receipt job") ||
				strings.Contains(diag.String(), "ssh_255_no_reply") || strings.Contains(diag.String(), "Comando por enviar") {
				t.Fatal(code, diag.String())
			}
			if code := run(execute, io.Discard, io.Discard); code != 3 {
				t.Fatal("repeated dispatch", code)
			}
			frames, _ := os.ReadFile(filepath.Join(h, "headers"))
			posted, _ := os.ReadFile(filepath.Join(h, "delivered"))
			encoded, _ := json.Marshal(req)
			record, err := readPoolSend(h, "job")
			if err != nil || record.Query != query || bytes.Contains(frames, []byte(pin)) ||
				bytes.Count(frames, []byte("\n")) != 2 || !bytes.Equal(posted, append(encoded, '\n')) {
				t.Fatal("unexpected dispatch", err, string(frames), string(posted))
			}
		})
	}
}

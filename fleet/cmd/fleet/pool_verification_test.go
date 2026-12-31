//go:build unix

package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"fleet/executor"
)

func TestVerifiedPoolArguments(t *testing.T) {
	h := admissionHome(t, "ordinary")
	pin := strings.Repeat("a", 64)
	rev := strings.Repeat("b", 40)
	for _, opts := range [][]string{
		{"--receiver-sha256", pin, "--home"},
		{"--pool", "boxes", "--receiver-sha256", pin, "--home"},
		{"--pool", "cloud", "--receiver-sha256", pin, "--home"},
		{"--machine", "station", "--receiver-sha256", pin, "--home"},
		{"--machine", "other", "--receiver-sha256", pin},
		{"--machine", "other", "--receiver-sha256", pin, "--expect-head", rev, "--home"},
		{"--machine", "other", "--receiver-sha256", pin, "--expect-head", rev + "1"},
		{"--machine", "other", "--expect-head", rev},
		{"--drain-output", "--home"},
		{"--pool", "boxes", "--drain-output", "--home"},
		{"--machine", "station", "--receiver-sha256", pin, "--drain-output", "--home"},
		{"--machine", "other", "--drain-output", "--home"},
		{"--machine", "other", "--receiver-sha256", pin, "--drain-output", "--drain-output", "--home"},
		{"--machine", "other", "--receiver-sha256", strings.ToUpper(pin), "--home"},
		{"--machine", "other", "--receiver-sha256", pin, "--receiver-sha256", pin, "--home"},
		{"--machine", "other", "--receiver-sha256", pin, "--expect-head", rev, "--expect-head", rev},
	} {
		args := append([]string{"run", "--require-handshake", "--request-id", "job"}, opts...)
		if code := run(append(args, "--", "/bin/true"), io.Discard, io.Discard); code != 2 {
			t.Fatal("bad verification options", args, code)
		}
	}
	for _, opts := range [][]string{{"--request-id", "job"}, {"--require-handshake"}} {
		args := append([]string{"run", "--machine", "other", "--home", "--receiver-sha256", pin}, opts...)
		if code := run(append(args, "--", "/bin/true"), io.Discard, io.Discard); code != 2 {
			t.Fatal("no implicit downgrade", code)
		}
	}
	if _, err := os.Stat(filepath.Join(h, "probes")); !os.IsNotExist(err) {
		t.Fatal("contacted machine before validation", err)
	}
}

func TestVerifiedPoolPlanAndDispatch(t *testing.T) {
	pin := strings.Repeat("a", 64)
	req := executor.PoolRequest{RequestID: "job", Source: "station", Target: "other", Environment: "test-other",
		Pool: "boxes", Home: true, Args: []string{"/bin/echo", "private argument"}}
	q := req.ReceiptQuery()
	query, _ := json.Marshal(executor.PoolVerification{Verify: 1, Query: q})
	r := executor.PoolReceipt{Version: 1, PoolReceiptQuery: q, State: "missing"}
	good, _ := json.Marshal(executor.PoolVerifiedReply{Receipt: r, Receiver: executor.PoolReceiver{FleetSHA256: pin}})
	raw, _ := json.Marshal(r)
	for _, tc := range []struct {
		mode  string
		reply []byte
		block string
		want  int
	}{
		{"unsupported", nil, "receiver_unsupported", 0},
		{"legacy", raw, "receiver_unconfirmed", 3},
		{"incomplete", good[:len(good)-1], "receiver_unconfirmed", 3},
		{"different", bytes.Replace(good, []byte(pin), bytes.Repeat([]byte("d"), 64), 1), "receiver_mismatch", 3},
		{"valid", good, "", 0},
	} {
		t.Run(tc.mode, func(t *testing.T) {
			h := admissionHome(t, "ordinary")
			path := filepath.Join(h, "ssh")
			b, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			script := string(b)
			if tc.mode != "unsupported" {
				script = strings.Replace(script, `"pool_admission":1`, `"pool_admission":1,"pool_verification":1`, 1)
			}
			const hook = `'"$HOME/.local/bin/fleet" pool-admit')`
			const respond = `
    printf '%s\n' "$request" >>"$HOME/frames"
    printf '%s\n' "$TEST_REPLY"
    read -r payload || :
    [ -n "$payload" ] || exit 2
    [ -f "$RECORD" ] || exit 46
    printf '%s\n' "$payload" >>"$HOME/delivered"
    exit 7
`
			script = strings.Replace(script, hook, hook+respond, 1)
			if err := os.WriteFile(path, []byte(script), 0700); err != nil {
				t.Fatal(err)
			}
			t.Setenv("TEST_REPLY", string(tc.reply))
			base := []string{"run", "--machine", "other", "--require-handshake", "--request-id", "job", "--home", "--receiver-sha256", pin}
			dry := append(append([]string{}, base...), "--dry-run", "--")
			var out, diag bytes.Buffer
			if code := run(append(dry, req.Args...), &out, &diag); code != tc.want {
				t.Fatal(code, diag.String(), out.String())
			}
			var plan struct {
				Target           string
				Receiver         *executor.PoolReceiver
				Receipt          *executor.PoolReceipt
				HandshakeChecked bool
			}
			if err := json.Unmarshal(out.Bytes(), &plan); err != nil {
				t.Fatal(err, out.String())
			}
			if tc.block != "" {
				if plan.Target != "" || plan.Receiver != nil || plan.Receipt != nil || plan.HandshakeChecked ||
					!strings.Contains(out.String(), tc.block) {
					t.Fatal("false acceptance", out.String())
				}
			} else if plan.Target != "other" || plan.Receiver == nil || plan.Receiver.FleetSHA256 != pin ||
				!plan.HandshakeChecked || plan.Receipt == nil || plan.Receipt.PoolReceiptQuery != q {
				t.Fatal(out.String())
			}
			if _, err := readPoolSend(h, "job"); !os.IsNotExist(err) {
				t.Fatal(err)
			}
			if _, err := os.Stat(filepath.Join(h, "delivered")); !os.IsNotExist(err) {
				t.Fatal(err)
			}
			args := append(append(base, "--"), req.Args...)
			if code := run(args, io.Discard, io.Discard); code != 3 && tc.block != "" || code != 7 && tc.block == "" {
				t.Fatal("dispatch", code)
			}
			frames, _ := os.ReadFile(filepath.Join(h, "frames"))
			if tc.mode == "unsupported" {
				if len(frames) != 0 {
					t.Fatal("probed unsupported receiver")
				}
			} else if !bytes.Equal(frames, bytes.Repeat(append(bytes.Clone(query), '\n'), 2)) {
				t.Fatal("unexpected admission payload", string(frames))
			}
			payload, _ := os.ReadFile(filepath.Join(h, "delivered"))
			if tc.block != "" {
				if _, err := readPoolSend(h, "job"); !os.IsNotExist(err) || len(payload) != 0 {
					t.Fatal("reservation or command despite refusal")
				}
			} else {
				expected, _ := json.Marshal(req)
				record, err := readPoolSend(h, "job")
				if err != nil || record.Query != q || !bytes.Equal(payload, append(expected, '\n')) ||
					run(args, io.Discard, io.Discard) != 3 {
					t.Fatal("unexpected delivery or duplicate", err, string(payload))
				}
			}
		})
	}
}

func TestVerifiedPoolInstalledReceiver(t *testing.T) {
	h := poolHome(t, sshTestPolicy)
	p, link, _ := versionFixture(t)
	binary, err := os.ReadFile(p.self())
	if err != nil {
		t.Fatal(err)
	}
	pin := fmt.Sprintf("%x", sha256.Sum256(binary))
	repo := filepath.Join(h, "fixture")
	env := []string{"HOME=" + h, "PATH=/usr/bin:/bin:/usr/sbin:/sbin", "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null",
		"GORACE=atexit_sleep_ms=0", "SSH_ORIGINAL_COMMAND=" + sshPoolAdmit}
	git := func(args ...string) string {
		t.Helper()
		cmd := exec.Command("git", append([]string{"-C", repo}, args...)...)
		cmd.Env = env
		b, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatal(err, string(b))
		}
		return strings.TrimSpace(string(b))
	}
	if err := os.Mkdir(repo, 0700); err != nil {
		t.Fatal(err)
	}
	git("init", "-q")
	git("remote", "add", "origin", "https://example.invalid/team/project.git")
	git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture", "--allow-empty")
	checkout := executor.PoolCheckout{Dir: "fixture", Origin: "example.invalid/team/project", Head: git("rev-parse", "HEAD")}
	for _, mode := range []string{"wrong-query", "checkout", "home", "changed", "drain", "unrequested", "downgrade", "invalid-package"} {
		t.Run(mode, func(t *testing.T) {
			req := executor.PoolRequest{RequestID: mode, Source: "other", Target: "station", Pool: "boxes",
				Environment: "test-local", Home: mode == "home", Args: []string{"/bin/echo", "proof"}}
			req.DrainOutput = mode == "drain" || mode == "unrequested"
			v := executor.PoolVerification{Verify: 1, DrainOutput: mode == "drain" || mode == "downgrade"}
			if !req.Home {
				req.Checkout = &checkout
				v.Dir, v.CheckoutSHA256 = checkout.Dir, checkout.Digest()
			}
			v.Query = req.ReceiptQuery()
			if mode == "wrong-query" {
				v.CheckoutSHA256 = strings.Repeat("d", 64)
			}
			if mode == "invalid-package" {
				p.write("plugin/skills/manage/SKILL.md", []byte("altered"), 0400)
			}
			ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
			defer cancel()
			cmd := exec.CommandContext(ctx, link, "fleet-cli", "ssh-entry", "other", "station")
			cmd.Dir, cmd.Env = h, env
			input, err := cmd.StdinPipe()
			if err != nil {
				t.Fatal(err)
			}
			out, err := cmd.StdoutPipe()
			if err != nil {
				t.Fatal(err)
			}
			var stderr bytes.Buffer
			cmd.Stderr = &stderr
			if err := cmd.Start(); err != nil {
				t.Fatal(err)
			}
			if err := json.NewEncoder(input).Encode(v); err != nil {
				t.Fatal(err)
			}
			reader := bufio.NewReader(out)
			frame, err := reader.ReadBytes('\n')
			if mode == "wrong-query" || mode == "invalid-package" {
				input.Close()
				if len(frame) != 0 || err != io.EOF || cmd.Wait() == nil || cmd.ProcessState.ExitCode() != 3 {
					t.Fatal("confirmed unknown checkout or package", string(frame), err)
				}
				return
			}
			var ack executor.PoolVerifiedReply
			if err != nil || json.Unmarshal(frame, &ack) != nil || ack.Receipt.State != "missing" ||
				ack.Receipt.PoolReceiptQuery != v.Query || ack.Receiver.FleetSHA256 != pin ||
				ack.Receiver.CheckoutSHA256 != v.CheckoutSHA256 || ack.Receiver.DrainOutput != v.DrainOutput ||
				!req.Home && ack.Receiver.Head != checkout.Head ||
				req.Home && ack.Receiver.Head != "" || bytes.Contains(frame, []byte(checkout.Origin)) {
				t.Fatal("invalid acknowledgement", string(frame), err)
			}
			if mode == "changed" {
				f := filepath.Join(repo, "changed")
				if err := os.WriteFile(f, []byte("local change"), 0600); err != nil {
					t.Fatal(err)
				}
				defer os.Remove(f)
			}
			body, _ := json.Marshal(req)
			if _, err := input.Write(body); err != nil {
				t.Fatal(err)
			}
			input.Close()
			data, err := io.ReadAll(reader)
			if err != nil {
				t.Fatal(err)
			}
			err = cmd.Wait()
			if mode == "unrequested" || mode == "downgrade" {
				if err == nil || cmd.ProcessState.ExitCode() != 2 || len(data) != 0 {
					t.Fatal("accepted inconsistent output mode", err, string(data))
				}
			} else if mode == "changed" {
				if err == nil || cmd.ProcessState.ExitCode() != 3 || len(data) != 0 {
					t.Fatal("dispatched after checkout changed", err, string(data))
				}
			} else if err != nil || string(data) != "proof\n" {
				t.Fatal("failed dispatch", err, string(data), stderr.String())
			}
		})
	}
}

func TestPoolOutputDrainHandshake(t *testing.T) {
	pin := strings.Repeat("c", 64)
	req := executor.PoolRequest{RequestID: "job", Source: "station", Target: "other", Environment: "test-other",
		Pool: "boxes", Home: true, Args: []string{"/bin/echo", "argument"}, DrainOutput: true}
	q := req.ReceiptQuery()
	header, _ := json.Marshal(executor.PoolVerification{Verify: 1, Query: q, DrainOutput: true})
	body, _ := json.Marshal(req)
	for _, tc := range []struct {
		name, reason string
		version      int
		confirm      bool
		plan, code   int
	}{
		{"old", "output_drain_unsupported", 0, false, 0, 3},
		{"future", "output_drain_unsupported", 2, false, 0, 3},
		{"omitted", "receiver_mismatch", 1, false, 3, 3},
		{"confirmed", "", 1, true, 0, 7},
	} {
		t.Run(tc.name, func(t *testing.T) {
			h := admissionHome(t, "ordinary")
			path := filepath.Join(h, "ssh")
			b, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			script := strings.Replace(string(b), `"pool_admission":1`, fmt.Sprintf(`"pool_admission":1,"pool_verification":1,"pool_output_drain":%d`, tc.version), 1)
			ack, _ := json.Marshal(executor.PoolVerifiedReply{
				Receipt:  executor.PoolReceipt{Version: 1, PoolReceiptQuery: q, State: "missing"},
				Receiver: executor.PoolReceiver{FleetSHA256: pin, DrainOutput: tc.confirm},
			})
			t.Setenv("FLEET_TEST_ACK", string(ack))
			const hook = `'"$HOME/.local/bin/fleet" pool-admit')`
			script = strings.Replace(script, hook, hook+`
    printf '%s\n' "$request" >>"$HOME/frames"
    printf '%s\n' "$FLEET_TEST_ACK"
    read -r payload || :
    [ -n "$payload" ] || exit 2
    [ -s "$RECORD" ] || exit 46
    printf '%s\n' "$payload" >>"$HOME/delivered"
    exit 7
`, 1)
			if err := os.WriteFile(path, []byte(script), 0700); err != nil {
				t.Fatal(err)
			}
			base := []string{"run", "--machine", "other", "--home", "--request-id", "job", "--require-handshake", "--receiver-sha256", pin, "--drain-output"}
			var plan bytes.Buffer
			dry := append(append([]string{}, base...), "--dry-run", "--")
			if code := run(append(dry, req.Args...), &plan, io.Discard); code != tc.plan {
				t.Fatal(code, plan.String())
			}
			var result struct {
				Target           string
				Receiver         *executor.PoolReceiver
				Receipt          *executor.PoolReceipt
				HandshakeChecked bool
			}
			if err := json.Unmarshal(plan.Bytes(), &result); err != nil {
				t.Fatal(err)
			}
			if tc.confirm {
				if result.Target != "other" || !result.HandshakeChecked || result.Receiver == nil || !result.Receiver.DrainOutput || result.Receipt == nil || result.Receipt.PoolReceiptQuery != q {
					t.Fatal(plan.String())
				}
			} else if result.Target != "" || result.Receiver != nil || result.Receipt != nil || !strings.Contains(plan.String(), tc.reason) {
				t.Fatal(plan.String())
			}
			if _, err := readPoolSend(h, "job"); !os.IsNotExist(err) {
				t.Fatal("plan reserved job", err)
			}
			if code := run(append(append(base, "--"), req.Args...), io.Discard, io.Discard); code != tc.code {
				t.Fatal("dispatch", code)
			}
			sent, _ := os.ReadFile(filepath.Join(h, "delivered"))
			frames, _ := os.ReadFile(filepath.Join(h, "frames"))
			record, err := readPoolSend(h, "job")
			if tc.version != 1 {
				if len(frames) != 0 {
					t.Fatal("probed unsupported receiver")
				}
			} else if !bytes.Equal(frames, bytes.Repeat(append(bytes.Clone(header), '\n'), 2)) {
				t.Fatal(string(frames))
			}
			if tc.confirm {
				if err != nil || record.Query != q || !bytes.Equal(sent, append(bytes.Clone(body), '\n')) {
					t.Fatal("bad delivery", err, string(sent))
				}
			} else if !os.IsNotExist(err) || len(sent) != 0 {
				t.Fatal("sent despite failure", err)
			}
		})
	}
}

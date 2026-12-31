//go:build unix

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"fleet/executor"
	"fleet/internal/fleet"
)

func TestPoolAdmissionRequired(t *testing.T) {
	h := preflightHome(t, "ordinary")
	var out, diag bytes.Buffer
	for _, invalid := range [][]string{
		{"--machine", "other", "--require-handshake"},
		{"--machine", "other", "--request-id", "job", "--require-handshake", "--require-handshake"},
		{"--pool", "cloud", "--request-id", "job", "--require-handshake"},
	} {
		args := append([]string{"run"}, invalid...)
		if code := run(append(args, "--home", "--", "/bin/true"), io.Discard, io.Discard); code != 2 {
			t.Fatal(args, code)
		}
	}
	for _, selector := range [][]string{{"--machine", "other"}, {"--pool", "boxes"}} {
		base := append([]string{"run", "--home", "--request-id", "job", "--require-handshake"}, selector...)
		out.Reset()
		if code := run(append(base, "--dry-run", "--", "/bin/true"), &out, &diag); code != 0 || !strings.Contains(out.String(), "handshake_unsupported") || strings.Contains(out.String(), `"target":`) {
			t.Fatal(code, out.String(), diag.String())
		}
		if code := run(append(base, "--", "/bin/true"), &out, &diag); code != 3 {
			t.Fatal(code, out.String(), diag.String())
		}
	}
	if _, err := readPoolSend(h, "job"); !os.IsNotExist(err) {
		t.Fatal("unexpected reservation", err)
	}
	for _, name := range []string{"reads", "calls"} {
		if _, err := os.Stat(filepath.Join(h, name)); !os.IsNotExist(err) {
			t.Fatal(name, err)
		}
	}
	// With the policy in force a pool may use another authorized member.
	path := filepath.Join(filepath.Dir(fleet.NativePath(h)), "machine-pools.json")
	cfg := `{"pools":{"mixed":{"members":["other","station"],"strategy":"priority"}},"runFrom":{"other":["station"]}}`
	if err := os.WriteFile(path, []byte(cfg), 0600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", h+":/usr/bin:/bin:/usr/sbin:/sbin")
	out.Reset()
	args := []string{"run", "--pool", "mixed", "--home", "--request-id", "job", "--require-handshake", "--dry-run", "--", "/bin/true"}
	if code := run(args, &out, &diag); code != 0 || !strings.Contains(out.String(), `"target":"station"`) || !strings.Contains(out.String(), "handshake_unsupported") {
		t.Fatal(code, out.String(), diag.String())
	}
}

func TestPoolAdmissionPlanIsReadOnly(t *testing.T) {
	for _, version := range []string{"1", "2"} {
		t.Run(version, func(t *testing.T) {
			h := admissionHome(t, "ordinary")
			path := filepath.Join(h, "ssh")
			orig, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			script := strings.Replace(string(orig), `"pool_admission":1`, `"pool_admission":`+version, 1)
			if err := os.WriteFile(path, []byte(script), 0700); err != nil {
				t.Fatal(err)
			}
			args := []string{"run", "--machine", "other", "--require-handshake", "--wait-ready", "8", "--home", "--request-id", "job", "--dry-run", "--", "/bin/true"}
			var out, diag bytes.Buffer
			if code := run(args, &out, &diag); code != 0 {
				t.Fatal(code, diag.String())
			}
			reads, _ := os.ReadFile(filepath.Join(h, "reads"))
			queries, _ := os.ReadFile(filepath.Join(h, "queries"))
			if version == "1" {
				if string(reads) != "r" || !strings.Contains(out.String(), `"poolAdmission":1`) ||
					!strings.Contains(out.String(), `"handshakeChecked":true`) || !strings.Contains(out.String(), `"state":"missing"`) {
					t.Fatal(out.String())
				}
				var plan struct{ Receipt executor.PoolReceipt }
				if json.Unmarshal(out.Bytes(), &plan) != nil || !plan.Receipt.Valid() {
					t.Fatal("invalid receipt", out.String())
				}
				q, _ := json.Marshal(plan.Receipt.PoolReceiptQuery)
				if !bytes.Equal(queries, append(q, '\n')) {
					t.Fatal("unexpected work data or changed query", string(queries))
				}
			} else if len(reads)+len(queries) != 0 || !strings.Contains(out.String(), "handshake_unsupported") || strings.Contains(out.String(), `"target":`) {
				t.Fatal(out.String())
			}
			if _, err := os.Stat(filepath.Join(h, "calls")); !os.IsNotExist(err) {
				t.Fatal("unexpected delivery", err)
			}
			if _, err := readPoolSend(h, "job"); !os.IsNotExist(err) {
				t.Fatal(err)
			}
		})
	}
}

func TestPoolAdmissionPlanChecksBothCommands(t *testing.T) {
	for _, tc := range []struct {
		read, admission, wait string
		probes                int
		blocker               string
	}{
		{"ordinary", "refused", "5", 1, "handshake_unconfirmed"},
		{"ordinary", "partial", "5", 1, "handshake_unconfirmed"},
		{"ordinary", "invalid", "5", 1, "handshake_unconfirmed"},
		{"ordinary", "slow", "1", 1, "handshake_unconfirmed"},
		{"ordinary", "lost", "", 1, "handshake_unconfirmed"},
		{"ordinary", "always", "5", 2, "handshake_unconfirmed"},
		{"ordinary", "lost", "5", 2, ""},
		{"ordinary", "reserved", "5", 1, "receipt_reserved"},
		{"ordinary", "policy", "5", 1, "route_changed"},
		{"ordinary", "mismatched", "5", 1, "handshake_unconfirmed"},
		{"refused", "ordinary", "5", 0, "receipt_unconfirmed"},
		{"reserved", "ordinary", "5", 0, "receipt_reserved"},
		{"poisoned", "ordinary", "5", 0, "sender_record_unconfirmed"},
	} {
		t.Run(tc.read+"-"+tc.admission+"-"+tc.wait, func(t *testing.T) {
			h := admissionHome(t, tc.read)
			t.Setenv("ADMISSION_MODE", tc.admission)
			args := []string{"run", "--pool", "boxes", "--require-handshake", "--dry-run", "--home", "--request-id", "job"}
			if tc.wait != "" {
				args = append(args, "--wait-ready", tc.wait)
			}
			var out, diag bytes.Buffer
			code := run(append(args, "--", "/bin/echo", "never transmit"), &out, &diag)
			var plan struct {
				fleet.PoolReport
				HandshakeChecked bool `json:"handshakeChecked"`
			}
			if json.Unmarshal(out.Bytes(), &plan) != nil || len(plan.Members) != 1 {
				t.Fatal(code, out.String(), diag.String())
			}
			if tc.blocker != "" {
				if code != 3 || plan.Target != "" || plan.HandshakeChecked ||
					strings.Join(plan.Members[0].Blockers, ",") != tc.blocker || strings.Contains(out.String(), `"receipt":`) {
					t.Fatal(code, out.String(), diag.String())
				}
			} else if code != 0 || plan.Target != "other" || !plan.HandshakeChecked {
				t.Fatal(code, out.String(), diag.String())
			}
			data, _ := os.ReadFile(filepath.Join(h, "queries"))
			if bytes.Count(data, []byte("\n")) != tc.probes || bytes.Contains(data, []byte("never transmit")) || bytes.Contains(data, []byte("args")) {
				t.Fatal("unexpected queries", string(data))
			}
			if _, err := os.Stat(filepath.Join(h, "calls")); !os.IsNotExist(err) {
				t.Fatal("unexpected execution", err)
			}
			if _, err := readPoolSend(h, "job"); tc.read != "poisoned" && !os.IsNotExist(err) {
				t.Fatal("unexpected reservation", err)
			}
		})
	}
}

func TestPoolAdmissionLegacyPlanOnlyReadsReceipt(t *testing.T) {
	h := admissionHome(t, "ordinary")
	var out, diag bytes.Buffer
	args := []string{"run", "--machine", "other", "--request-id", "job", "--home", "--dry-run", "--", "/bin/true"}
	if code := run(args, &out, &diag); code != 0 || !strings.Contains(out.String(), `"target":"other"`) ||
		strings.Contains(out.String(), "handshakeChecked") {
		t.Fatal(code, out.String(), diag.String())
	}
	if reads, err := os.ReadFile(filepath.Join(h, "reads")); err != nil || string(reads) != "r" {
		t.Fatal("no recovery check", err)
	}
	if _, err := os.Stat(filepath.Join(h, "queries")); !os.IsNotExist(err) {
		t.Fatal("unexpected admission", err)
	}
}

func TestPoolAdmissionReceiver(t *testing.T) {
	for _, mode := range []string{"altered", "pipelined", "empty", "duplicate", "truncated", "long", "revoked", "blocked", "deadline", "valid"} {
		t.Run(mode, func(t *testing.T) {
			h := poolHome(t, sshTestPolicy)
			inv, err := fleet.ActiveInventory(h)
			if err != nil {
				t.Fatal(err)
			}
			c, err := fleet.LoadMachinePools(h, *inv)
			if err != nil {
				t.Fatal(err)
			}
			s := fleet.Snapshot{Inventory: *inv}
			req := executor.PoolRequest{RequestID: "probe", Source: "other", Target: "station", Pool: "boxes", Environment: "test-local", Home: true, Args: []string{"/bin/sh", "-c", "echo ok >>performed"}}
			q := req.ReceiptQuery()
			head, _ := json.Marshal(q)
			if mode == "altered" {
				req.Args[2] = "echo changed >>performed"
			}
			body, _ := json.Marshal(req)
			switch mode {
			case "duplicate":
				head = append([]byte(`{"pool":"boxes",`), head[1:]...)
			case "truncated":
				body = body[:len(body)-1]
			case "empty":
				body = nil
			case "long":
				body = bytes.Repeat([]byte("X"), executor.PoolRequestLimit+1)
			case "pipelined":
				head = append(append(head, '\n'), body...)
			}
			var out, diag bytes.Buffer
			reader, writer := io.Pipe()
			defer writer.Close()
			defer reader.Close()
			ack := make(chan struct{}, 1)
			lifetime := 5 * time.Second
			if mode == "deadline" {
				lifetime = 250 * time.Millisecond
			}
			end := make(chan int, 1)
			go func() {
				end <- readPoolAdmission(h, s, c, "other", reader, admissionAck{&out, ack}, &diag, lifetime)
			}()
			if mode == "blocked" {
				writer.Close()
			} else {
				if _, err := writer.Write(append(head, '\n')); err != nil {
					t.Fatal(err)
				}
				if mode != "duplicate" && mode != "pipelined" {
					select {
					case <-ack:
					case <-time.After(4 * time.Second):
						t.Fatal("missing reply")
					}
					if mode == "revoked" {
						path := filepath.Join(filepath.Dir(fleet.NativePath(h)), "machine-pools.json")
						if err := os.WriteFile(path, []byte(`{"pools":{}}`), 0600); err != nil {
							t.Fatal(err)
						}
					}
					if mode != "deadline" {
						_, _ = writer.Write(body)
						writer.Close()
					}
				}
			}
			select {
			case code := <-end:
				if (mode == "valid") != (code == 0) {
					t.Fatal(code, diag.String(), out.String())
				}
			case <-time.After(3 * time.Second):
				t.Fatal("reader stuck")
			}
			data, err := os.ReadFile(filepath.Join(h, "performed"))
			if mode == "valid" {
				if string(data) != "ok\n" {
					t.Fatal(string(data))
				}
			} else if !os.IsNotExist(err) {
				t.Fatal("unexpected effect", err)
			}
			e, err := poolExecutor(s)
			if err != nil {
				t.Fatal(err)
			}
			result, err := e.ReadPoolReceipt(q)
			if err != nil || mode == "valid" && result.State != "completed" || mode != "valid" && result.State != "missing" {
				t.Fatal(result.State, err)
			}
		})
	}
}

type admissionAck struct {
	out io.Writer
	ack chan struct{}
}

func (w admissionAck) Write(p []byte) (int, error) {
	n, err := w.out.Write(p)
	select {
	case w.ack <- struct{}{}:
	default:
	}
	return n, err
}

func admissionHome(t *testing.T, mode string) string {
	t.Helper()
	h := preflightHome(t, mode)
	path := filepath.Join(h, "ssh")
	original, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	script := strings.Replace(string(original), `"heavy_jobs":0`, `"pool_admission":1,"heavy_jobs":0`, 1)
	const hook = `'"$HOME/.local/bin/fleet" pool-exec')`
	// Never accept an executable body without a prior durable reservation.
	const admission = `'"$HOME/.local/bin/fleet" pool-admit')
    printf '%s\n' "$request" >>"$HOME/queries"
    printf a >>"$HOME/probe-count"
    read -r probes <"$HOME/probe-count" || :
    state='"state":"missing"'
    case "${ADMISSION_MODE-$MODE}:$probes" in
      lost:a|always:*|lost-partial:a) printf 'ssh private https://example.invalid/check\n' >&2; exit 255 ;;
      slow:a) exec /bin/sleep 15 ;;
      refused:a) exit 3 ;;
      partial:a|lost-partial:aa) printf '{'; exit 255 ;;
      invalid:a) printf 'oops\n'; exit 0 ;;
      policy:a) printf '{}' >"$POOL_PATH" ;;
      reserved:a) state='"state":"uncertain","reservedAt":"2026-12-29T15:00:00Z"' ;;
      mismatched:a) request=$(/usr/bin/printf '%s' "$request" | /usr/bin/sed 's/"job"/"else"/') ;;
    esac
    /usr/bin/printf '{"version":1,%s,%s\n' "$state" "${request#?}"
    read -r body || :
    [ -n "$body" ] || exit 3
    [ -s "$RECORD" ] || exit 44
    printf '%s\n' "$body" >>"$HOME/calls"
    case "$MODE" in
      after) exit 255 ;;
      long) /bin/sleep 2 ;;
    esac
    printf 'first\nsecond'
    printf 'diagnostic\n' >&2
    exit 7 ;;
`
	script = strings.Replace(script, hook, admission+hook, 1)
	if err := os.WriteFile(path, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	p, err := poolSendPath(h, "job", true)
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("RECORD", p)
	return h
}

func TestPoolAdmissionNeverReplays(t *testing.T) {
	for _, tc := range []struct {
		mode                    string
		wait                    string
		code, reads, executions int
	}{
		{"normal", "5", 7, 1, 1}, {"lost", "5", 7, 2, 1}, {"lost", "", 3, 1, 0},
		{"always", "5", 3, 2, 0}, {"partial", "5", 3, 1, 0}, {"refused", "5", 3, 1, 0},
		{"invalid", "5", 3, 1, 0}, {"reserved", "5", 3, 1, 0}, {"mismatched", "5", 3, 1, 0},
		{"policy", "5", 3, 1, 0}, {"slow", "1", 3, 1, 0}, {"after", "5", 255, 1, 1},
		{"long", "1", 7, 1, 1}, {"lost-partial", "5", 3, 2, 0},
	} {
		t.Run(tc.mode+"-"+tc.wait, func(t *testing.T) {
			h := admissionHome(t, tc.mode)
			args := []string{"run", "--machine", "other", "--home", "--request-id", "job"}
			if tc.mode != "normal" {
				args = append(args, "--require-handshake")
			}
			if tc.wait != "" {
				args = append(args, "--wait-ready", tc.wait)
			}
			args = append(args, "--", "/bin/echo", "case data")
			var out, diag bytes.Buffer
			start := time.Now()
			if got := run(args, &out, &diag); got != tc.code {
				t.Fatalf("exit %d, out %q, err %q", got, out.String(), diag.String())
			}
			if tc.mode == "slow" && time.Since(start) > 5*time.Second {
				t.Fatal("deadline lost")
			}
			// Inspect the first invocation before a duplicate can supply the receipt hint.
			message := diag.String()
			noReply := tc.code == 3 && (tc.mode == "always" || tc.mode == "lost")
			if strings.Contains(message, "ssh_255_no_reply") != noReply || strings.Contains(message, "case data") ||
				strings.Contains(message, "ssh private") || strings.Contains(message, "https://") {
				t.Fatal("wrong or unsafe admission diagnostic", message)
			}
			if tc.code == 3 {
				reason := "handshake_unconfirmed"
				switch tc.mode {
				case "reserved":
					reason = "receipt_reserved"
				case "policy":
					reason = "route_changed"
				}
				if !strings.Contains(message, reason) || !strings.Contains(message, "Comando por enviar.") ||
					strings.Contains(message, "→") {
					t.Fatal("missing pre-dispatch reason", message)
				}
			}
			if tc.code == 255 && (!strings.Contains(message, "fleet pool receipt job --json") ||
				!strings.Contains(message, "Não repitas o envio.") || strings.Contains(message, "Comando por enviar")) {
				t.Fatal("missing recovery guidance after delivery", message)
			}
			queries, _ := os.ReadFile(filepath.Join(h, "queries"))
			lines := bytes.Split(queries, []byte("\n"))
			if len(lines)-1 != tc.reads || bytes.Contains(queries, []byte("case data")) || bytes.Contains(queries, []byte("args")) {
				t.Fatal("bad negotiation", string(queries))
			}
			if tc.reads == 2 && !bytes.Equal(lines[0], lines[1]) {
				t.Fatal("query changed")
			}
			calls, _ := os.ReadFile(filepath.Join(h, "calls"))
			record, err := readPoolSend(h, "job")
			if bytes.Count(calls, []byte("\n")) != tc.executions || (tc.executions == 0 && !os.IsNotExist(err)) || (tc.executions == 1 && err != nil) {
				t.Fatal("dispatch or tombstone", string(calls), err)
			}
			if tc.executions == 1 {
				q, _ := json.Marshal(record.Query)
				if !bytes.HasPrefix(queries, q) || !bytes.Contains(calls, []byte("case data")) {
					t.Fatal("wrong request")
				}
				var duplicate bytes.Buffer
				if run(args, &out, &duplicate) != 3 || !strings.Contains(duplicate.String(), "request_reserved") ||
					!strings.Contains(duplicate.String(), "fleet pool receipt job --json") {
					t.Fatal("duplicate not diagnosed", duplicate.String())
				}
				again, _ := os.ReadFile(filepath.Join(h, "queries"))
				if !bytes.Equal(again, queries) {
					t.Fatal("duplicate reached receiver")
				}
			}
			if tc.code == 7 && (out.String() != "first\nsecond" || !strings.Contains(diag.String(), "diagnostic\n")) {
				t.Fatal(out.String(), diag.String())
			}
			if tc.code != 7 && out.Len() != 0 {
				t.Fatal("preflight leaked output")
			}
			if _, err := os.Stat(filepath.Join(h, "reads")); !os.IsNotExist(err) {
				t.Fatal("fallback to separate connection")
			}
		})
	}
}

func TestPoolAdmissionUnconfirmedSender(t *testing.T) {
	h := admissionHome(t, "normal")
	if err := os.WriteFile(os.Getenv("RECORD"), []byte("private-corrupt-entry"), 0600); err != nil {
		t.Fatal(err)
	}
	args := []string{"run", "--machine", "other", "--home", "--request-id", "job", "--require-handshake", "--", "/bin/true"}
	var out, diag bytes.Buffer
	if code := run(args, &out, &diag); code != 3 || out.Len() != 0 ||
		!strings.Contains(diag.String(), "sender_record_unconfirmed") ||
		strings.Contains(diag.String(), "request_reserved") || strings.Contains(diag.String(), "private-corrupt-entry") {
		t.Fatal(code, out.String(), diag.String())
	}
	if r := command(t, 5, "pool", "receipt", "job"); r.Reasons[0].Code != "sender_record_unconfirmed" || r.Data != nil {
		t.Fatal(r)
	}
	for _, file := range []string{"calls", "queries", "reads", "probes"} {
		if _, err := os.Stat(filepath.Join(h, file)); !os.IsNotExist(err) {
			t.Fatal("reached receiver", file, err)
		}
	}
}

func TestPoolAdmissionCancelledAfterReservation(t *testing.T) {
	// Stop at the final guard with the actual sender record, without racing
	// a signal against a filesystem write. The fake peer has received no body.
	h, id := waitReceiptHome(t, "pending")
	inv, err := fleet.ActiveInventory(h)
	if err != nil || inv == nil {
		t.Fatal(err)
	}
	pools, err := fleet.LoadMachinePools(h, *inv)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if err := poolDispatchGuard(ctx, h, *inv, pools, ""); err == nil || err.Error() != "Espera interrompida. Comando por enviar." {
		t.Fatal("untracked cancellation", err)
	}
	err = poolDispatchGuard(ctx, h, *inv, pools, id)
	if err == nil || !strings.Contains(err.Error(), "Espera interrompida. Comando por enviar.") ||
		!strings.Contains(err.Error(), "ID reservado nesta origem") || !strings.Contains(err.Error(), "request_reserved") ||
		!strings.Contains(err.Error(), "fleet pool receipt "+id+" --json") || !strings.Contains(err.Error(), "Não repitas o envio.") {
		t.Fatal("lost sender reservation", err)
	}
	if r := command(t, 5, "pool", "receipt", "unknown"); r.Reasons[0].Code != "request_not_found" || r.Data != nil {
		t.Fatal(r)
	}
	if r := command(t, 5, "pool", "receipt", id); r.Reasons[0].Code != "result_uncertain" || r.Data.(map[string]any)["state"] != "missing" {
		t.Fatal(r)
	}
	t.Setenv("MODE", "twice")
	if r := command(t, 5, "pool", "receipt", id); r.Reasons[0].Code != "receipt_unconfirmed" || r.Data != nil {
		t.Fatal(r)
	}
	var diag bytes.Buffer
	if code := run([]string{"run", "--pool", "boxes", "--home", "--require-handshake", "--request-id", id, "--", "private-argument"},
		io.Discard, &diag); code != 3 || !strings.Contains(diag.String(), "request_reserved") ||
		strings.Contains(diag.String(), "private-argument") {
		t.Fatal(code, diag.String())
	}
	if reads, err := os.ReadFile(filepath.Join(h, "reads")); err != nil || string(reads) != "rr" {
		t.Fatal(string(reads), err)
	}
	if _, err := os.Stat(filepath.Join(h, "calls")); !os.IsNotExist(err) {
		t.Fatal("unexpected dispatch", err)
	}
}

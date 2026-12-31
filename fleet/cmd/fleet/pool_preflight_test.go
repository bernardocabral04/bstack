package main

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"fleet/executor"
	"fleet/internal/fleet"
)

func preflightHome(t *testing.T, mode string) string {
	t.Helper()
	h := waitHome(t, mode)
	path := filepath.Join(h, "ssh")
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	const hook = `'"$HOME/.local/bin/fleet" pool-exec')`
	handler := `'"$HOME/.local/bin/fleet" pool-receipt')
	printf r >>"$HOME/reads"
	read -r reads < "$HOME/reads" || :
	state='"state":"missing"'
	case "$MODE:$reads" in
	 lost:r|always:*) exit 255 ;;
	 policy:r) printf '{}' > "$POOL_PATH"; exit 255 ;;
	 partial:r) printf '{'; exit 255 ;;
	 invalid:r) printf '{}'; exit 0 ;;
	 reserved:r) state='"state":"uncertain","reservedAt":"2026-12-29T15:00:00Z"' ;;
	 refused:r) exit 3 ;;
	 poisoned:r) printf 'x' > "$RECORD"; exit 255 ;;
	esac
	/usr/bin/printf '{"version":1,%s,%s\n' "$state" "${request#?}"
	exit 0 ;;
`
	if err := os.WriteFile(path, []byte(strings.Replace(string(b), hook, handler+hook, 1)), 0700); err != nil {
		t.Fatal(err)
	}
	return h
}

func TestPoolReceiptPreflight(t *testing.T) {
	for _, tc := range []struct {
		mode           string
		code           int
		reads, blocker string
	}{
		{"reconnect", 0, "r", ""}, {"lost", 0, "rr", ""}, {"always", 3, "rr", "receipt_unconfirmed"},
		{"partial", 3, "r", "receipt_unconfirmed"}, {"invalid", 3, "r", "receipt_unconfirmed"},
		{"refused", 3, "r", "receipt_unconfirmed"}, {"reserved", 3, "r", "receipt_reserved"},
		{"missing", 0, "", "unconfirmed"}, {"retry", 0, "", "slots"},
	} {
		t.Run(tc.mode, func(t *testing.T) {
			h := preflightHome(t, tc.mode)
			args := []string{"run", "--machine", "other", "--request-id", "before", "--home", "--wait-ready", "15", "--dry-run", "--", "/bin/true"}
			var stdout, stderr bytes.Buffer
			var report struct {
				fleet.PoolReport
				Receipt *executor.PoolReceipt `json:"receipt"`
			}
			if code := run(args, &stdout, &stderr); code != tc.code || json.Unmarshal(stdout.Bytes(), &report) != nil ||
				len(report.Members) != 1 || tc.code == 0 && stderr.Len() != 0 {
				t.Fatalf("status=%d stdout=%s stderr=%s", code, stdout.String(), stderr.String())
			}
			if tc.blocker != "" {
				if report.Target != "" || report.Receipt != nil || strings.Join(report.Members[0].Blockers, ",") != tc.blocker {
					t.Fatal(report)
				}
			} else if report.Target != "other" || report.Receipt == nil || report.Receipt.State != "missing" {
				t.Fatal(report)
			}
			if reads, _ := os.ReadFile(filepath.Join(h, "reads")); string(reads) != tc.reads {
				t.Fatal("receipt reads", string(reads))
			}
			wantProbes := "p"
			if tc.mode == "reconnect" || tc.mode == "missing" {
				wantProbes = "pp"
			}
			if probes, _ := os.ReadFile(filepath.Join(h, "probes")); string(probes) != wantProbes {
				t.Fatal("probes", string(probes))
			}
			if _, err := readPoolSend(h, "before"); !os.IsNotExist(err) {
				t.Fatal("plan reserved request", err)
			}
			if _, err := os.Stat(filepath.Join(h, "calls")); !os.IsNotExist(err) {
				t.Fatal("unexpected dispatch", err)
			}
		})
	}
}

func TestPoolReceiptPreflightNeverResends(t *testing.T) {
	for _, tc := range []struct {
		mode  string
		wait  bool
		code  int
		reads string
		sends int
	}{
		{"lost", true, 255, "rr", 1}, {"lost", false, 3, "r", 0}, {"always", true, 3, "rr", 0},
		{"policy", true, 3, "r", 0}, {"poisoned", true, 3, "r", 0}, {"partial", true, 3, "r", 0},
		{"reserved", true, 3, "r", 0}, {"ordinary", true, 255, "r", 1},
	} {
		t.Run(tc.mode, func(t *testing.T) {
			h := preflightHome(t, tc.mode)
			record, err := poolSendPath(h, "job", true)
			if err != nil {
				t.Fatal(err)
			}
			t.Setenv("RECORD", record)
			args := []string{"run", "--machine", "other", "--home", "--request-id", "job"}
			if tc.wait {
				args = append(args, "--wait-ready", "8")
			}
			args = append(args, "--", "/bin/true")
			var errOut bytes.Buffer
			if code := run(args, io.Discard, &errOut); code != tc.code {
				t.Fatal(code, errOut.String())
			}
			if tc.code == 3 {
				reason := "receipt_unconfirmed"
				switch tc.mode {
				case "reserved":
					reason = "receipt_reserved"
				case "policy":
					reason = "route_changed"
				case "poisoned":
					reason = "sender_record_unconfirmed"
				}
				if !strings.Contains(errOut.String(), reason) || strings.Contains(errOut.String(), "ssh_255_no_reply") {
					t.Fatal("wrong receipt-read diagnosis", errOut.String())
				}
			}
			if reads, _ := os.ReadFile(filepath.Join(h, "reads")); string(reads) != tc.reads {
				t.Fatal("reads", string(reads))
			}
			calls, _ := os.ReadFile(filepath.Join(h, "calls"))
			if bytes.Count(calls, []byte("\n")) != tc.sends {
				t.Fatal("wrong number of sends", string(calls))
			}
			if _, err := readPoolSend(h, "job"); (err == nil) != (tc.sends == 1) {
				t.Fatal("sender record", err)
			}
		})
	}
}

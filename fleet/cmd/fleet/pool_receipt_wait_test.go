package main

import (
	"bytes"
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

func waitReceiptHome(t *testing.T, mode string) (string, string) {
	t.Helper()
	h := waitHome(t, mode)
	inv, err := fleet.ActiveInventory(h)
	if err != nil {
		t.Fatal(err)
	}
	const id = "linked-255"
	q := (executor.PoolRequest{RequestID: id, Home: true, Source: "station", Target: "other",
		Environment: "test-other", Pool: "boxes", Args: []string{"private-argument"}}).ReceiptQuery()
	if err := reservePoolSend(h, *inv, q); err != nil {
		t.Fatal(err)
	}
	script := `#!/bin/sh
set -eu
while [ "$1" != "--" ]; do shift; done
[ "$2" = other.invalid ] && [ "$#" = 3 ] || exit 2
if [ "$3" != '"$HOME/.local/bin/fleet" pool-receipt' ]; then
 printf x >>"$HOME/calls"
 exit 255
fi
read -r request || :
case "$request" in *private-argument*) exit 7;; esac
printf r >>"$HOME/reads"
read -r count < "$HOME/reads" || :
stamp="2026-12-29T15:00:00Z"
state=completed
case "$MODE:$count" in
  reconnect:r|twice:r|twice:rr|second-loss:r|second-loss:rrr) exit 255 ;;
  timeout:*) exec /bin/sleep 15 ;;
  bad:r) printf '{}'; exit 0 ;;
  partial:r) printf '{'; exit 255 ;;
  oversize:r) /usr/bin/printf '%09999d' 1; exit 255 ;;
  missing:r|pending:*) state=missing ;;
  regression:rr) state=missing ;;
  earlier:rr) stamp="2026-12-29T14:00:00Z" ;;
  policy:r) printf '{}' > "$POOL_PATH" ;;
  replace:r) printf '{}' > "$RECORD" ;;
  late:r|earlier:r|regression:r|second-loss:rr) state=uncertain ;;
  refused:r) state=refused ;;
esac
case "$state" in
 missing) fields='"state":"missing"' ;;
 uncertain) fields='"state":"uncertain","reservedAt":"'$stamp'"' ;;
 *) fields='"state":"'$state'","exitCode":255,"reservedAt":"'$stamp'","finishedAt":"2026-12-29T15:00:02Z"' ;;
esac
/usr/bin/printf '{"version":1,%s,%s\n' "$fields" "${request#?}"
`
	if err := os.WriteFile(filepath.Join(h, "ssh"), []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	record, err := poolSendPath(h, id, false)
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("RECORD", record)
	return h, id
}

func TestPoolReceiptWaitOnlyReads(t *testing.T) {
	for _, tc := range []struct {
		mode          string
		code          int
		reason, reads string
	}{
		{"late", 0, "", "rr"}, {"missing", 0, "", "rr"}, {"reconnect", 0, "", "rr"},
		{"twice", 5, "receipt_unconfirmed", "rr"}, {"second-loss", 5, "receipt_unconfirmed", "rrr"},
		{"bad", 5, "receipt_unconfirmed", "r"}, {"earlier", 5, "receipt_unconfirmed", "rr"},
		{"partial", 5, "receipt_unconfirmed", "r"}, {"oversize", 5, "receipt_unconfirmed", "r"},
		{"regression", 5, "receipt_unconfirmed", "rr"}, {"policy", 5, "route_changed", "r"},
		{"replace", 5, "sender_record_unconfirmed", "r"}, {"refused", 3, "execution_refused", "r"},
	} {
		t.Run(tc.mode, func(t *testing.T) {
			h, id := waitReceiptHome(t, tc.mode)
			var out, stderr bytes.Buffer
			var r result
			if code := run([]string{"pool", "receipt", id, "--json", "--wait", "10"}, &out, &stderr); code != tc.code ||
				json.Unmarshal(out.Bytes(), &r) != nil || stderr.Len() != 0 {
				t.Fatal(code, out.String(), stderr.String())
			}
			if tc.reason == "" {
				m, ok := r.Data.(map[string]any)
				if !ok || m["state"] != "completed" || m["exitCode"] != float64(255) || m["requestId"] != id {
					t.Fatal(r)
				}
			} else if len(r.Reasons) != 1 || r.Reasons[0].Code != tc.reason || tc.code == 5 && r.Data != nil {
				t.Fatal(r)
			}
			if reads, err := os.ReadFile(filepath.Join(h, "reads")); err != nil || string(reads) != tc.reads {
				t.Fatal(err, string(reads))
			}
			if _, err := os.Stat(filepath.Join(h, "calls")); !os.IsNotExist(err) {
				t.Fatal("unexpected dispatch", err)
			}
		})
	}
}

func TestPoolReceiptWaitDeadlineAndUsage(t *testing.T) {
	for _, mode := range []string{"pending", "timeout"} {
		h, id := waitReceiptHome(t, mode)
		for _, opts := range [][]string{{"--wait"}, {"--wait", "-1"}, {"--wait", "0"}, {"--wait", "86401"}, {"--wait", "true"}, {"--wait", "3", "--wait", "2"}, {"--wait", "1", "--", "ls"}} {
			if code := run(append([]string{"pool", "receipt", id}, opts...), io.Discard, io.Discard); code != 2 {
				t.Fatal(opts, code)
			}
		}
		if code := run([]string{"pool", "receipt", "unknown", "--wait", "10", "--json"}, io.Discard, io.Discard); code != 5 {
			t.Fatal(code)
		}
		if _, err := os.Stat(filepath.Join(h, "reads")); !os.IsNotExist(err) {
			t.Fatal(err)
		}
		from := time.Now()
		var out bytes.Buffer
		if code := run([]string{"pool", "receipt", id, "--wait", "1", "--json"}, &out, io.Discard); code != 5 || time.Since(from) > 5*time.Second {
			t.Fatal(code, out.String())
		}
		if mode == "pending" && (!strings.Contains(out.String(), `"state":"missing"`) || !strings.Contains(out.String(), "result_uncertain")) {
			t.Fatal(out.String())
		}
		if mode == "timeout" && !strings.Contains(out.String(), "receipt_unconfirmed") {
			t.Fatal(out.String())
		}
		if _, err := os.Stat(filepath.Join(h, "calls")); !os.IsNotExist(err) {
			t.Fatal("unexpected dispatch", err)
		}
	}
}

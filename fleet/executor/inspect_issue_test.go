package executor

import (
	"bytes"
	"context"
	"errors"
	"os/exec"
	"testing"
	"time"
)

func TestInspectProbeLimits(t *testing.T) {
	b := probeBuffer{limit: 5}
	for i, s := range []string{"12", "345", "6", "789"} {
		if n, err := b.Write([]byte(s)); n != len(s) || err != nil || b.overflow != (i >= 2) {
			t.Fatalf("write %d: %d, %v, %v", i, n, err, b.overflow)
		}
	}
	if string(b.data) != "12345" {
		t.Fatal(b)
	}

	for _, tc := range []struct {
		name, script string
		want         ProbeIssue
	}{
		{"oversize", `printf '{}'; /usr/bin/head -c 1048576 /dev/zero | LC_ALL=C /usr/bin/tr '\000' ' '`, WorkerReply},
		{"noisy", `/usr/bin/head -c 1048576 /dev/zero >&2; printf '{}'`, ""},
		{"timed", `exec /bin/sleep 10`, SSHTimeout},
		{"confirmation", `echo '# Tailscale SSH requires an additional check.' >&2; exec /bin/sleep 10`, SSHConfirmation},
		{"partial", `printf '{}'; exec /bin/sleep 10`, SSHPartial},
	} {
		t.Run(tc.name, func(t *testing.T) {
			timeout := 3 * time.Second
			if tc.name != "oversize" && tc.name != "noisy" {
				timeout = time.Second
			}
			ctx, cancel := context.WithTimeout(context.Background(), timeout)
			defer cancel()
			cmd := exec.CommandContext(ctx, "/bin/sh", "-c", tc.script)
			cmd.WaitDelay = time.Second
			out, err := runProbe(ctx, cancel, cmd)
			if tc.want == "" {
				if err != nil || !bytes.Equal(out, []byte("{}")) {
					t.Fatal(err, len(out))
				}
				return
			}
			if !errors.Is(err, tc.want) || len(out) != 0 {
				t.Fatal(err, len(out))
			}
			issue, source := ProbeFailure(err)
			if issue != tc.want || (tc.name == "timed" && source != LocalDeadline) ||
				(tc.name != "timed" && source != "") {
				t.Fatal(issue, source)
			}
		})
	}
}

func TestInspectProbeTimeoutSignal(t *testing.T) {
	for _, tc := range []struct {
		name, script string
		want         ProbeIssue
		source       ProbeTimeout
	}{
		{"reported", "exit 255", SSHTimeout, SSHReported},
		{"other-exit", "exit 1", WorkerExit, ""},
		{"partial", "printf x; exit 255", SSHPartial, ""},
		{"auth", "echo 'Permission denied (publickey).' >&2; exit 255", SSHAccess, ""},
		{"host-key", "echo 'Host key verification failed.' >&2; exit 255", SSHHostKey, ""},
		{"check", "echo '# Tailscale SSH requires an additional check.' >&2; exit 255", SSHConfirmation, ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			cmd := exec.CommandContext(ctx, "/bin/sh", "-c", "echo 'PRIVATE timed out' >&2; "+tc.script)
			b, err := runProbe(ctx, cancel, cmd)
			issue, source := ProbeFailure(err)
			if b != nil || !errors.Is(err, tc.want) || err.Error() != tc.want.Error() || issue != tc.want || source != tc.source {
				t.Fatal(err, issue, source)
			}
		})
	}
}

func TestInspectProbeParentCancellation(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	b, err := InspectionTransport(ctx, NativeWorker)("beta", Machine{SSH: "beta.invalid"}, "inspect", []byte("{}"))
	if _, source := ProbeFailure(err); !errors.Is(err, context.Canceled) || source != "" || b != nil {
		t.Fatalf("out %q, err %v", b, err)
	}
}

func TestInspectProbeStopsOnlyOnCompletePrompt(t *testing.T) {
	const check = "# Tailscale SSH requires an additional check."
	const visit = "# To authenticate, visit: https://login.tailscale.com/a/"
	const prompt = check + "\n" + visit + "example\n"
	for _, tt := range []struct {
		name, diagnostic string
		stop             bool
	}{
		{"lines", prompt, true},
		{"crlf", "banner\r\n" + check + "\r\n" + visit + "example\r\n", true},
		{"single", check + "\n", false},
		{"quoted", "> " + prompt, false},
		{"unrelated", check + "\nother message\n" + visit + "example\n", false},
		{"missing-link", check + "\n" + visit + "\n", false},
		{"different-host", check + "\n# To authenticate, visit: https://example.invalid/a/test\n", false},
		{"sentence", check + "\n" + visit + "example end\n", false},
		{"incomplete", prompt[:len(prompt)-1], false},
		{"over-limit", "too long\n" + prompt + prompt, false},
	} {
		t.Run(tt.name, func(t *testing.T) {
			limit := 16 << 10
			if tt.name == "over-limit" {
				limit = len(prompt)
			}
			for split := 0; split <= len(tt.diagnostic); split++ {
				calls := 0
				d := probeDiagnostics{probeBuffer: probeBuffer{limit: limit}, stop: func() { calls++ }}
				for _, s := range []string{tt.diagnostic[:split], tt.diagnostic[split:]} {
					if n, err := d.Write([]byte(s)); n != len(s) || err != nil {
						t.Fatal("did not drain stderr")
					}
				}
				if calls > 1 || (calls == 1) != tt.stop || len(d.data) > limit {
					t.Fatalf("split %d, cancellations %d", split, calls)
				}
				if tt.stop {
					if n, err := d.Write([]byte(prompt)); n != len(prompt) || err != nil || calls != 1 {
						t.Fatal("duplicate cancellation or unread diagnostics")
					}
				}
			}
		})
	}
}

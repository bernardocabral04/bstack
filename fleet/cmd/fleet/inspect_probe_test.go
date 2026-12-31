package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const probeScript = `#!/bin/sh
set -eu
read -r request || :
case "$request" in
  *'"op":"inspect"'*) printf p >>"$HOME/probes" ;;
  *) printf x >>"$HOME/calls"; exit 91 ;;
esac
reply='{"machine":"other","host":"other.invalid","environment":"test-other","environment_matches":true,"cores":4,"load":0,"ram_gib":8,"available_gib":6,"disk_free_gib":10,"heavy_jobs":0,"blockers":[]}'
printf 'PRIVATE-FIXTURE\n' >&2
case "$MODE" in
  access) printf 'user@host: Permission denied (publickey).\n' >&2; exit 255 ;;
  confirm) printf '# Tailscale SSH requires an additional check.\n# To authenticate, visit: https://example.invalid/PRIVATE-FIXTURE\n' >&2; exit 255 ;;
  host) printf 'Host key verification failed.\n' >&2; exit 255 ;;
  transport) exit 255 ;;
  timeout) printf 'ssh: connect to host host port 22: Operation timed out\n' >&2; exit 255 ;;
  partial) printf '{"PRIVATE-FIXTURE":'; printf 'timed out\n' >&2; exit 255 ;;
  exit) exit 126 ;;
  invalid) printf 'PRIVATE-FIXTURE' ;;
  incomplete) printf '{"machine":"other","environment":"PRIVATE-FIXTURE"}' ;;
  duplicate) printf '{"MACHINE":"wrong",%s' "${reply#\{}" ;;
  wrong) printf '{"machine":"station","host":"other.invalid","environment":"test-other","environment_matches":true,"blockers":[]}' ;;
  ok) printf '{"probeIssue":"ssh_timeout","probeTimeout":"local_deadline",%s' "${reply#\{}" ;;
esac
`

func TestInspectProbeDiagnostics(t *testing.T) {
	for _, tc := range []struct {
		mode, issue, signals string
	}{
		{"access", "ssh_access", "p"}, {"confirm", "ssh_confirmation", "p"},
		{"host", "ssh_host_key", "p"}, {"transport", "ssh_transport", "pp"},
		{"timeout", "ssh_timeout", "pp"}, {"partial", "ssh_partial", "p"},
		{"exit", "worker_exit", "p"}, {"invalid", "worker_reply", "p"},
		{"incomplete", "worker_reply", "p"}, {"duplicate", "worker_reply", "p"},
		{"wrong", "", "p"}, {"client", "ssh_client", ""},
	} {
		t.Run(tc.mode, func(t *testing.T) {
			h := waitHome(t, tc.mode)
			if tc.mode == "client" {
				t.Setenv("PATH", t.TempDir())
			} else if err := os.WriteFile(filepath.Join(h, "ssh"), []byte(probeScript), 0700); err != nil {
				t.Fatal(err)
			}
			check := func(code int, args ...string) map[string]any {
				t.Helper()
				var out, diag bytes.Buffer
				got := run(args, &out, &diag)
				var doc map[string]any
				if got != code || diag.Len() != 0 || json.Unmarshal(out.Bytes(), &doc) != nil || strings.Contains(out.String(), "PRIVATE-FIXTURE") || strings.Contains(out.String(), "example.invalid") {
					t.Fatalf("%v: %d %q %q", args, got, out.String(), diag.String())
				}
				return doc
			}
			reason := "unconfirmed"
			if tc.mode == "wrong" {
				reason = "identity_mismatch"
			}
			issue := func(o map[string]any) string {
				t.Helper()
				source, present := o["probeTimeout"]
				if tc.mode == "timeout" && source != "ssh_reported" || tc.mode != "timeout" && present {
					t.Fatal("unexpected timeout signal", o)
				}
				v, _ := o["probeIssue"].(string)
				return v
			}
			d := check(3, "inspect", "other", "--json")
			if d["data"] != nil || d["status"] != "error" || issue(d) != tc.issue || d["reasons"].([]any)[0].(map[string]any)["code"] != reason {
				t.Fatal(d)
			}
			var out, diag bytes.Buffer
			if run([]string{"inspect", "other"}, &out, &diag) != 3 || out.Len() != 0 || strings.Contains(diag.String(), "PRIVATE-FIXTURE") || strings.Contains(diag.String(), "example.invalid") {
				t.Fatal(diag.String())
			}
			plans := []map[string]any{check(0, "pool", "status", "boxes", "--json")["data"].(map[string]any)}
			route := check(0, "route", "tests", "--pool", "boxes", "--json")["data"].(map[string]any)
			plans = append(plans, route["reports"].([]any)[0].(map[string]any))
			for _, selector := range [][]string{{"--machine", "other"}, {"--pool", "boxes"}} {
				count := filepath.Join(h, "probes")
				if err := os.WriteFile(count, nil, 0600); err != nil {
					t.Fatal(err)
				}
				plans = append(plans, check(0, "run", selector[0], selector[1], "--home", "--request-id", "read", "--wait-ready", "8", "--dry-run", "--", "/bin/true"))
				if b, err := os.ReadFile(count); err != nil || string(b) != tc.signals {
					t.Fatal(err, string(b))
				}
			}
			for _, plan := range plans {
				m := plan["members"].([]any)[0].(map[string]any)
				if plan["target"] != nil || issue(m) != tc.issue || m["blockers"].([]any)[0] != reason {
					t.Fatal(plan)
				}
			}
			if _, err := os.Stat(filepath.Join(h, "calls")); !os.IsNotExist(err) {
				t.Fatal("non-inspection call", err)
			}
		})
	}
}

func TestInspectProbeIgnoresRemoteHint(t *testing.T) {
	h := waitHome(t, "ok")
	if err := os.WriteFile(filepath.Join(h, "ssh"), []byte(probeScript), 0700); err != nil {
		t.Fatal(err)
	}
	for _, args := range [][]string{{"inspect", "other", "--json"}, {"pool", "status", "boxes", "--json"}} {
		var out, diag bytes.Buffer
		if run(args, &out, &diag) != 0 || diag.Len() != 0 || strings.Contains(out.String(), "probeIssue") || strings.Contains(out.String(), "probeTimeout") || strings.Contains(out.String(), "PRIVATE-FIXTURE") || !strings.Contains(out.String(), `"status":"ok"`) {
			t.Fatal(out.String(), diag.String())
		}
	}
}

// Batch-mode SSH cannot complete an interactive check on its own. Waiting
// for it must not consume the whole deadline of another eligible member.
func TestInspectProbeConfirmationReleasesPool(t *testing.T) {
	h := waitHome(t, "confirm")
	const pool = `{"pools":{"mixed":{"members":["other","station"],"strategy":"priority"}},"runFrom":{"other":["station"]}}`
	if err := os.WriteFile(os.Getenv("POOL_PATH"), []byte(pool), 0600); err != nil {
		t.Fatal(err)
	}
	const prompt = `#!/bin/sh
set -eu
read -r request || :
case "$request" in
  *'"op":"inspect"'*) printf p >>"$HOME/probes" ;;
  *) printf x >>"$HOME/calls"; exit 91 ;;
esac
printf '# Tailscale SSH requires an additional check.\r\n' >&2
printf '# To authenticate, visit: https://login.tailscale.com/a/PRIVATE-FIXTURE\r\n' >&2
exec /bin/sleep 60
`
	if err := os.WriteFile(filepath.Join(h, "ssh"), []byte(prompt), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", h+":/usr/bin:/bin:/usr/sbin:/sbin")
	// Leave room for local inspection on slower Intel runners, but stay
	// below the 15s SSH probe timeout so waiting out the prompt still fails.
	args := []string{"run", "--pool", "mixed", "--wait-ready", "10", "--home", "--request-id", "probe-only",
		"--require-handshake", "--dry-run", "--", "/bin/true"}
	var out, diag bytes.Buffer
	if code := run(args, &out, &diag); code != 0 || diag.Len() != 0 || !json.Valid(out.Bytes()) ||
		!strings.Contains(out.String(), `"target":"station"`) || !strings.Contains(out.String(), `"probeIssue":"ssh_confirmation"`) ||
		!strings.Contains(out.String(), `"state":"missing"`) || strings.Contains(out.String(), "PRIVATE-FIXTURE") || strings.Contains(out.String(), "probeTimeout") {
		t.Fatalf("plan %d %q %q", code, out.String(), diag.String())
	}
	if b, err := os.ReadFile(filepath.Join(h, "probes")); err != nil || string(b) != "p" {
		t.Fatalf("unexpected inspections %q %v", b, err)
	}
	if _, err := os.Stat(filepath.Join(h, "calls")); !os.IsNotExist(err) {
		t.Fatal("sent a non-inspection request")
	}
	if _, err := readPoolSend(h, "probe-only"); !os.IsNotExist(err) {
		t.Fatal("reserved the ID")
	}
}

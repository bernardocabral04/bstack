package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Real Python process, no provider clients or network. A lost response,
// delayed receipt and completed receipt all share the same attempt.
const diagnosticFixture = `
import hashlib, json, os, sys
from pathlib import Path
os.umask(0o077)
assert sys.flags.isolated and "CPA_POOL_KEY" not in os.environ and "TEST_DIAGNOSTIC" not in os.environ
op = sys.argv[1]
with open("calls","a") as out:
    print(op, file=out)
if op == "review":
    record = dict(origin=sys.argv[2], accountRef="acct-"+"a"*24, projectRef="proj-"+"b"*24, maxTurns=1, maxCostCents=0)
    raw = json.dumps(record).encode()
    digest = hashlib.sha256(raw).hexdigest()
    Path("review-"+digest+".json").write_bytes(raw)
    print(json.dumps(dict(record, digest=digest, canSend=False, state="review_required")))
elif op == "send":
    assert sys.argv[2] == "--confirm" and sys.argv[4] == "--private-included-only"
    assert not sys.stdin.read()
    Path("attempt.json").touch(exist_ok=False)
    print(json.dumps(dict(state="submitted_for_execution", canSend=False)))
elif op == "fire":
    assert sys.argv[2:] == ["trig_abcdefgh", "--included-only"]
    assert sys.stdin.read() == "test-only-private-value"
    Path("attempt.json").touch(exist_ok=False)
    if Path("lost").exists(): sys.exit(1)
    print(json.dumps(dict(status="ok", reason="session_bound", version=1, canSend=False)))
elif op == "verify":
    assert not sys.stdin.read()
    if not Path("answer").exists():
        print(json.dumps(dict(state="reconcile_only", reason="receipt_missing", canSend=False)))
        sys.exit(5)
    print(Path("answer").read_text())
else: raise RuntimeError()
`

type diagnosticTest struct {
	t    *testing.T
	dir  string
	args []string
}

func diagnosticPilot(t *testing.T, provider string) diagnosticTest {
	t.Helper()
	home := poolHome(t, `{"pools":{"cloud":{"members":[],"strategy":"capacity"}}}`)
	t.Setenv("TEST_DIAGNOSTIC", "private")
	return diagnosticInstall(t, home, "rc68", provider)
}

func diagnosticInstall(t *testing.T, home, release, provider string) diagnosticTest {
	t.Helper()
	dir := filepath.Join(home, ".local/state/fleet", release+"-"+provider)
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	script := filepath.Join(dir, map[string]string{"openai": "foreground.py", "anthropic": "boot.py"}[provider])
	if err := os.WriteFile(script, []byte(diagnosticFixture), 0600); err != nil {
		t.Fatal(err)
	}
	sum, err := provisionHash(script)
	if err != nil {
		t.Fatal(err)
	}
	return diagnosticTest{t, dir, []string{"run", "--pool", "cloud", "--diagnostic", provider, "--request-id", release + "-" + provider, "--sha256", sum, "--json"}}
}

func (d diagnosticTest) write(file, text string) {
	d.t.Helper()
	if err := os.WriteFile(filepath.Join(d.dir, file), []byte(text), 0600); err != nil {
		d.t.Fatal(err)
	}
}

func (d diagnosticTest) check(calls string) {
	d.t.Helper()
	b, err := os.ReadFile(filepath.Join(d.dir, "calls"))
	if calls == "" && os.IsNotExist(err) {
		return
	}
	if err != nil || strings.Join(strings.Fields(string(b)), " ") != calls {
		d.t.Fatal(string(b), err)
	}
}

func (d diagnosticTest) call(want int, more ...string) result {
	d.t.Helper()
	var out, stderr bytes.Buffer
	got := machinePoolCommand(append(d.args, more...), strings.NewReader("test-only-private-value"), &out, &stderr)
	var r result
	if got != want || json.Unmarshal(out.Bytes(), &r) != nil || r.Source != "diagnostic" || stderr.Len() != 0 ||
		strings.Contains(out.String(), "test-only") || strings.Contains(out.String(), "trig_") || strings.Contains(out.String(), "https://") {
		d.t.Fatal(got, out.String(), stderr.String())
	}
	if want == 5 && (r.Status != "uncertain" || !strings.HasSuffix(r.Next, "--verify-only") || strings.Contains(r.Next, "--included-only")) {
		d.t.Fatal(r)
	}
	return r
}

func TestDiagnosticOpenAI(t *testing.T) {
	d := diagnosticPilot(t, "openai")
	const url = "https://lab.invalid"
	r := d.call(0, "--dry-run", "--", "git-roundtrip-v1", url)
	if r.Status != "planned" {
		t.Fatal(r)
	}
	digest := r.Data.(map[string]any)["evidence"].(map[string]any)["digest"].(string)
	d.call(3, "--included-only", "--confirm", digest, "--", "git-roundtrip-v1", "https://other.invalid")
	d.check("review")
	opts := []string{"--included-only", "--confirm", digest, "--", "git-roundtrip-v1", url}
	d.call(5, opts...)
	d.call(5, opts...)
	d.check("review send verify")
	receipt := `{"state":"receipt_verified","source":"signed_https","receipt":"FLEET_RC68 ` + strings.Repeat("a", 40) + " " + strings.Repeat("b", 64) + `","threadRef":"task-0123456789abcdef01234567","canSend":false,"vmAttestation":false}`
	for _, bad := range []string{
		strings.Replace(receipt, "signed_https", "operator_transcript", 1),
		strings.Replace(receipt, "FLEET_RC68", "FLEET_RC67", 1),
		strings.Replace(receipt, "false", "true", 1),
		strings.Replace(receipt, `"canSend":false`, `"canSend":true,"canSend":false`, 1),
		receipt + "{}", `{"state":"transcript_required","matchingReply":true}`,
	} {
		d.write("answer", bad)
		d.call(5, "--verify-only")
	}
	d.write("answer", receipt)
	r = d.call(0, "--verify-only")
	if r.Status != "succeeded" || r.Data.(map[string]any)["automatic"] != true {
		t.Fatal(r)
	}
	d.check("review send verify" + strings.Repeat(" verify", 7))
}

func TestDiagnosticAnthropic(t *testing.T) {
	for _, lost := range []bool{false, true} {
		d := diagnosticPilot(t, "anthropic")
		if lost {
			d.write("lost", "1")
		}
		opts := []string{"--included-only", "--", "identity-v1", "trig_abcdefgh"}
		d.call(5, opts...)
		d.call(5, opts...)
		calls := "fire"
		if !lost {
			calls += " verify"
		}
		d.check(calls)
		receipt := `{"version":1,"id":"rc68-anthropic","status":"ok","reason":"verified","bootDigest":"123456789abc","origin":"another_machine","key":"used","sessionSource":"routine_fire","canSend":false,"storedOnce":true,"keyDeleted":true,"exactRepetitionNotStored":true,"otherResultRefused":true,"sameAnswer":true}`
		for _, bad := range []string{"routine_fire", "rc68-anthropic", "another_machine", "used", "verified", "keyDeleted"} {
			d.write("answer", strings.Replace(receipt, bad, "test-only", 1))
			d.call(5, "--verify-only")
		}
		if lost {
			receipt = strings.Replace(receipt, "routine_fire", "official_routine_history", 1)
		}
		d.write("answer", receipt)
		r := d.call(0, "--verify-only")
		if r.Status != "succeeded" || r.Data.(map[string]any)["automatic"] == lost {
			t.Fatal(r)
		}
		d.check(calls + strings.Repeat(" verify", 7))
	}
}

func TestDiagnosticApproval(t *testing.T) {
	d := diagnosticPilot(t, "anthropic")
	for _, bad := range [][]string{
		{"--simulate", "--verify-only"}, {"--dry-run", "--verify-only"}, {"--included-only", "--verify-only"},
		{"--verify-only", "--", "identity-v1", "trig_abcdefgh"}, {"--", "identity-v1", "trig_abcdefgh"},
		{"--included-only", "--", "identity-v1", "trig_abcdefgh", "secret"},
		{"--included-only", "--", "identity-v1", "bad"}, {"--request-id", "other", "--verify-only"},
		{"--included-only", "--", "sh", "trig_abcdefgh"},
	} {
		d.call(2, bad...)
	}
	d.call(5, "--verify-only")
	d.write("boot.py", "raise Exception()")
	d.call(3, "--included-only", "--", "identity-v1", "trig_abcdefgh")
	d.check("")
}

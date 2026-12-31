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

const (
	sshTestPolicy = `{"pools":{"boxes":{"members":["station"],"strategy":"priority"}},"runFrom":{"station":["other"]}}`
	sshTestProbe  = `{"machine":"station","environment":"test-local","op":"inspect","data":null}`
	sshTestRun    = `{"source":"other","target":"station","environment":"test-local","pool":"boxes","home":true,"args":["/bin/echo","ok"]}`
)

func sshTestCall(t *testing.T, cmd, body string, want int) string {
	t.Helper()
	t.Setenv("SSH_ORIGINAL_COMMAND", cmd)
	var out, stderr bytes.Buffer
	got := sshEntry([]string{"ssh-entry", "other", "station"}, strings.NewReader(body), &out, &stderr)
	if got != want || want == 126 && (out.Len() != 0 || stderr.Len() != 0) {
		t.Fatalf("%q returned %d, want %d, stdout %q stderr %q", cmd, got, want, out.String(), stderr.String())
	}
	return out.String()
}

func TestSSHEntryWorkerReadOnly(t *testing.T) {
	h := poolHome(t, `{"pools":{}}`)
	for _, op := range []string{"inspect", "status"} {
		raw := strings.Replace(sshTestProbe, "inspect", op, 1)
		if op == "status" {
			raw = strings.Replace(raw, "null", "{ }", 1)
		}
		var observation fleet.Observation
		got := sshTestCall(t, executor.NativeWorker, raw, 0)
		if json.Unmarshal([]byte(got), &observation) != nil || observation.Machine != "station" ||
			op == "inspect" && (!observation.Matches || observation.Environment != "test-local") {
			t.Fatal(got)
		}
	}
	for _, op := range append([]string{"apply", "health", "doctor", "run", ""}, executor.WorkerOps...) {
		if op != "inspect" && op != "status" {
			sshTestCall(t, executor.NativeWorker, strings.Replace(sshTestProbe, "inspect", op, 1), 126)
		}
	}
	for _, bad := range []string{
		`{}`, `null`, `[]`, sshTestProbe + "{}",
		strings.Replace(sshTestProbe, "station", "other", 1),
		strings.Replace(sshTestProbe, "test-local", "wrong", 1),
		strings.Replace(sshTestProbe, "op", "OP", 1),
		strings.Replace(sshTestProbe, `,"data":null`, "", 1),
		strings.Replace(sshTestProbe, "null", "[]", 1),
		strings.Replace(sshTestProbe, "null", `{"apply":true}`, 1),
		`{"op":"status",` + sshTestProbe[1:],
		`{"\u006fp":"inspect",` + sshTestProbe[1:],
		`{"extra":false,` + sshTestProbe[1:],
		sshTestProbe + "\xff",
	} {
		sshTestCall(t, executor.NativeWorker, bad, 126)
	}
	sshTestCall(t, sshPoolExec, sshTestRun, 126)
	sshTestCall(t, sshPoolAdmit, "{}", 126)
	if _, err := os.Stat(filepath.Join(h, ".local/state/fleet/executor")); !os.IsNotExist(err) {
		t.Fatal("read-only access left execution state", err)
	}
}

func TestSSHEntryExactCommandAndKey(t *testing.T) {
	poolHome(t, sshTestPolicy)
	for _, cmd := range []string{
		"", "worker", "fleet worker", `$HOME/.local/bin/fleet worker`, executor.NativeWorker + " ",
		executor.NativeWorker + "\n", sshPoolExec + " --help", sshPoolReceipt + " extra",
		sshPoolAdmit + "; exit 0", `"$HOME/.local/bin/fleet" pool-record-check`,
	} {
		t.Setenv("SSH_ORIGINAL_COMMAND", cmd)
		never := sshTestEnd(func() { t.Fatal("read stdin for unknown command", cmd) })
		if got := sshEntry([]string{"ssh-entry", "other", "station"}, never, io.Discard, io.Discard); got != 126 {
			t.Fatal(cmd, got)
		}
	}
	t.Setenv("SSH_ORIGINAL_COMMAND", executor.NativeWorker)
	for _, args := range [][]string{
		nil, {"ssh-entry", "other"}, {"worker", "other", "station"}, {"ssh-entry", "other", "station", "extra"},
		{"ssh-entry", "", "station"}, {"ssh-entry", "unknown", "station"}, {"ssh-entry", "station", "station"},
		{"ssh-entry", "station", "other"}, {"ssh-entry", "other", "../station"},
	} {
		if got := sshEntry(args, strings.NewReader(sshTestProbe), io.Discard, io.Discard); got != 126 {
			t.Fatal(args, got)
		}
	}
}

func TestSSHEntryAdmissionBindsEachAuthorizedOrigin(t *testing.T) {
	// Either machine has permission in its own right. Only the forced
	// command's origin can be used on this particular connection.
	h, path := standaloneHome(t)
	var inv fleet.Inventory
	b, err := os.ReadFile(path)
	if err != nil || json.Unmarshal(b, &inv) != nil {
		t.Fatal(err)
	}
	peer := inv.Machines["other"]
	peer.Host, peer.SSH, peer.Environment = "peer.invalid", "peer.invalid", "test-peer"
	inv.Machines["peer"] = peer
	b, err = json.Marshal(inv)
	if err != nil || os.WriteFile(path, b, 0600) != nil {
		t.Fatal("could not write isolated inventory", err)
	}
	command(t, 0, "inventory", "init", path)
	command(t, 0, "inventory", "activate")
	policy := strings.Replace(sshTestPolicy, `["other"]`, `["other","peer"]`, 1)
	if err := os.WriteFile(filepath.Join(filepath.Dir(fleet.NativePath(h)), "machine-pools.json"), []byte(policy), 0600); err != nil {
		t.Fatal(err)
	}
	req := executor.PoolRequest{RequestID: "by-key", Source: "peer", Target: "station", Environment: "test-local", Pool: "boxes", Home: true, Args: []string{"/bin/echo", "once"}}
	q := req.ReceiptQuery()
	header, _ := json.Marshal(q)
	body, _ := json.Marshal(req)
	sshTestCall(t, sshPoolExec, string(body), 126)
	sshTestCall(t, sshPoolReceipt, string(header), 126)
	if got := sshTestCall(t, sshPoolAdmit, string(header)+"\n", 3); got != "" {
		t.Fatal("disclosed a different origin's receipt", got)
	}
	t.Setenv("SSH_ORIGINAL_COMMAND", sshPoolAdmit)
	// Separate reads represent the header before acknowledgment and the
	// command afterwards. An entry which pre-reads stdin breaks this exchange.
	in := io.MultiReader(strings.NewReader(string(header)+"\n"), bytes.NewReader(body))
	var out, stderr bytes.Buffer
	if code := sshEntry([]string{"ssh-entry", "peer", "station"}, in, &out, &stderr); code != 0 {
		t.Fatal(code, stderr.String())
	}
	line, rest, ok := strings.Cut(out.String(), "\n")
	var receipt executor.PoolReceipt
	if !ok || json.Unmarshal([]byte(line), &receipt) != nil || !receipt.Valid() || receipt.PoolReceiptQuery != q ||
		receipt.State != "missing" || rest != "once\n" {
		t.Fatal(out.String())
	}
	if got := sshTestCall(t, sshPoolAdmit, string(header)+"\n", 3); got != "" {
		t.Fatal("disclosed an existing receipt", got)
	}
}

func TestSSHEntryRequiresNativeIdentity(t *testing.T) {
	h := poolHome(t, sshTestPolicy)
	for _, k := range []string{"FLEET_EXECUTOR", "FLEET_INVENTORY", "FLEET_EXECUTOR_INVENTORY", "FLEET_REMOTE_WORKER", "AGENT_HOME_FLEET_BRIDGE"} {
		t.Run(k, func(t *testing.T) {
			t.Setenv(k, "agent-home")
			sshTestCall(t, executor.NativeWorker, sshTestProbe, 126)
			sshTestCall(t, sshPoolExec, sshTestRun, 126)
		})
	}
	env := filepath.Join(h, ".t3/userdata/environment-id")
	if err := os.WriteFile(env, []byte("different"), 0600); err != nil {
		t.Fatal(err)
	}
	sshTestCall(t, executor.NativeWorker, sshTestProbe, 126)
	sshTestCall(t, sshPoolExec, sshTestRun, 126)
	if err := os.WriteFile(env, []byte("test-local"), 0600); err != nil {
		t.Fatal(err)
	}
	command(t, 0, "inventory", "rollback")
	sshTestCall(t, executor.NativeWorker, sshTestProbe, 126)
	sshTestCall(t, sshPoolExec, sshTestRun, 126)
}

func TestSSHEntryReceiptAndLegacyExecution(t *testing.T) {
	h := poolHome(t, sshTestPolicy)
	cwd, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", "/not-a-search-path")
	if got := sshTestCall(t, sshPoolExec, sshTestRun, 0); got != "ok\n" {
		t.Fatal(got)
	}
	var req executor.PoolRequest
	if err := json.Unmarshal([]byte(sshTestRun), &req); err != nil {
		t.Fatal(err)
	}
	req.RequestID = "ssh-entry-id"
	req.Args = []string{"echo", "two words", "$(unused)"}
	body, _ := json.Marshal(req)
	q := req.ReceiptQuery()
	query, _ := json.Marshal(q)
	check := func(state string) {
		t.Helper()
		out := sshTestCall(t, sshPoolReceipt, string(query), 0)
		var r executor.PoolReceipt
		if json.Unmarshal([]byte(out), &r) != nil || !r.Valid() || r.PoolReceiptQuery != q || r.State != state ||
			state == "completed" && *r.ExitCode != 0 {
			t.Fatal(out)
		}
	}
	check("missing")
	if got := sshTestCall(t, sshPoolExec, string(body), 0); got != "two words $(unused)\n" {
		t.Fatal(got)
	}
	check("completed")
	if got := sshTestCall(t, sshPoolExec, string(body), 3); got != "" {
		t.Fatal("repeated execution", got)
	}
	check("completed")
	if got := sshTestCall(t, sshPoolExec, strings.Replace(sshTestRun, `"/bin/echo","ok"`, `"/bin/pwd"`, 1), 0); strings.TrimSpace(got) != h {
		t.Fatal(got)
	}
	if after, err := os.Getwd(); err != nil || after != cwd || os.Getenv("PATH") != "/not-a-search-path" {
		t.Fatal("launcher state escaped the call", after, err)
	}
}

func TestSSHEntryStrictPoolRequests(t *testing.T) {
	h := poolHome(t, sshTestPolicy)
	query := `{"source":"other","target":"station","environment":"test-local","pool":"boxes","requestId":"x","intentSha256":"` + strings.Repeat("a", 64) + `"}`
	for cmd, raw := range map[string]string{sshPoolExec: sshTestRun, sshPoolReceipt: query} {
		for _, bad := range []string{
			raw + "{}", strings.Replace(raw, "other", "station", 1), strings.Replace(raw, "station", "other", 1),
			strings.Replace(raw, "test-local", "wrong", 1), strings.Replace(raw, "source", "Source", 1),
			strings.Replace(raw, "pool", "Pool", 1), `{"source":"other",` + raw[1:], `{"direct":null,` + raw[1:],
			`{"unknown":0,` + raw[1:], `{"requestId":"",` + raw[1:], `{"requestId":"../test",` + raw[1:],
		} {
			sshTestCall(t, cmd, bad, 126)
		}
	}
	for _, bad := range []string{
		`{"args":["never"],` + query[1:], strings.Replace(query, "intentSha256", "IntentSha256", 1),
		strings.Replace(query, "requestId", "RequestID", 1), strings.Replace(query, `"requestId":"x",`, "", 1),
	} {
		sshTestCall(t, sshPoolReceipt, bad, 126)
	}
	for _, bad := range []string{
		`{"checkout":null,` + sshTestRun[1:], strings.Replace(sshTestRun, "true", "null", 1),
		strings.Replace(sshTestRun, "args", "Args", 1), strings.Replace(sshTestRun, `"ok"`, "null", 1),
		strings.Replace(sshTestRun, `"ok"`, `"bad\u0000arg"`, 1),
		strings.Replace(sshTestRun, "true", `false,"checkout":{"dir":"p","origin":"o","head":"h","Head":"x"}`, 1),
		strings.Replace(sshTestRun, "true", `false,"checkout":{"Dir":"p","origin":"o","head":"h"}`, 1),
	} {
		sshTestCall(t, sshPoolExec, bad, 126)
	}
	sshTestCall(t, sshPoolExec, strings.Replace(sshTestRun, "boxes", "other-pool", 1), 3)
	sshTestCall(t, sshPoolReceipt, strings.Replace(query, "boxes", "other-pool", 1), 3)
	if _, err := os.Stat(filepath.Join(h, ".local/state/fleet/pool-receipts")); !os.IsNotExist(err) {
		t.Fatal("invalid request left a receipt", err)
	}
}

func TestSSHEntryDirectRunAndWireLimits(t *testing.T) {
	poolHome(t, `{"pools":{},"runFrom":{"station":["other"]}}`)
	req := executor.PoolRequest{RequestID: "direct", Direct: true, Source: "other", Target: "station", Environment: "test-local", Home: true, Args: []string{"/bin/echo", "direct"}}
	q := req.ReceiptQuery()
	header, _ := json.Marshal(q)
	body, _ := json.Marshal(req)
	pad := func(raw string, size int) string {
		return raw + strings.Repeat(" ", size-len(raw))
	}
	probe := pad(sshTestProbe, 8192)
	query := pad(string(header), 8192)
	command := pad(string(body), executor.PoolRequestLimit)
	for cmd, raw := range map[string]string{executor.NativeWorker: probe, sshPoolReceipt: query, sshPoolExec: command} {
		sshTestCall(t, cmd, raw+" ", 126)
	}
	sshTestCall(t, executor.NativeWorker, probe, 0)
	if got := sshTestCall(t, sshPoolReceipt, query, 0); !strings.Contains(got, `"state":"missing"`) {
		t.Fatal(got)
	}
	if got := sshTestCall(t, sshPoolExec, command, 0); got != "direct\n" {
		t.Fatal(got)
	}
	if got := sshTestCall(t, sshPoolReceipt, query, 0); !strings.Contains(got, `"state":"completed"`) {
		t.Fatal(got)
	}
}

type sshTestEnd func()

func (end sshTestEnd) Read([]byte) (int, error) {
	end()
	return 0, io.EOF
}

func TestSSHEntryLimitsAndRevocation(t *testing.T) {
	h := poolHome(t, sshTestPolicy)
	for cmd, limit := range map[string]int{executor.NativeWorker: 8192, sshPoolReceipt: 8192, sshPoolExec: executor.PoolRequestLimit} {
		t.Setenv("SSH_ORIGINAL_COMMAND", cmd)
		b := strings.NewReader(strings.Repeat(" ", limit+2))
		if got := sshEntry([]string{"ssh-entry", "other", "station"}, b, io.Discard, io.Discard); got != 126 || b.Len() != 1 {
			t.Fatal("read past limit", cmd, got, b.Len())
		}
	}
	t.Setenv("SSH_ORIGINAL_COMMAND", sshPoolExec)
	revoke := sshTestEnd(func() {
		path := filepath.Join(filepath.Dir(fleet.NativePath(h)), "machine-pools.json")
		if err := os.WriteFile(path, []byte(`{"pools":{}}`), 0600); err != nil {
			t.Fatal(err)
		}
	})
	in := io.MultiReader(strings.NewReader(sshTestRun), revoke)
	if code := sshEntry([]string{"ssh-entry", "other", "station"}, in, io.Discard, io.Discard); code != 126 {
		t.Fatal("stale policy", code)
	}
}

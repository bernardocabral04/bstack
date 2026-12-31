package control

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// A tool result must survive a process restart and match before the coordinator
// records the job and asks the browser to archive the original turn.
func TestCloudTurnToolConfirmation(t *testing.T) {
	e, home, _ := turnCLI(t)
	const config = ".config/fleet/openai.json"
	raw, err := os.ReadFile(filepath.Join(home, config))
	var cfg map[string]any
	if err != nil || json.Unmarshal(raw, &cfg) != nil {
		t.Fatal("config", err)
	}
	dedicated := filepath.Join(home, "dedicated")
	if err := os.Mkdir(dedicated, 0700); err != nil {
		t.Fatal(err)
	}
	cfg["operator"] = "Bernardo"
	cfg["codex"].(map[string]any)["home"] = dedicated
	target := cfg["targets"].(map[string]any)["cloud"].(map[string]any)
	target["user"], target["toolEnvironment"] = "user-lab0000000001", "Fleet Example"
	target["archiveTask"], target["recoverTurn"] = true, false
	raw, err = json.Marshal(cfg)
	if err != nil {
		t.Fatal(err)
	}
	put(t, home, config, string(raw), 0600)
	put(t, home, "bin/scenario.json", `{"noCommand":true}`, 0600)
	put(t, home, "mismatch", "", 0600)
	d := e.Policy.Providers["openai"]
	repo, err := filepath.Abs("../..")
	if err != nil {
		t.Fatal(err)
	}
	script, err := os.ReadFile("testdata/cloud_tool.py")
	if err != nil {
		t.Fatal(err)
	}
	put(t, home, "provider", strings.Replace(string(script), "@REPO@", repo, 1), 0700)
	d.Path = filepath.Join(home, "provider")
	d.SHA, err = AdapterDigest(d.Path)
	if err != nil {
		t.Fatal(err)
	}
	e.Policy.Providers["openai"] = d

	deadline := time.Now().Add(10 * time.Second)
	for {
		result, err := turnRun(e, 0)
		op, ok := result.(*Operation)
		if err != nil || !ok || !turnWaiting(op) {
			t.Fatal(result, err)
		}
		if op.Reason == "result_not_visible" {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal(op.Reason)
		}
		time.Sleep(turnPoll)
	}
	if len(state(t, e).Jobs) != 0 || lines(t, home, "archive.jsonl") != 0 {
		t.Fatal("settled before confirmation")
	}
	if err := os.Remove(filepath.Join(home, "mismatch")); err != nil {
		t.Fatal(err)
	}
	var receipt string
	for range 2 {
		result, err := turnRun(e, 15*time.Second)
		c, ok := result.(CloudResult)
		if err != nil || !ok || c.Job.Status != "succeeded" || c.Job.Reason != "task_verified" || c.Job.ReceiptID == "" || c.Cleanup == nil || c.Cleanup.Reason != "archived" {
			t.Fatal(result, err)
		}
		if receipt != "" && c.Job.ReceiptID != receipt {
			t.Fatal("changed receipt")
		}
		receipt = c.Job.ReceiptID
	}
	for _, file := range []string{"work.jsonl", "calls.jsonl", "archive.jsonl"} {
		if n := lines(t, home, file); n != 1 {
			t.Fatal(file, n)
		}
	}
	r := readTurn(state(t, e).Operations[provisionID("proof")])
	if r == nil || r.ToolVerified == "" || !r.toolConfirmed() {
		t.Fatal("missing tool evidence")
	}
	m := &Machine{Phase: "task_verified", Endpoint: Endpoint{ExternalID: r.External, EnvironmentID: r.Prep.Environment}, BootID: r.Prep.Boot}
	for _, bad := range []string{"", strings.Repeat("0", 64)} {
		r.Turn.ToolProof = bad
		if status, reason := r.verdict(m); status != "uncertain" || reason != "tool_output_unconfirmed" {
			t.Fatal(status, reason)
		}
	}
}

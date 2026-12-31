package control

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"fleet/internal/store"
)

const (
	labCommit = "1111111111111111111111111111111111111111"
	labTree   = "2222222222222222222222222222222222222222"
)

type revisionLab struct {
	*ownerLab
	grant       RevisionCheck
	state, tree string
	exit        int
	tasks       []string
	boot        []byte
	edit        func(row, prep, result map[string]any)
	terminal    func(row, binding, bootstrap map[string]any)
}

func (l *revisionLab) command() []string { return l.grant.command() }

// configure writes the adapter's private file and repins it, as an operator
// approving a change would.
func (l *revisionLab) configure(t *testing.T, change func(target map[string]any)) {
	t.Helper()
	raw, err := os.ReadFile(l.config)
	var doc map[string]any
	if err != nil || json.Unmarshal(raw, &doc) != nil {
		t.Fatal(err)
	}
	change(doc["target"].(map[string]any))
	raw, _ = json.Marshal(doc)
	writeOwnerTest(t, l.config, raw, 0600)
	old := ardiaConfigPin + l.pin
	l.pin = fmt.Sprintf("%x", sha256.Sum256(raw))
	d := l.Policy.Providers["openai"]
	d.Supports[slices.Index(d.Supports, old)] = ardiaConfigPin + l.pin
}

func revisionFixture(t *testing.T) *revisionLab {
	t.Helper()
	l := &revisionLab{ownerLab: ownerFixture(t), state: "verified", tree: labTree}
	l.grant = RevisionCheck{revisionTask, "fleet-lab", ardiaProfilePin, labCommit, labTree}
	g := l.grant
	l.Policy.CloudPool.RevisionCheck = &g
	d := l.Policy.Providers["openai"]
	d.Supports = append(d.Supports, revisionTask)
	l.Policy.Providers["openai"] = d
	l.configure(t, func(target map[string]any) {
		target["revisionCheck"] = map[string]any{"operation": revisionTask, "project": "fleet-lab", "path": "/workspace/fleet-lab", "revision": labCommit}
	})
	if e := l.Engine; e.ownerConfig() != l.pin {
		t.Fatal("fixture approval drift")
	}
	l.Invoke = func(_ context.Context, c Call) Reply { return l.adapter(t, c) }
	return l
}

// adapter plays both the Python adapter and the terminal. It only sees the
// serialized request, as the subprocess does.
func (l *revisionLab) adapter(t *testing.T, c Call) Reply {
	t.Helper()
	raw, err := wire(c)
	var seen struct{ Task *TaskCall }
	if err != nil || json.Unmarshal(raw, &seen) != nil || strings.Contains(string(raw), l.grant.Tree) {
		t.Fatal("the approved tree reached the adapter", err, string(raw))
	}
	l.tasks = append(l.tasks, hash(seen.Task))
	reply := l.invoke(t, c)
	if seen.Task == nil || l.row == nil {
		return reply
	}
	l.row["firstTask"], l.row["task"] = seen.Task.Operation, seen.Task
	if l.row["phase"] == "refused" && l.fault != "refuse-bad" && l.fault != "refuse-roundtrip" {
		plain := strings.Join([]string{"ardia-refused-v1", c.ID, c.Name, strconv.Itoa(c.Generation), strconv.Itoa(c.Port), l.row["nonce"].(string),
			l.pin, l.account, l.project, revisionTask + " fleet-lab " + labCommit, "closed"}, "\x00")
		l.row["refusalProof"] = fmt.Sprintf("%x", sha256.Sum256([]byte(plain)))
	}
	if prep, ok := l.row["prep"].(map[string]any); ok && (c.Action == "bootstrap" || c.Action == "check_bootstrap") {
		r := turnRecord{Name: c.Name, Nonce: l.row["nonce"].(string), Generation: c.Generation}
		result := map[string]any{"id": revisionTask, "state": l.state, "exitCode": l.exit, "blob": r.revisionProof(&l.grant, l.state, l.tree)}
		if l.tree != "" {
			result["tree"] = l.tree
		}
		prep["firstTask"] = result
		if l.edit != nil {
			l.edit(l.row, prep, result)
		}
	}
	if l.row["scriptSha256"] == nil {
		l.row["scriptSha256"] = strings.Repeat("b", 64)
	}
	if l.fault != "missing" {
		l.journal(t)
	}
	if c.Action == "bootstrap" {
		l.boot = raw
	}
	if c.Action == "verify" {
		l.close(t)
	}
	return reply
}

// close writes the terminal's own record, as the adapter does on verify.
func (l *revisionLab) close(t *testing.T) {
	t.Helper()
	var bootstrap map[string]any
	if json.Unmarshal(l.boot, &bootstrap) != nil {
		t.Fatal(string(l.boot))
	}
	binding := map[string]any{"task": "https://chatgpt.com/local/" + l.row["externalId"].(string), "nonce": l.row["nonce"], "environment": "Fleet RC97 T3 Lab",
		"message": "Fleet lab. Reply only Ready. Script SHA256 " + strings.Repeat("b", 64), "maxTurns": 1, "maxExtraCents": 0}
	row := map[string]any{"requestId": l.createID, "phase": "closed", "binding": binding, "bootstrap": bootstrap,
		"first": "ab", "second": "ab", "closeProof": strings.Repeat("d", 64)}
	if l.terminal != nil {
		l.terminal(row, binding, bootstrap)
	}
	dir := filepath.Join(l.home, ".local", "state", "fleet", "openai", "ardia", "requests")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(row)
	writeOwnerTest(t, filepath.Join(dir, l.createID+".json"), raw, 0600)
}

func (l *revisionLab) run(wait time.Duration) (any, error) {
	return l.CloudRun(ctx, "revision", l.command(), false, time.Now().Add(wait))
}

func (l *revisionLab) count(action string) int {
	n := 0
	for _, a := range l.actions {
		if a == action {
			n++
		}
	}
	return n
}

func onMac(t *testing.T) {
	t.Helper()
	if runtime.GOOS != "darwin" {
		t.Skip("macOS controller")
	}
}

func TestRevisionPolicy(t *testing.T) {
	good := func() *CloudPool {
		p := turnPool(t)
		p.RevisionCheck = &RevisionCheck{revisionTask, "fleet-lab", ardiaProfilePin, labCommit, labTree}
		return p
	}
	if !good().valid() {
		t.Fatal("documented grant refused")
	}
	for name, change := range map[string]func(*CloudPool){
		"other operation":  func(p *CloudPool) { p.RevisionCheck.Operation = "git-checkout-v1" },
		"roundtrip grant":  func(p *CloudPool) { p.RevisionCheck.Operation = firstTask },
		"no project":       func(p *CloudPool) { p.RevisionCheck.Project = "" },
		"path project":     func(p *CloudPool) { p.RevisionCheck.Project = "../fleet" },
		"no profile":       func(p *CloudPool) { p.RevisionCheck.Profile = "" },
		"bare profile":     func(p *CloudPool) { p.RevisionCheck.Profile = strings.Repeat("a", 64) },
		"branch":           func(p *CloudPool) { p.RevisionCheck.Revision = "main" },
		"abbreviated":      func(p *CloudPool) { p.RevisionCheck.Revision = labCommit[:12] },
		"upper case":       func(p *CloudPool) { p.RevisionCheck.Revision = strings.Repeat("A", 40) },
		"null revision":    func(p *CloudPool) { p.RevisionCheck.Revision = strings.Repeat("0", 40) },
		"suffix":           func(p *CloudPool) { p.RevisionCheck.Revision = labCommit + "\n" },
		"no tree":          func(p *CloudPool) { p.RevisionCheck.Tree = "" },
		"anthropic":        func(p *CloudPool) { p.Provision = "anthropic" },
		"as a command":     func(p *CloudPool) { p.Commands = [][]string{p.RevisionCheck.command()} },
		"extra command":    func(p *CloudPool) { p.Commands = append(p.Commands, p.RevisionCheck.command()) },
		"script":           func(p *CloudPool) { p.Commands = append(p.Commands, []string{"sh", "-c", "true"}) },
		"without commands": func(p *CloudPool) { p.Commands = nil },
	} {
		p := good()
		change(p)
		if p.valid() {
			t.Fatal(name)
		}
	}
	var p Policy
	raw := `{"version":1,"cloudPool":{"profile":"openai-task","commands":[["git-roundtrip-v1"]],"revisionCheck":{"operation":"git-revision-v1","script":"x"}}}`
	if strict([]byte(raw), &p) == nil {
		t.Fatal("unknown grant field accepted")
	}
}

func TestRevisionExplicitNull(t *testing.T) {
	var pool CloudPool
	if strict([]byte(`{"profile":"openai-task","revisionCheck":null}`), &pool) == nil {
		t.Fatal("explicit null approved")
	}
	if strict([]byte(`{"profile":"openai-task"}`), &pool) != nil || pool.Profile != "openai-task" || pool.RevisionCheck != nil {
		t.Fatal("historical policy rejected")
	}
	g := RevisionCheck{revisionTask, "fleet-lab", ardiaProfilePin, labCommit, labTree}
	raw, _ := json.Marshal(CloudPool{RevisionCheck: &g, Profile: "openai-task"})
	if strict(raw, &pool) != nil || !sameRevision(pool.RevisionCheck, &g) || pool.Profile != "openai-task" {
		t.Fatal("lost approval", pool)
	}
	onMac(t)
	l := &revisionLab{ownerLab: ownerFixture(t)}
	l.configure(t, func(target map[string]any) { target["revisionCheck"] = nil })
	out, err := turnRun(l.Engine, 0)
	if p, ok := out.(Plan); err != nil || !ok || !slices.Contains(p.Obstacles, "ardia_config_not_approved") || len(l.actions) != 0 {
		t.Fatal(out, err, l.actions)
	}
}

// Historical requests, policies and calls keep their bytes and so their hashes.
func TestRevisionLeavesRoundtripBytes(t *testing.T) {
	for _, v := range []any{Request{ID: "x", Action: "create"}, Call{Version: 1, Action: "create", ID: "x"}, *turnPool(t), Job{}, CloudResult{}} {
		raw, err := json.Marshal(v)
		if err != nil || strings.Contains(string(raw), `"task":`) || strings.Contains(string(raw), "revisionCheck") {
			t.Fatal(string(raw), err)
		}
	}
	onMac(t)
	l := revisionFixture(t)
	out, err := turnRun(l.Engine, time.Minute)
	r, ok := out.(CloudResult)
	if err != nil || !ok || r.Job.Reason != "task_verified" || r.Job.ExitCode != nil || r.Check != nil || r.Cleanup.Reason != "archived" {
		t.Fatal(out, err)
	}
	if want := []string{"preflight", "create", "bootstrap", "verify", "destroy"}; !slices.Equal(l.actions, want) {
		t.Fatal(l.actions)
	}
	for _, task := range l.tasks {
		if task != hash(nil) {
			t.Fatal("roundtrip carried a revision")
		}
	}
	// The receipt of a round trip is still computed from the same parts.
	s := state(t, l.Engine)
	j := s.Jobs["proof"]
	rec := turnRecord{Name: j.Name, Generation: j.Generation, Nonce: strings.Repeat("a", 32)}
	id := j.JobIdentity
	id.ReceiptID = ""
	want := hash([]any{"turn-v1", id, cloudIntent("openai-task", j.Name, []string{firstTask}), j.Adapter, rec.blob(), l.account, l.project})
	if s.Version != 17 || j.ReceiptID != want {
		t.Fatal(s.Version, j.ReceiptID)
	}
}

func TestRevisionRefusesOtherCommands(t *testing.T) {
	l := revisionFixture(t)
	full := l.command()
	for _, args := range [][]string{
		{revisionTask}, full[:2], append(slices.Clone(full), "--upload-pack=sh"), l.grant.bound(),
		{revisionTask, "other-lab", labCommit}, {revisionTask, "fleet-lab", labTree}, {revisionTask, "fleet-lab", "HEAD"},
		{revisionTask, "fleet-lab", labCommit[:12]}, {firstTask, "fleet-lab", labCommit}, {"git", "cat-file", "-p", labCommit},
		{"sh", "-c", "true"}, {"bun", "test"}, {projectTask, "fleet-lab", "sha256:" + strings.Repeat("a", 64), "true"},
	} {
		for _, dry := range []bool{true, false} {
			if out, err := l.CloudRun(ctx, "revision", args, dry, time.Time{}); !errors.Is(err, ErrPolicy) {
				t.Fatal(args, out, err)
			}
		}
	}
	if _, err := l.EnqueueWarm(ctx, "revision", full, false, time.Time{}); err == nil {
		t.Fatal("queued")
	}
	if len(l.actions) != 0 || len(state(t, l.Engine).Operations) != 0 {
		t.Fatal(l.actions)
	}
}

// Every approval must agree before a reservation exists or the adapter runs.
func TestRevisionObstacles(t *testing.T) {
	onMac(t)
	entry := func(change func(map[string]any)) func(*testing.T, *revisionLab, *Driver) {
		return func(t *testing.T, l *revisionLab, _ *Driver) {
			l.configure(t, func(target map[string]any) { change(target["revisionCheck"].(map[string]any)) })
		}
	}
	for name, c := range map[string]struct {
		want   string
		change func(*testing.T, *revisionLab, *Driver)
	}{
		"capability": {"unsupported:" + revisionTask, func(_ *testing.T, _ *revisionLab, d *Driver) {
			d.Supports = slices.DeleteFunc(d.Supports, func(s string) bool { return s == revisionTask })
		}},
		"profile": {"revision_profile_mismatch", func(_ *testing.T, l *revisionLab, _ *Driver) {
			l.Policy.CloudPool.RevisionCheck.Profile = "sha256:" + strings.Repeat("a", 64)
		}},
		"config absent": {"ardia_config_not_approved", func(t *testing.T, l *revisionLab, _ *Driver) {
			l.configure(t, func(target map[string]any) { delete(target, "revisionCheck") })
		}},
		"config project":   {"ardia_config_not_approved", entry(func(r map[string]any) { r["project"] = "other-lab" })},
		"config revision":  {"ardia_config_not_approved", entry(func(r map[string]any) { r["revision"] = labTree })},
		"config operation": {"ardia_config_not_approved", entry(func(r map[string]any) { r["operation"] = firstTask })},
		"config path":      {"ardia_config_not_approved", entry(func(r map[string]any) { r["path"] = "/workspace/../etc" })},
		"config extra":     {"ardia_config_not_approved", entry(func(r map[string]any) { r["command"] = "sh" })},
		"unpinned config": {"ardia_config_not_approved", func(t *testing.T, l *revisionLab, _ *Driver) {
			raw, err := os.ReadFile(l.config)
			if err != nil {
				t.Fatal(err)
			}
			writeOwnerTest(t, l.config, append(raw, '\n'), 0600)
		}},
		"price unknown": {"cost_unknown", func(_ *testing.T, _ *revisionLab, d *Driver) { d.Cost = nil }},
		"paid": {"ardia_policy_required", func(_ *testing.T, l *revisionLab, d *Driver) {
			one := 1
			d.Cost, l.Policy.Budget = &one, 1
		}},
		"two slots":       {"ardia_policy_required", func(_ *testing.T, _ *revisionLab, d *Driver) { d.Limit = 2 }},
		"assisted":        {"not_automatic", func(_ *testing.T, _ *revisionLab, d *Driver) { d.Mode = "assisted" }},
		"adapter version": {"adapter_not_approved", func(_ *testing.T, _ *revisionLab, d *Driver) { d.SHA = strings.Repeat("0", 64) }},
		"other launcher": {"ardia_terminal_required", func(_ *testing.T, l *revisionLab, d *Driver) {
			d.Path = filepath.Join(l.home, "provider")
			d.Supports = []string{"tool:git", "t3", firstTask, revisionTask}
		}},
		"official cli": {"ardia_terminal_required", func(_ *testing.T, l *revisionLab, d *Driver) {
			d.Path = filepath.Join(l.home, "fleet-openai-cli")
			d.Supports = []string{"tool:git", "t3", firstTask, revisionTask}
		}},
		"simulation": {"ardia_terminal_required", func(_ *testing.T, l *revisionLab, _ *Driver) { l.Simulated = true }},
	} {
		t.Run(name, func(t *testing.T) {
			l := revisionFixture(t)
			d := l.Policy.Providers["openai"]
			c.change(t, l, &d)
			// configure already replaced the pin inside the shared slice.
			l.Policy.Providers["openai"] = d
			out, err := l.run(0)
			p, ok := out.(Plan)
			if err != nil || !ok || !slices.Contains(p.Obstacles, c.want) {
				t.Fatal(out, err)
			}
			if s := state(t, l.Engine); len(l.actions) != 0 || len(s.Operations)+len(s.Machines)+len(s.Jobs) != 0 {
				t.Fatal("refusal had effects", l.actions)
			}
		})
	}
}

// The capability without a grant is refused for the historical task as well.
func TestRevisionCapabilityNeedsGrant(t *testing.T) {
	onMac(t)
	l := revisionFixture(t)
	command := l.command()
	l.Policy.CloudPool.RevisionCheck = nil
	if _, err := l.CloudRun(ctx, "revision", command, false, time.Time{}); !errors.Is(err, ErrPolicy) {
		t.Fatal(err)
	}
	out, err := turnRun(l.Engine, 0)
	if p, ok := out.(Plan); err != nil || !ok || !slices.Contains(p.Obstacles, "ardia_config_not_approved") || len(l.actions) != 0 {
		t.Fatal(out, err, l.actions)
	}
}

func TestRevisionOneTurn(t *testing.T) {
	onMac(t)
	for fault, want := range map[string][]string{
		"normal": {"preflight", "create", "bootstrap", "verify", "destroy"},
		"cut":    {"preflight", "create", "bootstrap", "check_bootstrap", "verify", "destroy", "check_archive"},
		"lost":   {"preflight", "create", "lookup", "bootstrap", "verify", "destroy"},
	} {
		t.Run(fault, func(t *testing.T) {
			l := revisionFixture(t)
			l.fault = fault
			dry, err := l.CloudRun(ctx, "revision", l.command(), true, time.Time{})
			if p, ok := dry.(Plan); err != nil || !ok || len(p.Obstacles) != 0 || !sameRevision(p.Task, &l.grant) || len(l.actions) != 0 {
				t.Fatal(dry, err)
			}
			out, err := l.run(time.Minute)
			if err != nil {
				t.Fatal(err)
			}
			if fault == "lost" {
				op, ok := out.(*Operation)
				if !ok || op.Status != "uncertain" {
					t.Fatal(out)
				}
				// Repeating the request only reports the unknown effect.
				if _, err := l.run(time.Minute); err != nil || l.count("create") != 1 || l.count("lookup") != 0 {
					t.Fatal(err, l.actions)
				}
				if _, err := l.Resume(ctx, op.ID); err != nil {
					t.Fatal(err)
				}
				if out, err = l.run(time.Minute); err != nil {
					t.Fatal(err)
				}
			}
			r, ok := out.(CloudResult)
			if !ok || r.Job.Status != "succeeded" || r.Job.Reason != revisionVerified || r.Job.ExitCode == nil || *r.Job.ExitCode != 0 ||
				r.Check == nil || !sameRevision(&r.Check.RevisionCheck, &l.grant) || r.Check.Observed != labTree || r.Check.Config != l.pin {
				t.Fatal(out)
			}
			if !slices.Equal(l.actions, want) {
				t.Fatal(l.actions)
			}
			task := hash(l.grant.wire())
			for i, got := range l.tasks {
				if got != task {
					t.Fatal("call without its task", l.actions[i])
				}
			}
			// The generation is part of the receipt. Archived is not released.
			s := state(t, l.Engine)
			j, m := s.Jobs["revision"], s.Machines[r.Job.Name]
			if s.Version != 18 || !j.validRevision() || m == nil || m.Generation != j.Generation || m.Phase != "cleanup_pending" ||
				used(s, "openai") != 1 || r.Cleanup.Stage != "cleanup_pending" || r.Cleanup.Reason != "archived" {
				t.Fatal(s.Version, m, r.Cleanup)
			}
			other := j
			other.Generation++
			if other.validRevision() {
				t.Fatal("receipt follows another generation")
			}
			n := len(l.actions)
			again, err := l.run(time.Minute)
			if err != nil || hash(again.(CloudResult).Job) != hash(r.Job) || len(l.actions) != n {
				t.Fatal(again, err, l.actions)
			}
			// The slot is still held, so another request cannot start.
			if _, err := l.CloudRun(ctx, "second", l.command(), false, time.Time{}); !errors.Is(err, ErrBusy) || len(l.actions) != n {
				t.Fatal(err, l.actions)
			}
			if _, err := l.ConfirmRelease(r.Cleanup.ID, r.Job.External, r.Job.Generation+1); !errors.Is(err, ErrConflict) {
				t.Fatal(err)
			}
			if op, err := l.ConfirmRelease(r.Cleanup.ID, r.Job.External, r.Job.Generation); err != nil || op.Status != "completed" {
				t.Fatal(op, err)
			}
			if s := state(t, l.Engine); len(s.Machines) != 0 || s.Jobs["revision"].ReceiptID != j.ReceiptID || len(l.actions) != n {
				t.Fatal(s.Machines, l.actions)
			}
		})
	}
}

// A successful inspection only authorizes the next check under the same
// ticket. Changing a journal or the approved policy before that check must
// keep the terminal untouched.
func (l *revisionLab) checkWaitWithdrawal(t *testing.T, root string, policy []byte) {
	t.Helper()
	s := state(t, l.Engine)
	current := s.Operations[provisionID("revision")]
	o := *current
	o.Ticket = NewID()
	o.set("running", "", l.now())
	s.Operations[o.ID] = &o
	r := Reply{Version: 1, Status: "uncertain", Reason: "turn_unfinished", ProbeID: o.Pending.ID, ExternalID: o.Pending.ExternalID}
	l.applyReply(s, &o, "check_bootstrap", r)
	next := *o.Pending
	next.Action = continueWait
	if o.Reason != waitReady || !l.ownerCall(s, &o, &next) {
		t.Fatal("valid pause refused", o.Reason)
	}
	config := filepath.Join(l.home, ".config", "fleet", "policy.json")
	journal := filepath.Join(root, "owner", "requests", l.createID+".json")
	for path, approved := range map[string][]byte{config: policy, journal: attachmentData(journal)} {
		if len(approved) == 0 {
			t.Fatal("missing test input")
		}
		writeOwnerTest(t, path, []byte("{}"), 0600)
		if l.ownerCall(s, &o, &next) {
			t.Fatal("continued after approval changed", filepath.Base(path))
		}
		writeOwnerTest(t, path, approved, 0600)
		if !l.ownerCall(s, &o, &next) {
			t.Fatal("original evidence could not be revalidated")
		}
	}
	writeOwnerTest(t, filepath.Join(root, "ardia", l.row["nonce"].(string)+".attach"), attachmentClaim(*o.Pending), 0600)
	if l.ownerCall(s, &o, &next) {
		t.Fatal("continued after another process claimed the terminal")
	}
}

func TestRevisionTurnWait(t *testing.T) {
	onMac(t)
	for _, fault := range []string{"once", "lost-read", "lost-result", "twice", "timeout", "disabled", "cancel", "expired", "withdrawn", "empty",
		"missing-owner", "wrong-nonce", "different-request", "bad-proof", "not-waiting", "observed", "claim", "row", "missing-probe", "wrong-probe", "wrong-id", "extra-boot"} {
		t.Run(fault, func(t *testing.T) {
			l := revisionFixture(t)
			if fault != "disabled" {
				d := l.Policy.Providers["openai"]
				d.Supports = append(d.Supports, ardiaAttachmentCapability)
				l.Policy.Providers["openai"] = d
			}
			policy, _ := json.Marshal(l.Policy)
			writeOwnerTest(t, filepath.Join(l.home, ".config", "fleet", "policy.json"), policy, 0600)
			root := filepath.Join(l.home, ".local", "state", "fleet", "openai")
			for _, name := range []string{"owner", "ardia"} {
				if err := os.MkdirAll(filepath.Join(root, name, "requests"), 0700); err != nil {
					t.Fatal(err)
				}
			}
			var intent Call
			var result Reply
			var attached map[string]any
			var observed map[string]any
			interrupted, cancel := context.WithCancel(ctx)
			defer cancel()
			l.Invoke = func(_ context.Context, c Call) Reply {
				if hash(c.Task) != hash(l.grant.wire()) {
					t.Fatal("revision changed")
				}
				if c.Action != "bootstrap" && c.Action != "check_bootstrap" && c.Action != continueWait &&
					c.Action != inspectAttachment && c.Action != startAttached {
					return l.adapter(t, c)
				}
				l.actions = append(l.actions, c.Action)
				orig := c
				orig.Action = "bootstrap"
				if c.Action == "bootstrap" {
					if intent.ID != "" {
						t.Fatal("second bootstrap")
					}
					intent = c
					nonce := l.row["nonce"].(string)
					owner := map[string]any{"requestId": l.createID, "nonce": nonce, "config": l.pin, "policy": attachmentDigest(policy),
						"stage": "waiting", "label": "fleet-oai-" + hash([]string{l.createID, nonce})[:24],
						"operator": "Synthetic", "tab": "tab-2", "window": "window-1", "waitFor": attachmentDigest(attachmentClaim(c))}
					switch fault {
					case "wrong-nonce":
						owner["nonce"] = strings.Repeat("b", 32)
					case "different-request":
						ep := *orig.Endpoint
						orig.Endpoint = &ep
						orig.Port++
						owner["waitFor"] = attachmentDigest(attachmentClaim(orig))
					case "not-waiting":
						owner["stage"] = "attaching"
					case "observed":
						owner["observed"] = true
					case "claim":
						writeOwnerTest(t, filepath.Join(root, "ardia", nonce+".attach"), attachmentClaim(c), 0600)
					case "row":
						writeOwnerTest(t, filepath.Join(root, "ardia", "requests", l.createID+".json"), []byte("{}"), 0600)
					}
					owner["proof"] = hash(owner)
					if fault == "bad-proof" {
						owner["proof"] = strings.Repeat("c", 64)
					}
					if fault != "missing-owner" {
						b, _ := json.Marshal(owner)
						writeOwnerTest(t, filepath.Join(root, "owner", "requests", l.createID+".json"), b, 0600)
					}
					if fault == "lost-read" {
						return problem("uncertain", "invalid_receipt")
					}
					return problem("uncertain", "turn_unfinished")
				}
				if hash(intent) != hash(orig) {
					t.Fatal("not the exact original request")
				}
				if fault == "empty" && c.Action == continueWait {
					// The click worked. Losing the first empty-prompt read must
					// recover through the attachment protocol on the same tab.
					nonce := l.row["nonce"].(string)
					writeOwnerTest(t, filepath.Join(root, "ardia", nonce+".attach"), attachmentClaim(orig), 0600)
					observed = map[string]any{"task": "https://chatgpt.com/local/" + c.ExternalID, "nonce": nonce, "model": "GPT-6 Luna Light",
						"environment": "Fleet RC97 T3 Lab", "finished": true, "ready": true, "control": false, "videos": 0, "desktop": true}
					attached = map[string]any{"requestId": l.createID, "stage": "attached", "policy": attachmentDigest(policy), "config": l.pin,
						"nonce": nonce, "label": "fleet-oai-" + hash([]string{l.createID, nonce})[:24], "tab": "tab-2", "window": "window-1",
						"operator": "Synthetic", "observed": observed}
					attached["proof"] = hash(attached)
					b, _ := json.Marshal(attached)
					writeOwnerTest(t, filepath.Join(root, "owner", "requests", l.createID+".json"), b, 0600)
					return problem("uncertain", "submission_unconfirmed")
				}
				if c.Action == inspectAttachment {
					if fault != "empty" || attached == nil {
						t.Fatal("unexpected attachment")
					}
					nonce := l.row["nonce"].(string)
					claim := attachmentClaim(orig)
					binding := map[string]any{"task": observed["task"], "nonce": nonce, "model": observed["model"],
						"environment": observed["environment"], "profile": "Synthetic\nPro", "maxTurns": 1, "maxExtraCents": 0}
					digest := attachmentDigest([]byte(strings.Join([]string{"ardia-attachment-v1", l.createID, c.ID, c.ExternalID, nonce, l.pin, attachmentDigest(claim)}, "\x00")))
					b, _ := json.Marshal(map[string]any{"requestId": l.createID, "phase": "armed", "binding": binding,
						"observed": observed, "bootstrap": json.RawMessage(claim), "attachmentProof": digest})
					writeOwnerTest(t, filepath.Join(root, "ardia", "requests", l.createID+".json"), b, 0600)
					return Reply{Version: 1, Status: "ok", Reason: "terminal_armed", ProbeID: c.ID, ExternalID: c.ExternalID}
				}
				if c.Action == "check_bootstrap" {
					if result.Status != "" {
						return result
					}
					r := Reply{Version: 1, Status: "uncertain", Reason: "turn_unfinished", ProbeID: c.ID, ExternalID: c.ExternalID}
					if attached != nil {
						r.Reason = "attachment_unconfirmed"
					}
					switch fault {
					case "cancel":
						if l.count("check_bootstrap") == 1 {
							cancel()
						}
					case "missing-probe":
						r.ProbeID = ""
					case "wrong-probe":
						r.ProbeID = "ardia-" + strings.Repeat("0", 64)
					case "wrong-id":
						r.ExternalID = "other"
					case "extra-boot":
						r.BootID = strings.Repeat("b", 64)
					}
					return r
				}
				if fault == "timeout" || fault == "twice" && l.count(continueWait) == 1 {
					return problem("uncertain", "turn_unfinished")
				}
				if result.Status != "" {
					t.Fatal("second terminal")
				}
				// Generate the adapter's normal preparation for this one wait.
				result = l.adapter(t, orig)
				l.actions = l.actions[:len(l.actions)-1]
				result.ProbeID = c.ID
				if fault == "lost-result" {
					return problem("uncertain", "invalid_receipt")
				}
				return result
			}
			if fault == "withdrawn" {
				if _, err := l.run(0); err != nil {
					t.Fatal(err)
				}
				l.checkWaitWithdrawal(t, root, policy)
				return
			}
			// A ticket can end between the owner's check and the first write.
			// Neither cancelling the check nor taking over an expired ticket
			// authorizes repeating the bootstrap.
			if fault == "cancel" || fault == "expired" {
				out, err := l.run(0)
				op, ok := out.(*Operation)
				if err != nil || !ok || !l.ResumeTurnWait(op) || l.count(continueWait) != 0 {
					t.Fatal("expected a sealed pause", out, err, l.actions)
				}
				if fault == "cancel" {
					op, err = l.Resume(interrupted, op.ID)
					if err != nil || op.Reason != "interrupted" || !l.ResumeTurnWait(op) || l.count(continueWait) != 0 ||
						!slices.ContainsFunc(op.Events, func(ev Event) bool { return ev.Reason == waitReady }) {
						t.Fatal("wait cancelled before attach", op, err, l.actions)
					}
				} else {
					now := l.now()
					l.Now = func() time.Time { return now }
					if err := l.update(func(s *State) error {
						current := s.Operations[op.ID]
						current.Ticket = NewID()
						current.Until = now.Add(8 * time.Minute)
						current.set("running", waitIssued, now)
						return nil
					}); err != nil {
						t.Fatal(err)
					}
					live, err := l.Resume(ctx, op.ID)
					if err != nil || live.Status != "running" || l.ResumeTurnWait(live) || l.count("check_bootstrap") != 0 {
						t.Fatal("live ticket was disturbed", live, err, l.actions)
					}
					now = live.Until
					if !l.ResumeTurnWait(live) {
						t.Fatal("expired ticket hid recovery")
					}
				}
				checks := l.count("check_bootstrap")
				op, err = l.Resume(ctx, op.ID)
				if err != nil || op.Status != "completed" || l.count("check_bootstrap") != checks+1 ||
					l.count("create") != 1 || l.count("bootstrap") != 1 || l.count(continueWait) != 1 || l.count("verify") != 1 {
					t.Fatal(op, err, l.actions)
				}
				return
			}
			out, err := l.run(time.Minute)
			if err != nil || l.count("create") != 1 || l.count("bootstrap") != 1 {
				t.Fatal(err, l.actions)
			}
			switch fault {
			case "once", "lost-read", "lost-result", "twice", "empty":
				if fault == "empty" && !slices.Equal(l.actions, []string{"preflight", "create", "bootstrap", "check_bootstrap",
					continueWait, "check_bootstrap", inspectAttachment, startAttached, "verify", "destroy"}) {
					t.Fatal("expected one wait followed by attachment recovery", l.actions)
				}
				want := 1
				if fault == "twice" {
					want++
				}
				got, ok := out.(CloudResult)
				if !ok || got.Job.Reason != revisionVerified || l.count(continueWait) != want || l.count("verify") != 1 || l.count("destroy") != 1 {
					t.Fatal(out, l.actions)
				}
			default:
				op, ok := out.(*Operation)
				if !ok || op.Pending == nil || op.Pending.ID != intent.ID || op.Status != "uncertain" ||
					len(state(t, l.Engine).Machines) != 1 || l.count("verify")+l.count("destroy") != 0 {
					t.Fatal(out, l.actions)
				}
				if fault == "timeout" {
					if !l.ResumeTurnWait(op) || l.count(continueWait) != ardiaChecks || ardiaWaiting(op) {
						t.Fatal("unbounded wait or lost manual recovery", l.actions)
					}
					for _, why := range []string{"invalid_receipt", "interrupted", "lease_expired", "turn_unconfirmed"} {
						lost := *op
						lost.Reason = why
						if !l.ResumeTurnWait(&lost) {
							t.Fatal("did not offer an inspection", why)
						}
					}
					for _, why := range []string{"manual_reconciliation_required", "identity_mismatch", "duplicate_identity", "duplicate_environment", "missing_identity"} {
						lost := *op
						lost.Reason = why
						if l.ResumeTurnWait(&lost) {
							t.Fatal("offered a continuation despite conflict", why)
						}
					}
				} else if fault == "disabled" && l.ResumeTurnWait(op) {
					t.Fatal("offered a continuation without the approved capability")
				} else if l.count(continueWait) != 0 {
					t.Fatal("continued without proof", l.actions)
				}
			}
		})
	}
}

func TestRevisionRefusedBeforeSend(t *testing.T) {
	onMac(t)
	for fault, status := range map[string]string{"refuse": "failed", "refuse-bad": "uncertain", "refuse-roundtrip": "uncertain", "missing": "uncertain"} {
		t.Run(fault, func(t *testing.T) {
			l := revisionFixture(t)
			l.fault = fault
			out, err := l.run(time.Minute)
			op, ok := out.(*Operation)
			if err != nil || !ok || op.Status != status {
				t.Fatal(out, err)
			}
			held := 1
			if status == "failed" {
				held = 0
			}
			if s := state(t, l.Engine); len(s.Machines) != held || len(s.Jobs) != 0 || !slices.Equal(l.actions, []string{"preflight", "create"}) {
				t.Fatal(s.Machines, l.actions)
			}
		})
	}
}

// Definitive refusals are results: one exit code each, sealed and archived.
func TestRevisionExitStates(t *testing.T) {
	onMac(t)
	seen := map[int]bool{}
	for state0, code := range revisionExits {
		t.Run(state0, func(t *testing.T) {
			l := revisionFixture(t)
			l.state, l.exit, l.tree = state0, code, ""
			status, reason := "failed", state0
			switch state0 {
			case "verified":
				l.tree, status, reason = labTree, "succeeded", revisionVerified
			case revisionTreeMismatch:
				l.state, l.exit, l.tree = "verified", 0, strings.Repeat("3", 40)
			}
			out, err := l.run(time.Minute)
			r, ok := out.(CloudResult)
			if err != nil || !ok || r.Job.Status != status || r.Job.Reason != reason || r.Job.ExitCode == nil || *r.Job.ExitCode != code || seen[code] ||
				r.Check.State != state0 || r.Check.ExitCode != code || !journalHash.MatchString(r.Job.ReceiptID) || r.Cleanup.Reason != "archived" {
				t.Fatal(out, err)
			}
			seen[code] = true
			if s := state(t, l.Engine); !s.Jobs["revision"].validRevision() || used(s, "openai") != 1 || l.count("create") != 1 {
				t.Fatal(s.Jobs, l.actions)
			}
			if _, err := l.ConfirmRelease(r.Cleanup.ID, r.Job.External, r.Job.Generation); err != nil {
				t.Fatal(err)
			}
		})
	}
}

// The terminal reports what it could not decide as a failed probe. That is not
// a result: no exit code, no job, no archive and no second creation.
func TestRevisionInconclusiveProbe(t *testing.T) {
	onMac(t)
	for _, reason := range []string{"probe_revision", "probe_other", "first_task_mismatch", "first_task_missing"} {
		t.Run(reason, func(t *testing.T) {
			l := revisionFixture(t)
			l.Invoke = func(_ context.Context, c Call) Reply {
				if c.Action != "bootstrap" && c.Action != "check_bootstrap" {
					return l.adapter(t, c)
				}
				l.actions = append(l.actions, c.Action)
				if reason == "probe_revision" || reason == "probe_other" {
					return problem("failed", reason)
				}
				return problem("uncertain", reason)
			}
			want := reason
			if reason == "probe_other" {
				want = "turn_unconfirmed"
			}
			var pending string
			for range 2 {
				out, err := l.run(20 * time.Millisecond)
				op, ok := out.(*Operation)
				if err != nil || !ok || op.Status != "uncertain" || op.Stage != "bootstrap" ||
					op.Reason != want || op.Pending == nil || op.Pending.ID == "" ||
					(pending != "" && op.Pending.ID != pending) {
					t.Fatal(out, err)
				}
				pending = op.Pending.ID
			}
			if err := l.reapCloud(ctx, state(t, l.Engine)); err != nil {
				t.Fatal(err)
			}
			if s := state(t, l.Engine); len(s.Jobs) != 0 || len(s.Machines) != 1 || l.count("create") != 1 || l.count("bootstrap") != 1 ||
				l.count("check_bootstrap") > ardiaChecks || l.count("verify")+l.count("destroy") != 0 {
				t.Fatal(s.Jobs, l.actions)
			}
		})
	}
}

func TestRevisionVerifyWaitsForFrame(t *testing.T) {
	onMac(t)
	l := revisionFixture(t)
	var id string
	l.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "verify" {
			if id == "" {
				id = c.ID
				l.actions = append(l.actions, c.Action)
				return problem("blocked", "result_not_visible")
			}
			if id != c.ID {
				t.Fatal("new verification")
			}
		}
		return l.adapter(t, c)
	}
	out, err := l.run(time.Minute)
	r, ok := out.(CloudResult)
	if err != nil || !ok || r.Job.Status != "succeeded" || r.Job.ReceiptID == "" || r.Job.ExitCode == nil ||
		*r.Job.ExitCode != 0 || !slices.Equal(l.actions, []string{"preflight", "create", "bootstrap", "verify", "verify", "destroy"}) {
		t.Fatal(out, err, l.actions)
	}
}

// A failed local journal write is not a negative result from the Git command.
// Resume may only ask for verification of the same turn.
func TestRevisionFailedVerify(t *testing.T) {
	onMac(t)
	for _, reason := range []string{"internal_error", "record_changed", "state_corrupt", "request_conflict", "task_closed", "invalid_receipt", "identity_mismatch"} {
		t.Run(reason, func(t *testing.T) {
			l := revisionFixture(t)
			var original string
			l.Invoke = func(_ context.Context, c Call) Reply {
				if c.Action == "verify" {
					if original == "" {
						original = c.ID
						l.actions = append(l.actions, c.Action)
						switch reason {
						case "task_closed":
							return problem("blocked", reason)
						case "invalid_receipt":
							return problem("ok", "")
						case "identity_mismatch":
							return Reply{Version: 1, Status: "ok", Verified: true, ExternalID: c.ExternalID,
								EnvironmentID: c.EnvironmentID, BootID: strings.Repeat("d", 64)}
						default:
							return problem("failed", reason)
						}
					}
					if c.ID != original {
						t.Fatal("verification changed")
					}
				}
				return l.adapter(t, c)
			}
			out, err := l.run(time.Minute)
			op, ok := out.(*Operation)
			if err != nil || !ok || op.Status != "uncertain" || op.Reason != reason || op.Pending == nil || op.Pending.ID != original {
				t.Fatal(out, err, l.actions)
			}
			if changed, err := l.reconcileTurns(ctx, state(t, l.Engine)); err != nil || changed {
				t.Fatal("unconfirmed task settled", changed, err)
			}
			if err := l.reapCloud(ctx, state(t, l.Engine)); err != nil {
				t.Fatal(err)
			}
			s := state(t, l.Engine)
			if len(s.Jobs) != 0 || used(s, "openai") != 1 || !slices.Equal(l.actions, []string{"preflight", "create", "bootstrap", "verify"}) {
				t.Fatal(s.Jobs, l.actions)
			}
			if reason == "identity_mismatch" {
				after, err := l.Resume(ctx, op.ID)
				if err != nil || !identityConflict(op) || !identityConflict(after) || l.count("verify") != 1 || l.count("destroy") != 0 {
					t.Fatal("mismatched boot must require reconciliation", after, err, l.actions)
				}
				return
			}
			if _, err := l.Resume(ctx, op.ID); err != nil {
				t.Fatal(err, l.actions)
			}
			out, err = l.run(time.Minute)
			got, ok := out.(CloudResult)
			if err != nil || !ok || got.Job.Status != "succeeded" || got.Job.ExitCode == nil || *got.Job.ExitCode != 0 ||
				got.Check == nil || got.Job.ReceiptID == "" || got.Cleanup == nil || got.Cleanup.Reason != "archived" ||
				!slices.Equal(l.actions, []string{"preflight", "create", "bootstrap", "verify", "verify", "destroy"}) {
				t.Fatal(out, err, l.actions)
			}
		})
	}
}

// Contradictory evidence gives no exit code and no permission to archive.
func TestRevisionUnconfirmed(t *testing.T) {
	onMac(t)
	type row = map[string]any
	set := func(key string, v any) func(_, _, result row) { return func(_, _, r row) { r[key] = v } }
	for name, edit := range map[string]func(row, prep, result row){
		"exit code":         set("exitCode", 11),
		"no exit code":      func(_, _, r row) { delete(r, "exitCode") },
		"unknown state":     set("state", "passed"),
		"claimed mismatch":  func(_, _, r row) { r["state"], r["exitCode"] = revisionTreeMismatch, 14 },
		"no tree":           func(_, _, r row) { delete(r, "tree") },
		"tree not proven":   set("tree", strings.Repeat("3", 40)),
		"proof":             set("blob", strings.Repeat("4", 40)),
		"roundtrip result":  set("id", firstTask),
		"no result":         func(_, p, _ row) { delete(p, "firstTask") },
		"no terminal":       func(_, p, _ row) { p["t3"] = false },
		"short window":      func(_, p, _ row) { p["window"] = []int{1, 2} },
		"tool observations": func(r, _, _ row) { r["toolBinding"] = strings.Repeat("a", 64) },
	} {
		t.Run(name, func(t *testing.T) {
			l := revisionFixture(t)
			l.edit = func(r, p, result map[string]any) { edit(r, p, result) }
			out, err := l.run(time.Minute)
			r, ok := out.(CloudResult)
			if err != nil || !ok || r.Job.Status != "uncertain" || r.Job.ExitCode != nil || r.Job.ReceiptID != "" || r.Check != nil || r.Cleanup != nil {
				t.Fatal(out, err)
			}
			if _, err := l.reconcileTurns(ctx, state(t, l.Engine)); err != nil {
				t.Fatal(err)
			}
			if err := l.reapCloud(ctx, state(t, l.Engine)); err != nil {
				t.Fatal(err)
			}
			if s := state(t, l.Engine); len(s.Jobs) != 0 || len(s.Machines) != 1 || l.count("destroy") != 0 || l.count("create") != 1 {
				t.Fatal(s.Jobs, l.actions)
			}
		})
	}
}

// The body, its destination and the original request must agree in the record
// of the terminal that ran them.
func TestRevisionTerminalDiverges(t *testing.T) {
	onMac(t)
	type row = map[string]any
	for name, edit := range map[string]func(r, binding, boot row){
		"body":          func(_, b, _ row) { b["message"] = "Script SHA256 " + strings.Repeat("c", 64) },
		"body suffix":   func(_, b, _ row) { b["message"] = b["message"].(string) + " and more" },
		"no body":       func(_, b, _ row) { delete(b, "message") },
		"environment":   func(_, b, _ row) { b["environment"] = "Production" },
		"external task": func(_, b, _ row) { b["task"] = "https://chatgpt.com/local/other" },
		"nonce":         func(_, b, _ row) { b["nonce"] = strings.Repeat("f", 32) },
		"two turns":     func(_, b, _ row) { b["maxTurns"] = 2 },
		"cost":          func(_, b, _ row) { b["maxExtraCents"] = 1 },
		"no cost limit": func(_, b, _ row) { delete(b, "maxExtraCents") },
		"generation":    func(_, _, b row) { b["generation"] = 2 },
		"port":          func(_, _, b row) { b["port"] = 1 },
		"revision":      func(_, _, b row) { b["task"] = TaskCall{revisionTask, "fleet-lab", labTree} },
		"no task":       func(_, _, b row) { delete(b, "task") },
		"still open":    func(r, _, _ row) { r["phase"] = "observed" },
		"closing":       func(r, _, _ row) { r["phase"] = "closing" },
		"other frame":   func(r, _, _ row) { r["second"] = "ac" },
		"not closed":    func(r, _, _ row) { delete(r, "closeProof") },
		"other request": func(r, _, _ row) { r["requestId"] = "step-" + strings.Repeat("a", 64) },
	} {
		t.Run(name, func(t *testing.T) {
			l := revisionFixture(t)
			l.terminal = func(r, b, boot map[string]any) { edit(r, b, boot) }
			out, err := l.run(time.Minute)
			r, ok := out.(CloudResult)
			if err != nil || !ok || r.Job.Status != "uncertain" || r.Job.Reason != "terminal_unconfirmed" || r.Job.ExitCode != nil || r.Check != nil ||
				l.count("destroy") != 0 || l.count("create") != 1 || len(state(t, l.Engine).Jobs) != 0 {
				t.Fatal(out, err, l.actions)
			}
		})
	}
}

// A journal that names another task never leaves the terminal stage.
func TestRevisionJournalOfAnotherTask(t *testing.T) {
	onMac(t)
	for name, edit := range map[string]func(map[string]any){
		"roundtrip": func(r map[string]any) { r["firstTask"] = firstTask; delete(r, "task") },
		"revision":  func(r map[string]any) { r["task"] = TaskCall{revisionTask, "fleet-lab", labTree} },
		"project":   func(r map[string]any) { r["task"] = TaskCall{revisionTask, "other-lab", labCommit} },
		"no task":   func(r map[string]any) { delete(r, "task") },
		"account":   func(r map[string]any) { r["accountRef"] = "acct-" + strings.Repeat("c", 24) },
	} {
		t.Run(name, func(t *testing.T) {
			l := revisionFixture(t)
			l.edit = func(r, _, _ map[string]any) { edit(r) }
			out, err := l.run(time.Second)
			op, ok := out.(*Operation)
			if err != nil || !ok || op.Status != "uncertain" || l.count("verify")+l.count("destroy") != 0 || l.count("create") != 1 {
				t.Fatal(out, err, l.actions)
			}
		})
	}
}

// Withdrawing or changing any approval stops the original request where it is.
// Restoring it only inspects: there is no second creation.
func TestRevisionWithdrawn(t *testing.T) {
	onMac(t)
	for name, change := range map[string]func(*CloudPool){
		"grant":    func(p *CloudPool) { p.RevisionCheck = nil },
		"revision": func(p *CloudPool) { p.RevisionCheck.Revision = labTree },
		"tree":     func(p *CloudPool) { p.RevisionCheck.Tree = labCommit },
		"project":  func(p *CloudPool) { p.RevisionCheck.Project = "other-lab" },
	} {
		t.Run(name, func(t *testing.T) {
			l := revisionFixture(t)
			l.fault = "lost"
			out, err := l.run(0)
			op, ok := out.(*Operation)
			if err != nil || !ok || op.Status != "uncertain" {
				t.Fatal(out, err)
			}
			before, saved := len(l.actions), *l.Policy.CloudPool.RevisionCheck
			change(l.Policy.CloudPool)
			if op, err = l.Resume(ctx, op.ID); err != nil || op.Status != "uncertain" || op.Reason != "revision_not_approved" {
				t.Fatal(op, err)
			}
			if _, err := l.run(0); err == nil && name != "tree" {
				t.Fatal("original command still accepted")
			}
			if s := state(t, l.Engine); len(l.actions) != before || len(s.Machines) != 1 {
				t.Fatal(l.actions)
			}
			l.Policy.CloudPool.RevisionCheck = &saved
			if _, err = l.Resume(ctx, op.ID); err != nil {
				t.Fatal(err)
			}
			out, err = l.run(time.Minute)
			if r, ok := out.(CloudResult); err != nil || !ok || r.Job.Reason != revisionVerified || l.count("create") != 1 || l.count("lookup") != 1 {
				t.Fatal(out, err, l.actions)
			}
		})
	}
}

// A client that dies after the turn leaves the manager enough to finish. The
// job and archive come from the original journal, with no message to repeat.
func TestRevisionManagerFinishes(t *testing.T) {
	onMac(t)
	l := revisionFixture(t)
	l.state, l.exit, l.tree = "revision_missing", 11, ""
	name := DefaultName("cloud", "revision")
	req := Request{Action: "create", ID: provisionID("revision"), Name: name, Provider: "openai", Profile: "openai-task", File: l.Policy.CloudPool.File,
		JobID: "revision", JobIntent: cloudBinding(cloudIntent("openai-task", name, l.grant.bound())), ArdiaPolicy: l.ownerPolicy(), Task: &l.grant}
	// Without the bound tree and profile the operation is not a pool turn.
	loose := req
	loose.JobIntent = cloudBinding(cloudIntent("openai-task", name, l.command()))
	if _, err := l.Submit(ctx, loose, false); !errors.Is(err, ErrPolicy) || len(l.actions) != 0 {
		t.Fatal(err, l.actions)
	}
	submit(t, l.Engine, req, "completed")
	if s := state(t, l.Engine); len(s.Jobs) != 0 {
		t.Fatal(s.Jobs)
	}
	for range 2 {
		if _, err := l.reconcileTurns(ctx, state(t, l.Engine)); err != nil {
			t.Fatal(err)
		}
		if err := l.reapCloud(ctx, state(t, l.Engine)); err != nil {
			t.Fatal(err)
		}
	}
	s := state(t, l.Engine)
	j := s.Jobs["revision"]
	if j.Reason != "revision_missing" || j.ExitCode == nil || *j.ExitCode != 11 || s.Machines[name].Phase != "cleanup_pending" ||
		!slices.Equal(l.actions, []string{"preflight", "create", "bootstrap", "verify", "destroy"}) {
		t.Fatal(j, l.actions)
	}
	if r, err := l.QueryJob(ctx, "status", "revision"); err != nil || r.ReceiptID != j.ReceiptID {
		t.Fatal(r, err)
	}
}

// The stored receipt cannot be moved to another result, approval or machine.
func TestRevisionReceiptSealed(t *testing.T) {
	onMac(t)
	l := revisionFixture(t)
	if _, err := l.run(time.Minute); err != nil {
		t.Fatal(err)
	}
	good, err := store.ReadContext(ctx, l.Path)
	if err != nil {
		t.Fatal(err)
	}
	for name, change := range map[string]func(*Job){
		"exit code":  func(j *Job) { n := 11; j.ExitCode = &n },
		"no code":    func(j *Job) { j.ExitCode = nil },
		"status":     func(j *Job) { j.Status = "failed" },
		"revision":   func(j *Job) { j.Check.Revision = labTree },
		"both trees": func(j *Job) { j.Check.Tree, j.Check.Observed = labCommit, labCommit },
		"project":    func(j *Job) { j.Check.Project = "other-lab" },
		"profile":    func(j *Job) { j.Check.Profile = "sha256:" + strings.Repeat("a", 64) },
		"account":    func(j *Job) { j.Check.Account = "acct-" + strings.Repeat("c", 24) },
		"config":     func(j *Job) { j.Check.Config = strings.Repeat("c", 64) },
		"proof":      func(j *Job) { j.Check.Proof = labTree },
		"body":       func(j *Job) { j.Check.Script = strings.Repeat("c", 64) },
		"generation": func(j *Job) { j.Generation++ },
		"boot":       func(j *Job) { j.Boot = strings.Repeat("d", 64) },
		"task":       func(j *Job) { j.External = "12345678-0000-0000-0000-123456789abd" },
		"adapter":    func(j *Job) { j.Adapter = strings.Repeat("c", 64) },
		"receipt":    func(j *Job) { j.ReceiptID = strings.Repeat("c", 64) },
	} {
		var s State
		if json.Unmarshal(good, &s) != nil || !s.validJobs() {
			t.Fatal("invalid fixture")
		}
		j := s.Jobs["revision"]
		change(&j)
		s.Jobs["revision"] = j
		raw, _ := json.Marshal(s)
		if _, err := l.decode(raw); !errors.Is(err, ErrState) {
			t.Fatal(name, err)
		}
	}
	// A reader of format 17 would drop the receipt, so it must not open this.
	if _, err := l.decode([]byte(strings.Replace(string(good), `"version":18`, `"version":17`, 1))); !errors.Is(err, ErrState) {
		t.Fatal(err)
	}
}

// Read a real commit whose tree carries scripts, attributes and hooks. The
// commands of the contract return its tree and execute none of them.
func TestRevisionProofMatchesGit(t *testing.T) {
	bin, err := exec.LookPath("git")
	if err != nil {
		t.Skip("git")
	}
	dir, mark := t.TempDir(), filepath.Join(t.TempDir(), "executed")
	git := func(stdin string, args ...string) string {
		t.Helper()
		cmd := exec.Command(bin, append([]string{"-c", "core.hooksPath=/dev/null", "-C", dir}, args...)...)
		cmd.Env = []string{"PATH=/usr/bin:/bin", "HOME=" + dir, "LANG=C", "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null",
			"GIT_NO_REPLACE_OBJECTS=1", "GIT_NO_LAZY_FETCH=1", "GIT_TERMINAL_PROMPT=0",
			"GIT_AUTHOR_NAME=lab", "GIT_AUTHOR_EMAIL=lab@invalid", "GIT_COMMITTER_NAME=lab", "GIT_COMMITTER_EMAIL=lab@invalid"}
		cmd.Stdin = strings.NewReader(stdin)
		out, err := cmd.Output()
		if err != nil {
			t.Fatal(args, err)
		}
		return strings.TrimSpace(string(out))
	}
	git("", "init", "-q", "--object-format=sha1", ".")
	script := "#!/bin/sh\ntouch " + mark + "\n"
	writeOwnerTest(t, filepath.Join(dir, "build.sh"), []byte(script), 0700)
	writeOwnerTest(t, filepath.Join(dir, ".gitattributes"), []byte("* filter=lab diff=lab\n"), 0600)
	git("", "add", ".")
	git("", "commit", "-q", "-m", "lab")
	commit := git("", "rev-parse", "HEAD")
	for _, hook := range []string{"post-checkout", "reference-transaction", "pre-auto-gc"} {
		if err := os.MkdirAll(filepath.Join(dir, ".git", "hooks"), 0700); err != nil {
			t.Fatal(err)
		}
		writeOwnerTest(t, filepath.Join(dir, ".git", "hooks", hook), []byte(script), 0700)
	}
	if kind := git("", "cat-file", "-t", commit); kind != "commit" {
		t.Fatal(kind)
	}
	tree := git("", "rev-parse", "--verify", commit+"^{tree}")
	git("", "rev-list", "--objects", "--no-walk", commit)
	c := &RevisionCheck{revisionTask, "fleet-lab", ardiaProfilePin, commit, tree}
	r := &turnRecord{Nonce: strings.Repeat("0123456789abcdef", 2), Name: "cloud-abc", Generation: 3}
	text := "fleet git-revision-v1 nonce=" + r.Nonce + " name=cloud-abc generation=3 project=fleet-lab revision=" + commit + " state="
	if !c.valid() || r.revisionProof(c, "verified", tree) != git(text+"verified tree="+tree+"\n", "hash-object", "--stdin") ||
		r.revisionProof(c, "revision_missing", "") != git(text+"revision_missing tree=-\n", "hash-object", "--stdin") {
		t.Fatal("proof differs from git")
	}
	if _, err := os.Lstat(mark); !os.IsNotExist(err) {
		t.Fatal("the revision was executed", err)
	}
}

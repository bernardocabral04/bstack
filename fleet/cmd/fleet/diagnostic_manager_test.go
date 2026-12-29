package main

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"syscall"
	"testing"
	"time"
)

const (
	diagnosticGit = `{"state":"receipt_verified","source":"signed_https","receipt":"FLEET_RC69 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","threadRef":"task-0123456789abcdef01234567","canSend":false,"vmAttestation":false}`
	diagnosticVM  = `{"version":1,"id":"rc69-anthropic","status":"ok","reason":"verified","bootDigest":"123456789abc","origin":"another_machine","key":"used","sessionSource":"routine_fire","canSend":false,"storedOnce":true,"keyDeleted":true,"exactRepetitionNotStored":true,"otherResultRefused":true,"sameAnswer":true}`
)

type managerLab struct {
	t                 *testing.T
	home              string
	openai, anthropic diagnosticTest
}

// Both pilots in one temporary home, each with its own journal and launcher.
func newManagerLab(t *testing.T) managerLab {
	t.Helper()
	home := poolHome(t, `{"pools":{"cloud":{"members":[],"strategy":"capacity"}}}`)
	return managerLab{t, home, diagnosticInstall(t, home, "rc69", "openai"), diagnosticInstall(t, home, "rc69", "anthropic")}
}

func (l managerLab) sha(d diagnosticTest) string {
	return d.args[len(d.args)-2]
}

func (l managerLab) policy(more string) {
	l.t.Helper()
	dir := filepath.Join(l.home, ".local/state/fleet/rc69")
	if err := os.MkdirAll(dir, 0700); err != nil {
		l.t.Fatal(err)
	}
	raw := `{"version":1,"manager":{"id":"rc69-test","failoverSeconds":3},"diagnostics":{"openai":"` + l.sha(l.openai) + `","anthropic":"` + l.sha(l.anthropic) + `"}` + more + `}`
	if err := os.WriteFile(filepath.Join(dir, "policy.json"), []byte(raw), 0600); err != nil {
		l.t.Fatal(err)
	}
}

// A separate process, killed or stopped like the real one.
func (l managerLab) daemon(action string) *exec.Cmd {
	l.t.Helper()
	cmd := exec.Command(os.Args[0], "fleet-cli", "daemon", action, "--diagnostic", "rc69", "--json")
	if err := cmd.Start(); err != nil {
		l.t.Fatal(err)
	}
	l.t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	return cmd
}

func (l managerLab) status() (manager, requests map[string]any) {
	l.t.Helper()
	data := command(l.t, 0, "daemon", "status", "--diagnostic", "rc69").Data.(map[string]any)
	return data["manager"].(map[string]any), data["requests"].(map[string]any)
}

func (l managerLab) until(what string, ok func(manager, requests map[string]any) bool) {
	l.t.Helper()
	for end := time.Now().Add(25 * time.Second); time.Now().Before(end); time.Sleep(200 * time.Millisecond) {
		if ok(l.status()) {
			return
		}
	}
	m, r := l.status()
	l.t.Fatal("timeout: ", what, m, r)
}

func active(m, _ map[string]any) bool { return m["active"] == true }

func field(requests map[string]any, id, name string) any {
	r, _ := requests[id].(map[string]any)
	return r[name]
}

func TestDiagnosticManager(t *testing.T) {
	l := newManagerLab(t)
	const url = "https://lab.invalid"
	fire := []string{"--included-only", "--", "identity-v1", "trig_abcdefgh"}
	reason := func(r result, want string) {
		t.Helper()
		if len(r.Reasons) != 1 || r.Reasons[0].Code != want {
			t.Fatal(want, r)
		}
	}

	// Without the private opt-in nothing can be sent.
	command(t, 3, "daemon", "start", "--once", "--diagnostic", "rc69")
	reason(l.anthropic.call(3, fire...), "manager_not_configured")
	l.policy(`,"budgetCents":1`)
	reason(l.anthropic.call(3, fire...), "invalid_policy")
	l.policy("")
	reason(l.anthropic.call(3, fire...), "manager_inactive")
	l.anthropic.check("")

	first := l.daemon("start")
	l.until("manager", active)
	r := l.openai.call(0, "--dry-run", "--", "git-roundtrip-v1", url)
	digest := r.Data.(map[string]any)["evidence"].(map[string]any)["digest"].(string)
	send := []string{"--included-only", "--confirm", digest, "--", "git-roundtrip-v1", url}
	reason(l.openai.call(5, send...), "result_pending")
	l.anthropic.write("lost", "1")
	reason(l.anthropic.call(5, fire...), "reconcile_only")
	reason(l.openai.call(5, send...), "reconcile_only")
	reason(l.anthropic.call(5, fire...), "reconcile_only")
	l.until("first readings", func(_, r map[string]any) bool {
		return field(r, "rc69-openai", "checks") != nil && field(r, "rc69-anthropic", "checks") != nil
	})

	// The manager dies with both requests open. The observer takes over by
	// itself and collects the two receipts. Nobody runs the CLI meanwhile.
	watcher := l.daemon("watch")
	if err := first.Process.Kill(); err != nil {
		t.Fatal(err)
	}
	_ = first.Wait()
	l.openai.write("answer", diagnosticGit)
	l.anthropic.write("answer", strings.Replace(diagnosticVM, "routine_fire", "official_routine_history", 1))
	l.until("recovery", func(m, r map[string]any) bool {
		return m["epoch"] == float64(2) && field(r, "rc69-openai", "status") == "succeeded" && field(r, "rc69-anthropic", "status") == "succeeded"
	})
	_, requests := l.status()
	if field(requests, "rc69-openai", "epoch") != float64(2) || field(requests, "rc69-openai", "automatic") != true || field(requests, "rc69-anthropic", "automatic") != false {
		t.Fatal(requests)
	}

	// A clean stop releases the grant and keeps the answers.
	if err := watcher.Process.Signal(syscall.SIGTERM); err != nil {
		t.Fatal(err)
	}
	if err := watcher.Wait(); err != nil {
		t.Fatal(err)
	}
	if m, _ := l.status(); m["active"] != false {
		t.Fatal(m)
	}
	before := map[string]string{}
	for _, d := range []diagnosticTest{l.openai, l.anthropic} {
		b, err := os.ReadFile(filepath.Join(d.dir, "calls"))
		if err != nil || strings.Count(string(b), "send")+strings.Count(string(b), "fire") != 1 {
			t.Fatal(string(b), err)
		}
		before[d.dir] = strings.Join(strings.Fields(string(b)), " ")
		if err := os.Remove(filepath.Join(d.dir, "answer")); err != nil {
			t.Fatal(err)
		}
		a, b2 := d.call(0, "--verify-only"), d.call(0, "--verify-only")
		if a.Status != "succeeded" || !reflect.DeepEqual(a.Data, b2.Data) {
			t.Fatal(a, b2)
		}
		d.check(before[d.dir])
	}
	reason(l.openai.call(5, send...), "reconcile_only")
	l.openai.check(before[l.openai.dir])

	// Neither secrets nor addresses, no daily state and no available machine.
	raw, err := os.ReadFile(filepath.Join(l.home, ".local/state/fleet/rc69/fleet.sqlite"))
	if err != nil {
		t.Fatal(err)
	}
	for _, private := range []string{"test-only", "trig_", "https://"} {
		if strings.Contains(string(raw), private) {
			t.Fatal("persisted ", private)
		}
	}
	for _, path := range []string{".local/state/fleet/live", ".config/fleet"} {
		if _, err := os.Stat(filepath.Join(l.home, path)); !os.IsNotExist(err) {
			t.Fatal(path, err)
		}
	}
	if r := command(t, 0, "status"); len(r.Data.(map[string]any)["machines"].(map[string]any)) != 0 {
		t.Fatal(r)
	}
}

// Without a manager, RC69 answers a query exactly like RC68. With one, an
// attempt made by the launcher alone is handed over for reading.
func TestDiagnosticManagerQuery(t *testing.T) {
	l := newManagerLab(t)
	if r := l.openai.call(5, "--verify-only"); r.Reasons[0].Code != "attempt_unconfirmed" {
		t.Fatal(r)
	}
	l.openai.write("attempt.json", "{}")
	l.openai.write("answer", strings.Replace(diagnosticGit, "RC69", "RC68", 1))
	l.openai.call(5, "--verify-only")
	l.openai.write("answer", diagnosticGit)
	direct := l.openai.call(0, "--verify-only")
	l.openai.check("verify verify")

	l.policy("")
	if r := l.openai.call(5, "--verify-only"); r.Reasons[0].Code != "manager_inactive" {
		t.Fatal(r)
	}
	l.openai.check("verify verify")
	command(t, 0, "daemon", "start", "--once", "--diagnostic", "rc69")
	if r := l.openai.call(0, "--verify-only"); !reflect.DeepEqual(r.Data, direct.Data) {
		t.Fatal(r)
	}
	l.openai.check("verify verify verify")
}

func TestDiagnosticManagerArguments(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	for _, bad := range [][]string{
		{"daemon", "start", "--diagnostic", "rc68"}, {"daemon", "start", "--diagnostic", "rc69", "--simulate"},
		{"daemon", "status", "--diagnostic", "rc69", "--once"}, {"daemon", "watch", "--diagnostic", "rc69", "--notify-ready"},
		{"daemon", "stop", "--diagnostic", "rc69"}, {"status", "--diagnostic", "rc69"},
	} {
		command(t, 2, bad...)
	}
	// The daily policy cannot enable the laboratory.
	dir := filepath.Join(os.Getenv("HOME"), ".config/fleet")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(map[string]any{"version": 1, "diagnostics": map[string]string{"openai": strings.Repeat("a", 64)}})
	if err := os.WriteFile(filepath.Join(dir, "policy.json"), raw, 0600); err != nil {
		t.Fatal(err)
	}
	command(t, 3, "status")
}

func TestDiagnosticRC70(t *testing.T) {
	l := newManagerLab(t)
	l.policy("")
	d := diagnosticInstall(t, l.home, "rc70", "openai")
	for _, id := range []string{"rc70", "rc70-anthropic", "rc72-anthropic", "rc70-resume-openai", "rc73-openai"} {
		bad := d
		bad.args = append([]string{}, d.args...)
		bad.args[6] = id
		bad.call(2, "--verify-only")
	}
	plan := []string{"--dry-run", "--", "git-roundtrip-v1", "https://lab.invalid"}
	if d.call(3, plan...).Reasons[0].Code != "manager_not_configured" {
		t.Fatal("RC69 policy must not grant RC70")
	}
	policy := filepath.Join(l.home, ".local/state/fleet/rc70/policy.json")
	if err := os.Mkdir(filepath.Dir(policy), 0700); err != nil {
		t.Fatal(err)
	}
	write := func(provider string) {
		t.Helper()
		raw := `{"version":1,"manager":{"id":"rc70-test","failoverSeconds":3},"diagnostics":{"` + provider + `":"` + l.sha(d) + `"}}`
		if err := os.WriteFile(policy, []byte(raw), 0600); err != nil {
			t.Fatal(err)
		}
	}
	write("anthropic")
	command(t, 3, "daemon", "status", "--diagnostic", "rc70")
	write("openai")
	d.call(0, plan...)
	d.write("attempt.json", "{}")
	d.write("answer", diagnosticGit)
	d.call(5, "--verify-only")
	command(t, 0, "daemon", "start", "--once", "--diagnostic", "rc70")
	check := func(want string) {
		t.Helper()
		requests := command(t, 0, "daemon", "status", "--diagnostic", "rc70").Data.(map[string]any)["requests"].(map[string]any)
		if field(requests, "rc70-openai", "reason") != want {
			t.Fatal(requests)
		}
	}
	check("invalid_receipt")
	if _, requests := l.status(); len(requests) != 0 {
		t.Fatal("RC70 changed previous manager", requests)
	}
	d.write("answer", strings.Replace(diagnosticGit, "RC69", "RC70", 1))
	time.Sleep(5100 * time.Millisecond)
	command(t, 0, "daemon", "start", "--once", "--diagnostic", "rc70")
	check("receipt_verified")
	d.call(0, "--verify-only")
	d.call(5, plan...)
	d.check("review verify verify")
}

func TestDiagnosticRC71(t *testing.T) {
	for _, mismatch := range []bool{false, true} {
		home := poolHome(t, `{"pools":{"cloud":{"members":[],"strategy":"capacity"}}}`)
		first := diagnosticInstall(t, home, "rc71", "openai")
		second := diagnosticInstall(t, home, "rc71-resume", "openai")
		dir := filepath.Join(home, ".local/state/fleet/rc71")
		if err := os.Mkdir(dir, 0700); err != nil {
			t.Fatal(err)
		}
		raw := `{"version":1,"manager":{"id":"rc71-test","failoverSeconds":3},"diagnostics":{"openai":"` + first.args[8] + `"}}`
		if err := os.WriteFile(filepath.Join(dir, "policy.json"), []byte(raw), 0600); err != nil {
			t.Fatal(err)
		}
		plan := []string{"--dry-run", "--", "git-roundtrip-v1", "https://lab.invalid"}
		if second.call(3, plan...).Reasons[0].Code != "first_receipt_required" {
			t.Fatal("unconfirmed first turn")
		}
		second.check("")
		first.write("attempt.json", "{}")
		first.write("answer", strings.Replace(diagnosticGit, "RC69", "RC71", 1))
		first.call(5, "--verify-only")
		command(t, 0, "daemon", "start", "--once", "--diagnostic", "rc71")
		first.call(0, "--verify-only")
		second.call(0, plan...)
		answer := strings.Replace(diagnosticGit, "RC69", "RC71_RESUME", 1)
		if mismatch {
			answer = strings.Replace(answer, "task-0", "task-1", 1)
		}
		second.write("attempt.json", "{}")
		second.write("answer", answer)
		second.call(5, "--verify-only")
		command(t, 0, "daemon", "start", "--once", "--diagnostic", "rc71")
		if mismatch {
			requests := command(t, 0, "daemon", "status", "--diagnostic", "rc71").Data.(map[string]any)["requests"].(map[string]any)
			if field(requests, "rc71-resume-openai", "reason") != "thread_mismatch" {
				t.Fatal(requests)
			}
		} else {
			second.call(0, "--verify-only")
		}
		second.call(5, plan...)
		second.check("review verify")
		first.check("verify")
	}
}

func TestDiagnosticRC72RequiresIdleHour(t *testing.T) {
	home := poolHome(t, `{"pools":{"cloud":{"members":[],"strategy":"capacity"}}}`)
	first := diagnosticInstall(t, home, "rc72", "openai")
	second := diagnosticInstall(t, home, "rc72-resume", "openai")
	dir := filepath.Join(home, ".local/state/fleet/rc72")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	raw := `{"version":1,"manager":{"id":"rc72-test","failoverSeconds":3},"diagnostics":{"openai":"` + first.args[8] + `"}}`
	if err := os.WriteFile(filepath.Join(dir, "policy.json"), []byte(raw), 0600); err != nil {
		t.Fatal(err)
	}
	first.write("attempt.json", "{}")
	first.write("answer", strings.Replace(diagnosticGit, "RC69", "RC72", 1))
	first.call(5, "--verify-only")
	command(t, 0, "daemon", "start", "--once", "--diagnostic", "rc72")
	first.call(0, "--verify-only")
	if second.call(3, "--dry-run", "--", "git-roundtrip-v1", "https://lab.invalid").Reasons[0].Code != "idle_window_pending" {
		t.Fatal("premature resume")
	}
	second.check("")
}

func TestDiagnosticRC73Pair(t *testing.T) {
	home := poolHome(t, `{"pools":{"cloud":{"members":[],"strategy":"capacity"}}}`)
	a := diagnosticInstall(t, home, "rc73-a", "openai")
	b := diagnosticInstall(t, home, "rc73-b", "openai")
	for _, id := range []string{"rc73-openai", "rc73-c-openai", "rc73-resume-openai", "rc73-a-anthropic"} {
		bad := a
		bad.args = append([]string{}, a.args...)
		bad.args[6] = id
		bad.call(2, "--verify-only")
	}
	dir := filepath.Join(home, ".local/state/fleet/rc73")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	policy := `{"version":1,"manager":{"id":"rc73-test","failoverSeconds":3},"diagnostics":{"openai":"` + a.args[8] + `"}}`
	if err := os.WriteFile(filepath.Join(dir, "policy.json"), []byte(policy), 0600); err != nil {
		t.Fatal(err)
	}
	plan := []string{"--dry-run", "--", "git-roundtrip-v1", "https://lab.invalid"}
	b.call(0, plan...)
	a.call(0, plan...)
	answer := strings.Replace(diagnosticGit, "RC69", "RC73_A", 1)
	answer = strings.TrimSuffix(answer, "}") + `,"peerThreadRef":"task-1123456789abcdef01234567","turnOverlap":true,"workOverlap":false,"bootDigest":"123456789abc","distinctBoot":true}`
	a.write("attempt.json", "{}")
	a.write("answer", answer)
	a.call(5, "--verify-only")
	b.write("attempt.json", "{}")
	b.write("answer", strings.NewReplacer("RC73_A", "RC73_B", "task-0", "task-1", "task-1", "task-0", "123456789abc\"", "123456789abd\"").Replace(answer))
	b.call(5, "--verify-only")
	command(t, 0, "daemon", "start", "--once", "--diagnostic", "rc73")
	for _, d := range []diagnosticTest{a, b} {
		result := d.call(0, "--verify-only").Data.(map[string]any)
		evidence := result["evidence"].(map[string]any)
		if result["automatic"] != true || evidence["workOverlap"] != false || evidence["turnOverlap"] != true || evidence["distinctBoot"] != true {
			t.Fatal(result)
		}
		d.call(5, plan...)
		d.check("review verify")
	}
}

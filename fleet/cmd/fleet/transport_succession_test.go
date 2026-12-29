package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"fleet/internal/transport"
)

// successionLab adds a successor executor at generation 3, behind its own
// fault wrapper and action log, to the RC30 lab. Every queue, the CLI and the
// workers run as separate processes of the test binary.
type successionLab struct {
	*lab
	next, nextCtl string
	reqs          []string
}

func newSuccessionLab(t *testing.T, reqs ...string) *successionLab {
	l := &successionLab{lab: newLab(t), reqs: reqs}
	root := filepath.Dir(l.home)
	l.next = private(t, filepath.Join(root, "successor"))
	l.nextCtl = private(t, filepath.Join(root, "ctl-next"))
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	writePrivate(t, filepath.Join(l.home, "executors.json"), map[string]any{"version": 1, "executors": []any{map[string]any{
		"name": "ryzen", "generation": 3,
		"reserve": map[string]any{"argv": []string{exe, "fleet-transport-fault", l.nextCtl, "--queue", l.next, "--role", "reserve",
			"--name", "ryzen", "--generation", "3"}, "timeoutSeconds": 10},
	}}})
	l.policy(nil)
	writePrivate(t, filepath.Join(l.home, "recovery.json"), map[string]any{"version": 1, "requests": reqs})
	return l
}

// policy writes pinned grants for the lab's requests and the successions.
func (l *successionLab) policy(successions []any) {
	l.t.Helper()
	now := time.Now().UTC()
	grants := []any{}
	for _, req := range append(slicesClone(l.reqs), "req-new") {
		_, sum, err := transport.Canonical([]byte(`{"task": "write-marker", "request": "` + req + `"}`))
		if err != nil {
			l.t.Fatal(err)
		}
		grants = append(grants, map[string]any{"id": "g-" + req, "requestId": req,
			"destination": map[string]any{"name": "ryzen", "generation": 2},
			"issuedAt":    now.Add(-time.Minute), "expiresAt": now.Add(30 * time.Minute), "payloadSha256": sum})
	}
	p := map[string]any{"version": 1, "grants": grants}
	if successions != nil {
		p["successions"] = successions
	}
	writePrivate(l.t, filepath.Join(l.home, "policy.json"), p)
}

func slicesClone(s []string) []string { return append([]string{}, s...) }

func succession(id string, from, to int, start, end time.Duration) map[string]any {
	now := time.Now().UTC()
	return map[string]any{"id": id, "destination": map[string]any{"name": "ryzen", "generation": from}, "successor": to,
		"issuedAt": now.Add(start), "expiresAt": now.Add(end)}
}

// authorise is the operator's explicit decision to replace the executor.
func (l *successionLab) authorise() {
	l.policy([]any{succession("s-1", 2, 3, -time.Minute, 30*time.Minute)})
}

// cli runs `fleet transport ...` as an independent process.
func (l *successionLab) cli(args ...string) (int, result) {
	l.t.Helper()
	exe, _ := os.Executable()
	if len(args) > 0 && args[0] == "transport" {
		args = args[1:]
	}
	cmd := exec.Command(exe, append(append([]string{"fleet-transport-cli"}, args...), "--json")...)
	cmd.Env = append(os.Environ(), "FLEET_TRANSPORT_HOME="+l.home)
	if len(args) > 0 && args[0] == "send" {
		cmd.Stdin = strings.NewReader(`{"task": "write-marker", "request": "` + args[len(args)-1] + `"}`)
	}
	out, err := cmd.Output()
	code := 0
	var ee *exec.ExitError
	if errors.As(err, &ee) {
		code = ee.ExitCode()
	} else if err != nil {
		l.t.Fatal(err)
	}
	var r result
	if json.Unmarshal(out, &r) != nil {
		l.t.Fatalf("%v: %q", args, out)
	}
	return code, r
}

func (l *successionLab) succeed(want int) transport.SuccessionReport {
	l.t.Helper()
	code, r := l.cli("transport", "succeed", "--succession", "s-1")
	b, _ := json.Marshal(r.Data)
	var rep transport.SuccessionReport
	if code != want || json.Unmarshal(b, &rep) != nil {
		l.t.Fatalf("code %d, want %d: %+v", code, want, r)
	}
	return rep
}

func (l *successionLab) report(rep transport.SuccessionReport, id string) transport.RecoveryItem {
	l.t.Helper()
	for _, it := range rep.Requests {
		if it.RequestID == id {
			return it
		}
	}
	l.t.Fatalf("%s missing from %+v", id, rep)
	return transport.RecoveryItem{}
}

// proc sends one request to a spool in a separate process, as a worker does.
func (l *successionLab) proc(dir, role string, gen int, mirror string, req transport.Request) transport.Response {
	l.t.Helper()
	exe, _ := os.Executable()
	args := []string{"fleet-transport-cli", "spool", "--queue", dir, "--role", role, "--name", "ryzen",
		"--generation", map[int]string{2: "2", 3: "3", 4: "4"}[gen]}
	if mirror != "" {
		args = append(args, "--mirror", mirror)
	}
	req.Version, req.Role, req.Destination = 1, role, transport.Identity{Name: "ryzen", Generation: gen}
	b, _ := json.Marshal(req)
	cmd := exec.Command(exe, args...)
	cmd.Stdin = bytes.NewReader(b)
	out, err := cmd.Output()
	if err != nil {
		l.t.Fatal("spool process failed", err)
	}
	var resp transport.Response
	if json.Unmarshal(out, &resp) != nil {
		l.t.Fatal(string(out))
	}
	return resp
}

func (l *successionLab) old(req transport.Request) transport.Response {
	return l.proc(l.rsrv, "reserve", 2, "", req)
}

func (l *successionLab) successor(req transport.Request) transport.Response {
	return l.proc(l.next, "reserve", 3, "", req)
}

// runSuccessor is the new destination worker: take, one O_EXCL effect, finish.
func (l *successionLab) runSuccessor() string {
	l.t.Helper()
	took := l.successor(transport.Request{Action: "take"})
	if took.Phase != transport.PhaseActive {
		return ""
	}
	f, err := os.OpenFile(filepath.Join(l.effects, took.Operation), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		l.t.Fatal("effect written twice", took.Operation)
	}
	f.Close()
	l.successor(transport.Request{Action: "finish", Operation: took.Operation, Result: transport.PhaseDone})
	return took.Operation
}

func (l *successionLab) nextLog() string {
	b, _ := os.ReadFile(filepath.Join(l.nextCtl, "actions.log"))
	return string(b)
}

func (l *successionLab) nextFault(mode string) {
	path := filepath.Join(l.nextCtl, "reserve.fault")
	if mode == "" {
		os.Remove(path)
		return
	}
	os.WriteFile(path, []byte(mode), 0o600)
}

func (l *successionLab) journal(id string) transport.Record {
	l.t.Helper()
	b, err := os.ReadFile(filepath.Join(l.home, "ops", id+".json"))
	var r transport.Record
	if err != nil || json.Unmarshal(b, &r) != nil {
		l.t.Fatal(id, err)
	}
	return r
}

func (l *successionLab) pass() transport.RecoveryReport {
	l.t.Helper()
	rep, err := transport.Home{Dir: l.home}.RecoverListed(func() error { return nil })
	if err != nil {
		l.t.Fatal(err)
	}
	return rep
}

// promoted sends each request through the primary, loses the primary and
// lets one pass make the reserve the executing authority, as RC30 does.
func (l *successionLab) promoted(reqs ...string) {
	l.t.Helper()
	for _, req := range reqs {
		l.send(0, "g-"+req, req)
	}
	l.fault("primary", "down")
	for _, it := range l.pass().Requests {
		if it.Authority != "reserve" {
			l.t.Fatalf("%+v", it)
		}
	}
}

func TestSuccessionHandsOverOnlyUntakenWorkAndExcludesTheOldExecutor(t *testing.T) {
	l := newSuccessionLab(t, "req-done", "req-busy", "req-wait")
	l.promoted("req-done", "req-busy", "req-wait")
	// The old executor ends one request and starts another before it fails.
	if _, done := l.worker("reserve"); !done {
		t.Fatal("old executor did not run req-done")
	}
	busy := l.old(transport.Request{Action: "take"})
	if busy.RequestID != "req-busy" || busy.Phase != transport.PhaseActive {
		t.Fatal(busy)
	}
	l.pass()

	// Without the operator's authorisation nothing is fenced or moved.
	if code, r := l.cli("transport", "succeed", "--succession", "s-1"); code != 3 || reason(r) != "no_succession" {
		t.Fatal(code, r)
	}
	if l.nextLog() != "" || strings.Contains(strings.Join(l.log(), " "), "fence") {
		t.Fatal("succession ran without authorisation", l.log(), l.nextLog())
	}

	l.authorise()
	rep := l.succeed(3) // blocked: req-busy may already have had its effect
	if rep.Reason != "succession_incomplete" || rep.To.Generation != 3 {
		t.Fatalf("%+v", rep)
	}
	if it := l.report(rep, "req-wait"); it.Status != "ok" || it.Reason != "handed_over" || it.Authority != "successor" || it.Remote != transport.PhaseSubmitted {
		t.Fatalf("%+v", it)
	}
	if it := l.report(rep, "req-busy"); it.Status != "blocked" || it.Reason != "effect_uncertain" {
		t.Fatalf("%+v", it)
	}
	if it := l.report(rep, "req-done"); it.Status != "ok" || it.Remote != transport.PhaseDone {
		t.Fatalf("%+v", it)
	}

	// The old executor comes back: its queue and the old primary only answer reads.
	l.fault("primary", "")
	for _, req := range []transport.Request{{Action: "take"}, {Action: "finish", Operation: busy.Operation, Result: transport.PhaseDone},
		{Action: "cancel", Operation: busy.Operation}, {Action: "acknowledge", Operation: busy.Operation}} {
		if r := l.old(req); r.Status != "rejected" || r.Reason != "fenced" || r.Fence == nil || r.Fence.Successor.Generation != 3 {
			t.Fatal(req.Action, r)
		}
		if r := l.proc(l.primary, "primary", 2, l.rsrv, req); r.Status != "rejected" || r.Reason != "fenced" {
			t.Fatal("old primary", req.Action, r)
		}
	}
	if r := l.old(transport.Request{Action: "status", Operation: busy.Operation}); r.Phase != transport.PhaseActive || r.Fence == nil {
		t.Fatal(r)
	}
	if code, r := l.cli("transport", "send", "--to", "ryzen", "--generation", "2", "--grant", "g-req-new", "--request-id", "req-new"); code != 3 || reason(r) != "destination_fenced" {
		t.Fatal(code, r)
	}

	// The successor runs the handed-over request exactly once.
	op := l.runSuccessor()
	if op != l.journal("req-wait").Operation || l.runSuccessor() != "" {
		t.Fatal("successor ran the wrong work", op)
	}
	it := map[string]transport.RecoveryItem{}
	for _, x := range l.pass().Requests {
		it[x.RequestID] = x
	}
	if it["req-wait"].Remote != transport.PhaseDone || it["req-wait"].Authority != "successor" || it["req-busy"].Reason != "effect_uncertain" {
		t.Fatalf("%+v", it)
	}
	// Repeating both the manager pass and the command changes nothing.
	calls := l.nextLog()
	l.pass()
	if rep := l.succeed(3); l.report(rep, "req-wait").Remote != transport.PhaseDone {
		t.Fatalf("%+v", rep)
	}
	if strings.Count(l.nextLog(), "submit") != 1 || strings.Count(calls, "submit") != 1 {
		t.Fatal("successor got a second submit", l.nextLog())
	}
	if l.submits("req-wait") != 1 || l.submits("req-busy") != 1 || l.effectCount() != 2 {
		t.Fatal("resent or re-executed", l.log(), l.effectCount())
	}
	if strings.Contains(l.nextLog(), "req-busy") || strings.Contains(l.nextLog(), "req-done") {
		t.Fatal("successor saw started or ended work", l.nextLog())
	}
	// Revoking afterwards goes to the successor only.
	if r := command(t, 0, "transport", "revoke", "--request-id", "req-wait"); reason(r) != "finished_before_revoke" {
		t.Fatal(r)
	}
}

func TestSuccessionNeverPromotesWithoutProof(t *testing.T) {
	l := newSuccessionLab(t, "req-a")
	l.promoted("req-a")
	// Configured but not authorised: the manager behaves as RC30/RC31.
	if it := l.pass().Requests[0]; it.Status != "ok" || it.Authority != "reserve" {
		t.Fatalf("%+v", it)
	}
	l.authorise()
	l.fault("reserve", "down") // the old executor's queue does not answer
	for i := 0; i < 3; i++ {
		if rep := l.succeed(5); rep.Reason != "fence_unconfirmed" || len(rep.Requests) != 0 {
			t.Fatalf("%+v", rep)
		}
		rep := l.pass()
		if rep.Status != "uncertain" || rep.Requests[0].Reason != "fence_unconfirmed" || rep.Requests[0].Authority != "reserve" {
			t.Fatalf("%+v", rep)
		}
		time.Sleep(50 * time.Millisecond)
	}
	if l.nextLog() != "" {
		t.Fatal("successor called without a fence", l.nextLog())
	}
	// The fence intent alone already stops new sends to the old generation.
	if code, r := l.cli("transport", "send", "--to", "ryzen", "--generation", "2", "--grant", "g-req-new", "--request-id", "req-new"); code != 3 || reason(r) != "destination_fenced" {
		t.Fatal(code, r)
	}
	// The old queue answers again: the fence is read back, then the handover runs.
	l.fault("reserve", "")
	if it := l.report(l.succeed(0), "req-a"); it.Reason != "handed_over" {
		t.Fatalf("%+v", it)
	}

	// An expired authorisation is refused; the record stays where it is.
	l2 := newSuccessionLab(t, "req-b")
	l2.promoted("req-b")
	l2.policy([]any{succession("s-1", 2, 3, -2*time.Hour, -time.Hour)})
	if rep := l2.succeed(3); rep.Reason != "succession_expired" {
		t.Fatalf("%+v", rep)
	}
	if rep := l2.pass(); rep.Status != "ok" || rep.Requests[0].Authority != "reserve" || l2.nextLog() != "" {
		t.Fatalf("%+v", rep)
	}
}

func TestSuccessionLostRepliesAndKilledProcesses(t *testing.T) {
	l := newSuccessionLab(t, "req-a", "req-b")
	l.promoted("req-a", "req-b")
	l.authorise()

	// The fence is written but its reply is lost: the read-back proves it.
	// The successor is down, so nothing moves yet.
	l.fault("reserve", "lose-after:fence")
	l.nextFault("down")
	if rep := l.succeed(5); rep.Reason != "successor_unreachable" {
		t.Fatalf("%+v", rep)
	}
	var j struct{ State string }
	b, _ := os.ReadFile(filepath.Join(l.home, "succession", "ryzen-2.json"))
	if json.Unmarshal(b, &j) != nil || j.State != "fenced" {
		t.Fatal(string(b))
	}
	if strings.Contains(l.nextLog(), "submit") {
		t.Fatal(l.nextLog())
	}
	l.nextFault("")
	// The body's reply is lost: nothing moves.
	l.fault("reserve", "lose-after:handover")
	rep := l.succeed(5)
	if it := l.report(rep, "req-a"); it.Reason != "handover_unconfirmed" || it.Authority != "reserve" {
		t.Fatalf("%+v", rep)
	}
	l.fault("reserve", "")

	// The successor writes, then its reply is lost: a read settles it.
	l.nextFault("lose-after:submit")
	rep = l.succeed(0)
	for _, id := range []string{"req-a", "req-b"} {
		if it := l.report(rep, id); it.Reason != "handed_over" {
			t.Fatalf("%+v", rep)
		}
	}
	l.nextFault("")
	if strings.Count(l.nextLog(), "submit req-a") != 1 || strings.Count(l.nextLog(), "submit req-b") != 1 {
		t.Fatal(l.nextLog())
	}

	// Kill -9 between the successor's write and the journal's, twice at once.
	k := newSuccessionLab(t, "req-c")
	k.promoted("req-c")
	k.authorise()
	k.nextFault("hang-after:submit")
	exe, _ := os.Executable()
	cmd := exec.Command(exe, "fleet-transport-cli", "succeed", "--succession", "s-1", "--json")
	cmd.Env = append(os.Environ(), "FLEET_TRANSPORT_HOME="+k.home)
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	for i := 0; ; i++ {
		if _, err := os.Stat(filepath.Join(k.nextCtl, "hanging")); err == nil {
			break
		}
		if i > 400 {
			cmd.Process.Kill()
			t.Fatal("successor never wrote")
		}
		time.Sleep(25 * time.Millisecond)
	}
	cmd.Process.Kill()
	cmd.Wait()
	os.WriteFile(filepath.Join(k.nextCtl, "release"), nil, 0o600)
	k.nextFault("")
	if j := k.journal("req-c"); j.Authority != "reserve" || j.Executor != nil {
		t.Fatalf("journal moved before dying: %+v", j)
	}
	// Two independent coordinators then resume at the same time.
	var wg sync.WaitGroup
	codes := make([]int, 2)
	for i := range codes {
		wg.Add(1)
		go func() {
			defer wg.Done()
			codes[i], _ = k.cli("transport", "succeed", "--succession", "s-1")
		}()
	}
	wg.Wait()
	if codes[0] != 0 || codes[1] != 0 {
		t.Fatal(codes)
	}
	if j := k.journal("req-c"); j.Authority != "successor" || j.Executor.State != transport.HandoverTransferred {
		t.Fatalf("%+v", j)
	}
	if strings.Count(k.nextLog(), "submit req-c") != 1 {
		t.Fatal("resubmitted after the crash", k.nextLog())
	}
	if k.runSuccessor() == "" || k.effectCount() != 1 || k.submits("req-c") != 1 {
		t.Fatal(k.log(), k.effectCount())
	}

	// Kill -9 between the fence and its read-back: the next run finishes it.
	f := newSuccessionLab(t, "req-d")
	f.promoted("req-d")
	f.authorise()
	f.fault("reserve", "hang-after:fence")
	cmd = exec.Command(exe, "fleet-transport-cli", "succeed", "--succession", "s-1", "--json")
	cmd.Env = append(os.Environ(), "FLEET_TRANSPORT_HOME="+f.home)
	cmd.Start()
	for i := 0; ; i++ {
		if _, err := os.Stat(filepath.Join(f.ctl, "hanging")); err == nil {
			break
		}
		if i > 400 {
			cmd.Process.Kill()
			t.Fatal("fence never written")
		}
		time.Sleep(25 * time.Millisecond)
	}
	cmd.Process.Kill()
	cmd.Wait()
	os.WriteFile(filepath.Join(f.ctl, "release"), nil, 0o600)
	f.fault("reserve", "")
	if r := f.old(transport.Request{Action: "take"}); r.Reason != "fenced" {
		t.Fatal("fence not durable", r)
	}
	if f.nextLog() != "" {
		t.Fatal(f.nextLog())
	}
	// The manager, not the CLI, finishes the promotion after the crash.
	if it := f.pass().Requests[0]; it.Reason != "handed_over" || it.Authority != "successor" {
		t.Fatalf("%+v", it)
	}
}

func TestSuccessionConflictsAndRevocation(t *testing.T) {
	// Another coordinator fenced the old executor for a different successor.
	l := newSuccessionLab(t, "req-a")
	l.promoted("req-a")
	g4 := transport.Identity{Name: "ryzen", Generation: 4}
	if r := l.old(transport.Request{Action: "fence", Successor: &g4, Succession: "other"}); r.Status != "ok" {
		t.Fatal(r)
	}
	l.authorise()
	if rep := l.succeed(3); rep.Reason != "fence_conflict" {
		t.Fatalf("%+v", rep)
	}
	if rep := l.pass(); rep.Status != "blocked" || rep.Requests[0].Reason != "fence_conflict" {
		t.Fatalf("%+v", rep)
	}
	if l.nextLog() != "" {
		t.Fatal(l.nextLog())
	}

	// The successor already holds another operation for the same request.
	c := newSuccessionLab(t, "req-b")
	c.promoted("req-b")
	j := c.journal("req-b")
	other := strings.Repeat("e", 32)
	payload := json.RawMessage(`{"task":"write-marker","request":"req-b"}`)
	if r := c.successor(transport.Request{Action: "submit", Operation: other, RequestID: "req-b", Digest: j.Digest, Payload: payload}); r.Status != "ok" {
		t.Fatal(r)
	}
	c.authorise()
	if it := c.report(c.succeed(3), "req-b"); it.Status != "blocked" || it.Reason != "successor_conflict" {
		t.Fatalf("%+v", it)
	}
	if it := c.pass().Requests[0]; it.Status != "blocked" || it.Reason != "effect_uncertain" {
		t.Fatalf("%+v", it)
	}

	// A request revoked before the handover is withheld, never moved.
	w := newSuccessionLab(t, "req-c")
	w.promoted("req-c")
	w.fault("reserve", "down")
	command(t, 5, "transport", "revoke", "--request-id", "req-c")
	w.fault("reserve", "")
	w.authorise()
	if it := w.report(w.succeed(0), "req-c"); it.Reason != "withheld_revoked" || it.Cancel != transport.CancelConfirmed {
		t.Fatalf("%+v", it)
	}
	before := strings.Join(w.log(), " ")
	if rep := w.pass(); rep.Status != "ok" || strings.Join(w.log(), " ") != before+" reserve fence - | reserve hello - |" {
		t.Fatalf("%+v %v", rep, w.log()) // only the fence and its read-back
	}
	if strings.Contains(w.nextLog(), "req-c") {
		t.Fatal(w.nextLog())
	}
}

func TestSuccessionKeepsThePassiveSpareAndChains(t *testing.T) {
	l := newSuccessionLab(t, "req-a")
	spare := private(t, filepath.Join(filepath.Dir(l.home), "spare"))
	exe, _ := os.Executable()
	writePrivate(t, filepath.Join(l.home, "replenish.json"), map[string]any{"version": 1, "destinations": []any{map[string]any{
		"name": "ryzen", "generation": 2,
		"spare": map[string]any{"argv": []string{exe, "fleet-transport-fault", l.ctl, "--queue", spare, "--role", "spare",
			"--name", "ryzen", "--generation", "2"}, "timeoutSeconds": 10},
	}}})
	l.promoted("req-a")
	l.authorise()
	if it := l.pass().Requests[0]; it.Status != "ok" || it.Authority != "successor" {
		t.Fatalf("%+v", it)
	}
	l.runSuccessor()
	if it := l.pass().Requests[0]; it.Reason != "replenished" || it.Remote != transport.PhaseDone {
		t.Fatalf("%+v", it)
	}
	if j := l.journal("req-a"); j.Replica == nil || j.Replica.Phase != transport.PhaseDone {
		t.Fatalf("%+v", j)
	}
	// The successor then loses its data: the spare still holds the receipt.
	ents, _ := os.ReadDir(l.next)
	for _, e := range ents {
		if strings.HasSuffix(e.Name(), ".json") {
			os.Remove(filepath.Join(l.next, e.Name()))
		}
	}
	if r := command(t, 0, "transport", "replenish", "--request-id", "req-a"); reason(r) != "spare_promoted" {
		t.Fatal(r)
	}
	if l.effectCount() != 1 || strings.Count(l.nextLog(), "submit") != 1 {
		t.Fatal(l.nextLog())
	}

	// A successor is itself replaceable: 2 → 3 → 4.
	c := newSuccessionLab(t, "req-b")
	c.promoted("req-b")
	c.authorise()
	if it := c.report(c.succeed(0), "req-b"); it.Reason != "handed_over" {
		t.Fatalf("%+v", it)
	}
	g4 := private(t, filepath.Join(filepath.Dir(c.home), "successor-4"))
	writePrivate(t, filepath.Join(c.home, "executors.json"), map[string]any{"version": 1, "executors": []any{
		map[string]any{"name": "ryzen", "generation": 3, "reserve": map[string]any{"argv": []string{exe, "fleet-transport-fault", c.nextCtl,
			"--queue", c.next, "--role", "reserve", "--name", "ryzen", "--generation", "3"}}},
		map[string]any{"name": "ryzen", "generation": 4, "reserve": map[string]any{"argv": []string{exe, "fleet-transport-fault", c.ctl,
			"--queue", g4, "--role", "reserve", "--name", "ryzen", "--generation", "4"}}},
	}})
	c.policy([]any{succession("s-2", 3, 4, -time.Minute, 30*time.Minute)})
	if it := c.pass().Requests[0]; it.Reason != "handed_over" || it.Authority != "successor" {
		t.Fatalf("%+v", it)
	}
	if j := c.journal("req-b"); j.Executor.Generation != 4 || j.Executor.Succession != "s-2" {
		t.Fatalf("%+v", j)
	}
	if r := c.successor(transport.Request{Action: "take"}); r.Reason != "fenced" {
		t.Fatal("generation 3 still hands out work", r)
	}
	if took := c.proc(g4, "reserve", 4, "", transport.Request{Action: "take"}); took.RequestID != "req-b" {
		t.Fatal(took)
	}
}

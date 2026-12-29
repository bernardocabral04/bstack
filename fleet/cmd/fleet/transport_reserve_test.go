package main

import (
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"fleet/internal/transport"
)

// spareLab extends the transport lab with a passive spare queue, an explicit
// replenish.json and grants pinned to the lab's payloads, so Restore works.
type spareLab struct {
	*lab
	spare string
}

func newSpareLab(t *testing.T, reqs ...string) *spareLab {
	l := &spareLab{lab: newLab(t)}
	l.spare = private(t, filepath.Join(filepath.Dir(l.home), "spare"))
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	writePrivate(t, filepath.Join(l.home, "replenish.json"), map[string]any{"version": 1, "destinations": []any{map[string]any{
		"name": "ryzen", "generation": 2,
		"spare": map[string]any{"argv": []string{exe, "fleet-transport-fault", l.ctl, "--queue", l.spare, "--role", "spare",
			"--name", "ryzen", "--generation", "2"}, "timeoutSeconds": 10},
	}}})
	now := time.Now().UTC()
	grants := []any{}
	for _, req := range reqs {
		_, sum, err := transport.Canonical([]byte(`{"task": "write-marker", "request": "` + req + `"}`))
		if err != nil {
			t.Fatal(err)
		}
		grants = append(grants, map[string]any{"id": "g-" + req, "requestId": req,
			"destination": map[string]any{"name": "ryzen", "generation": 2},
			"issuedAt":    now.Add(-time.Minute), "expiresAt": now.Add(30 * time.Minute), "payloadSha256": sum})
	}
	writePrivate(t, filepath.Join(l.home, "policy.json"), map[string]any{"version": 1, "grants": grants})
	writePrivate(t, filepath.Join(l.home, "recovery.json"), map[string]any{"version": 1, "requests": reqs})
	return l
}

// pass runs the RC30 integrated reconciliation once, as the elected manager would.
func (l *spareLab) pass() transport.RecoveryReport {
	l.t.Helper()
	rep, err := transport.Home{Dir: l.home}.RecoverListed(func() error { return nil })
	if err != nil {
		l.t.Fatal(err)
	}
	return rep
}

func (l *spareLab) item(rep transport.RecoveryReport, id string) transport.RecoveryItem {
	l.t.Helper()
	for _, it := range rep.Requests {
		if it.RequestID == id {
			return it
		}
	}
	l.t.Fatalf("%s missing from %+v", id, rep)
	return transport.RecoveryItem{}
}

// queue calls a spool directly, as the destination or a test would.
func (l *spareLab) queue(role string, req transport.Request) transport.Response {
	l.t.Helper()
	dir := map[string]string{"reserve": l.rsrv, "spare": l.spare}[role]
	req.Version, req.Role, req.Destination = 1, role, transport.Identity{Name: "ryzen", Generation: 2}
	b, _ := json.Marshal(req)
	var out bytes.Buffer
	if transport.SpoolMain([]string{"--queue", dir, "--role", role, "--name", "ryzen", "--generation", "2"}, bytes.NewReader(b), &out) != 0 {
		l.t.Fatal("spool failed")
	}
	var resp transport.Response
	json.Unmarshal(out.Bytes(), &resp)
	return resp
}

// wipe models the loss of a queue's data: the folder survives, empty.
func (l *spareLab) wipe(dir string) {
	l.t.Helper()
	ents, _ := os.ReadDir(dir)
	for _, e := range ents {
		if strings.HasSuffix(e.Name(), ".json") {
			if err := os.Remove(filepath.Join(dir, e.Name())); err != nil {
				l.t.Fatal(err)
			}
		}
	}
}

func (l *spareLab) journal(id string) transport.Record {
	l.t.Helper()
	b, err := os.ReadFile(filepath.Join(l.home, "ops", id+".json"))
	var r transport.Record
	if err != nil || json.Unmarshal(b, &r) != nil {
		l.t.Fatal(id, err)
	}
	return r
}

func (l *spareLab) count(entry string) int {
	return strings.Count(strings.Join(l.log(), " "), entry)
}

func (l *spareLab) promote(id string) {
	l.t.Helper()
	l.send(0, "g-"+id, id)
	l.fault("primary", "down")
	if it := l.item(l.pass(), id); it.Status != "ok" || it.Reason != "replenished" || it.Authority != "reserve" {
		l.t.Fatalf("%+v", it)
	}
}

func TestReplenishAfterPromotionSurvivesSecondLoss(t *testing.T) {
	l := newSpareLab(t, "req-a")
	l.promote("req-a")
	if l.count("spare replicate req-a") != 1 || l.journal("req-a").Replica.Phase != transport.PhaseSubmitted {
		t.Fatal(l.log())
	}
	if _, done := l.worker("reserve"); !done {
		t.Fatal("reserve did not run the work")
	}
	if it := l.item(l.pass(), "req-a"); it.Reason != "replenished" || it.Remote != transport.PhaseDone {
		t.Fatalf("%+v", it)
	}
	// Repetition: both copies hold the end, so a pass calls no queue at all.
	calls := len(l.log())
	for i := 0; i < 3; i++ {
		if rep := l.pass(); rep.Status != "ok" {
			t.Fatalf("%+v", rep)
		}
	}
	if len(l.log()) != calls {
		t.Fatal("idle pass called a queue", l.log()[calls:])
	}

	// Second loss: the promoted reserve's data and the local journal go.
	l.wipe(l.rsrv)
	os.Remove(filepath.Join(l.home, "ops", "req-a.json"))
	it := l.item(l.pass(), "req-a")
	if it.Status != "ok" || it.Reason != "restored_from_spare" || it.Authority != "spare" || it.Remote != transport.PhaseDone {
		t.Fatalf("%+v", it)
	}
	calls = len(l.log())
	if rep := l.pass(); rep.Status != "ok" || len(l.log()) != calls {
		t.Fatalf("%+v %v", rep, l.log()[calls:])
	}
	if l.submits("req-a") != 1 || l.effectCount() != 1 || l.count("spare submit") != 0 || l.count("spare cancel") != 0 {
		t.Fatal("resent or re-executed", l.log())
	}
}

func TestReplenishPromotesSpareWithoutRerunningActiveWork(t *testing.T) {
	l := newSpareLab(t, "req-b")
	l.promote("req-b")
	if r := l.queue("reserve", transport.Request{Action: "take"}); r.Phase != transport.PhaseActive {
		t.Fatal(r)
	}
	if it := l.item(l.pass(), "req-b"); it.Reason != "replenished" || it.Remote != transport.PhaseActive {
		t.Fatalf("%+v", it)
	}
	l.wipe(l.rsrv)
	rep := l.pass()
	it := l.item(rep, "req-b")
	if rep.Status != "blocked" || it.Status != "blocked" || it.Reason != "executor_lost" || it.Authority != "spare" {
		t.Fatalf("%+v", rep)
	}
	// The spare hands out nothing and later passes call no queue.
	if r := l.queue("spare", transport.Request{Action: "take"}); r.Status != "rejected" || r.Reason != "spare_passive" {
		t.Fatal(r)
	}
	calls := len(l.log())
	l.pass()
	if r := command(t, 3, "transport", "revoke", "--request-id", "req-b"); reason(r) != "executor_lost" {
		t.Fatal(r)
	}
	if r := command(t, 3, "transport", "status", "--refresh", "--request-id", "req-b"); reason(r) != "executor_lost" {
		t.Fatal(r)
	}
	if len(l.log()) != calls {
		t.Fatal("promoted spare was called", l.log()[calls:])
	}
	if l.submits("req-b") != 1 || l.effectCount() != 0 {
		t.Fatal(l.log())
	}
}

func TestReplenishLostRepliesAndKilledProcess(t *testing.T) {
	l := newSpareLab(t, "req-c")
	l.fault("spare", "lose-after:replicate")
	l.promote("req-c") // the read-back proves the copy despite the lost reply
	l.fault("spare", "")
	l.queue("reserve", transport.Request{Action: "take"})
	l.fault("spare", "down")
	if rep := l.pass(); rep.Status != "uncertain" || l.item(rep, "req-c").Reason != "spare_unconfirmed" {
		t.Fatalf("%+v", rep)
	}
	l.fault("spare", "")
	if it := l.item(l.pass(), "req-c"); it.Reason != "replenished" || it.Remote != transport.PhaseActive {
		t.Fatalf("%+v", it)
	}

	// The process dies after the spare wrote the end but before the journal did.
	op := l.journal("req-c").Operation
	l.queue("reserve", transport.Request{Action: "finish", Operation: op, Result: transport.PhaseDone})
	l.fault("spare", "hang-after:replicate")
	exe, _ := os.Executable()
	cmd := exec.Command(exe, "fleet-transport-cli", "replenish", "--request-id", "req-c", "--json")
	cmd.Env = append(os.Environ(), "FLEET_TRANSPORT_HOME="+l.home)
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	for i := 0; ; i++ {
		if _, err := os.Stat(filepath.Join(l.ctl, "hanging")); err == nil {
			break
		}
		if i > 400 {
			cmd.Process.Kill()
			t.Fatal("spare never wrote")
		}
		time.Sleep(25 * time.Millisecond)
	}
	cmd.Process.Kill()
	cmd.Wait()
	os.WriteFile(filepath.Join(l.ctl, "release"), nil, 0o600)
	l.fault("spare", "")
	if j := l.journal("req-c"); j.Remote != transport.PhaseActive || j.Replica.Phase != transport.PhaseActive {
		t.Fatalf("journal moved before dying: %+v", j)
	}
	if r := l.queue("spare", transport.Request{Action: "status", Operation: op}); r.Phase != transport.PhaseDone {
		t.Fatal(r)
	}
	// The reserve is then lost: the spare leads the journal, which is allowed.
	l.wipe(l.rsrv)
	it := l.item(l.pass(), "req-c")
	if it.Status != "ok" || it.Reason != "spare_promoted" || it.Authority != "spare" || it.Remote != transport.PhaseDone {
		t.Fatalf("%+v", it)
	}
	if l.submits("req-c") != 1 || l.count("spare take") != 0 {
		t.Fatal(l.log())
	}
}

func TestReplenishBlocksDivergenceAndDoubleLoss(t *testing.T) {
	l := newSpareLab(t, "req-d", "req-e")
	writePrivate(t, filepath.Join(l.home, "recovery.json"), map[string]any{"version": 1, "requests": []string{"req-d"}})
	l.promote("req-d")
	op := l.journal("req-d").Operation
	sum := l.journal("req-d").Digest
	// Someone else moved the spare ahead to another end.
	l.queue("spare", transport.Request{Action: "replicate", Operation: op, RequestID: "req-d", Digest: sum, Phase: transport.PhaseFailed})
	l.queue("reserve", transport.Request{Action: "take"})
	rep := l.pass()
	if it := l.item(rep, "req-d"); rep.Status != "blocked" || it.Reason != "spare_divergent" || it.Authority != "reserve" {
		t.Fatalf("%+v", rep)
	}

	// Both copies lost after a confirmed replica: quarantine, never resend.
	l.fault("primary", "")
	l.send(0, "g-req-e", "req-e")
	l.fault("primary", "down")
	writePrivate(t, filepath.Join(l.home, "recovery.json"), map[string]any{"version": 1, "requests": []string{"req-e"}})
	if it := l.item(l.pass(), "req-e"); it.Reason != "replenished" {
		t.Fatalf("%+v", it)
	}
	l.wipe(l.rsrv)
	l.wipe(l.spare)
	it := l.item(l.pass(), "req-e")
	if it.Status != "blocked" || it.Reason != "spare_lost" || it.State != transport.StateConflict {
		t.Fatalf("%+v", it)
	}
	if l.submits("req-e") != 1 || l.count("spare submit") != 0 {
		t.Fatal(l.log())
	}
}

func TestReplenishOffWithoutConfiguration(t *testing.T) {
	l := newSpareLab(t, "req-f")
	os.Remove(filepath.Join(l.home, "replenish.json"))
	l.send(0, "g-req-f", "req-f")
	l.fault("primary", "down")
	if it := l.item(l.pass(), "req-f"); it.Status != "ok" || it.Reason != "recovered" {
		t.Fatalf("%+v", it)
	}
	if r := command(t, 3, "transport", "replenish", "--request-id", "req-f"); reason(r) != "replenish_not_configured" {
		t.Fatal(r)
	}
	if l.count("spare ") != 0 {
		t.Fatal(l.log())
	}
}

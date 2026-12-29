package control

import (
	"os"
	"path/filepath"
	"testing"
	"time"

	"fleet/internal/profile"
)

func TestJobReceiptAfterPromotion(t *testing.T) {
	a, b, dir := replicated(t)
	seed(t, a)
	primary := elected(t, a, nil)
	path := filepath.Join(dir, "runner")
	if err := os.WriteFile(path, []byte(`#!/usr/bin/env python3
import sys,json,pathlib
q=json.load(sys.stdin)
act=q.pop("action")
with open("calls","a") as f: f.write(act+"\n")
if act=="submit":
    assert q.pop("argv")==["once"]
    with open("effect","x") as f: f.write(q["receiptId"])
    sys.exit(7)
assert act=="status" and "argv" not in q
q["receiptId"]=pathlib.Path("effect").read_text() if pathlib.Path("visible").exists() else "0"*64
print(json.dumps(dict(q,status="succeeded",exitCode=0)))
`), 0700); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	for _, e := range []*Engine{primary, b} {
		e.Policy.Workloads = Workloads{Compute: Driver{Mode: "automatic", Path: path, SHA: sha, Limit: 1, Supports: []string{"receipt-v1"}}, Targets: map[string]WorkTarget{"alpha": {1, "env", "ext", "boot", []string{"compute"}}}}
		e.Policy.Profiles = map[string]string{"default": "digest"}
	}
	if err := primary.update(func(s *State) error {
		s.Generations["alpha"] = 1
		s.Machines["alpha"] = &Machine{Endpoint: Endpoint{Name: "alpha", Generation: 1, ExternalID: "ext", EnvironmentID: "env"}, BootID: "boot", Phase: "ready", Profile: profile.Profile{Name: "default", Digest: "digest"}, Observed: primary.now()}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	r, err := primary.RunJob(ctx, "compute", "default", "alpha", "example", []string{"once"})
	if err != nil || r.Status != "uncertain" || len(r.ReceiptID) != 64 {
		t.Fatal(r, err)
	}
	before := state(t, b)
	if before.Version != 6 || before.Jobs["example"].ReceiptID != r.ReceiptID {
		t.Fatal("unbound replica")
	}
	// The old clock was ahead. A stale receipt must not free the executor.
	now := before.Jobs["example"].Updated.Add(-time.Hour)
	b.Now = func() time.Time { return now }
	next := elected(t, b, before)
	for range 2 {
		if err := next.Tick(ctx, next.leader.Writer); err != nil {
			t.Fatal(err)
		}
	}
	if s := state(t, b); !s.busy("alpha") || s.Jobs["example"].CheckedEpoch != next.leader.Epoch {
		t.Fatal(s.Jobs)
	}
	if err := os.WriteFile(filepath.Join(dir, "visible"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	now = now.Add(61 * time.Second)
	if err := next.Tick(ctx, next.leader.Writer); err != nil {
		t.Fatal(err)
	}
	if s := state(t, b); s.busy("alpha") || s.Jobs["example"].Status != "succeeded" {
		t.Fatal(s.Jobs)
	}
	if r2, err := next.RunJob(ctx, "compute", "default", "alpha", "example", []string{"once"}); err != nil || r2.Status != "succeeded" || r2.ReceiptID != r.ReceiptID {
		t.Fatal(r2, err)
	}
	calls, err := os.ReadFile(filepath.Join(dir, "calls"))
	if err != nil || string(calls) != "submit\nstatus\nstatus\n" {
		t.Fatal(string(calls), err)
	}
}

func TestJobWaitForManagedProvision(t *testing.T) {
	e := managedLab(t)
	w := elected(t, e, nil)
	provision := func(until time.Time) (any, error) {
		return e.ProvisionJobUntil(ctx, "compute", "default", "new-worker", "managed", "auto", "", []string{"echo", "once"}, until)
	}
	first, err := provision(time.Now().Add(-time.Second))
	if err != nil {
		t.Fatal(err)
	}
	if op, ok := first.(*Operation); !ok || op.Status != "queued" || len(state(t, e).Jobs) != 0 {
		t.Fatalf("expired wait dispatched work: %#v", first)
	}
	// A second presentation follows the same operation. The caller retains
	// the command while the manager creates the machine.
	done := make(chan error, 1)
	go func() {
		time.Sleep(100 * time.Millisecond)
		done <- w.Tick(ctx, w.leader.Writer)
	}()
	reply, err := provision(time.Now().Add(10 * time.Second))
	if tickErr := <-done; tickErr != nil {
		t.Fatal(tickErr)
	}
	if err != nil {
		t.Fatal(err)
	}
	job, ok := reply.(JobReply)
	if !ok || job.Name != "new-worker" || job.Status != "running" {
		t.Fatalf("dispatch after creation: %#v", reply)
	}
	final, err := e.WaitJob(ctx, job, time.Now().Add(5*time.Second))
	if err != nil || final.Status != "succeeded" {
		t.Fatal(final, err)
	}
	s := state(t, e)
	if len(s.Operations) != 1 || len(s.Jobs) != 1 || s.busy("new-worker") {
		t.Fatal("duplicate operation or held reservation")
	}
}

func TestJobAuthorityPromotedReader(t *testing.T) {
	source, reserve, dir := replicated(t)
	seed(t, source)
	primary := elected(t, source, nil)
	fixture, home := authorityFixture(t)
	w := fixture.Policy.Workloads
	origin := *w.Authority
	reader := filepath.Join(dir, "status-only")
	script := `#!/usr/bin/env python3
import sys,json,pathlib
q=json.load(sys.stdin)
assert q.pop("action")=="status" and "argv" not in q
with open("lookups","a") as f: f.write(q["receiptId"]+"\n")
if pathlib.Path("wrong").exists(): q["bootId"]="other"
print(json.dumps(dict(q,status="succeeded",exitCode=0)))
`
	if err := os.WriteFile(reader, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	pin, err := AdapterDigest(reader)
	if err != nil {
		t.Fatal(err)
	}
	gate := filepath.Join(dir, "other-transport")
	if err := os.WriteFile(gate, []byte("#!/bin/sh\nexec '"+origin.Path+"'\n"), 0700); err != nil {
		t.Fatal(err)
	}
	gpin, err := AdapterDigest(gate)
	if err != nil {
		t.Fatal(err)
	}
	r := &ReceiptRecovery{SourceAuthority: origin, SourceAdapter: w.Compute.SHA, Authority: Authority{gate, gpin}, Reader: Authority{reader, pin}}
	reserve.Policy.Workloads = Workloads{Recovery: r, Targets: w.Targets}
	if !reserve.Policy.Workloads.valid() {
		t.Fatal("valid reader rejected")
	}
	mixed := w
	mixed.Recovery = r
	if mixed.valid() {
		t.Fatal("reader also permits dispatch")
	}
	primary.Policy.Workloads = w
	primary.Policy.Profiles = fixture.Policy.Profiles
	ready := state(t, fixture)
	ready.Machines["alpha"].Observed = primary.now()
	if err := primary.update(func(s *State) error {
		s.Generations = ready.Generations
		s.Machines = ready.Machines
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	reply, err := primary.RunJob(ctx, "compute", "default", "alpha", "cross", []string{"private-argument"})
	if err != nil || reply.Status != "uncertain" {
		t.Fatal(reply, err)
	}
	before := state(t, reserve)
	if before.Version != 8 || before.Jobs["cross"].JobIdentity != reply.JobIdentity {
		t.Fatal("missing admission")
	}
	if _, err := reserve.QueryJob(ctx, "reconcile", "cross"); err != ErrBusy {
		t.Fatal("passive reconciliation", err)
	}
	// Remove both the original controller and the dispatch driver.
	for _, path := range []string{primary.Path, w.Compute.Path, filepath.Join(home, "receipt")} {
		if err := os.Remove(path); err != nil {
			t.Fatal(err)
		}
	}
	next := elected(t, reserve, before)
	query := func(want string) {
		t.Helper()
		got, err := next.QueryJob(ctx, "reconcile", "cross")
		if err != nil || got.Status != want || got.JobIdentity != reply.JobIdentity || state(t, next).busy("alpha") != (want == "uncertain") {
			t.Fatal(got, err)
		}
	}
	r.SourceAuthority.Path += "-stale"
	query("uncertain")
	r.SourceAuthority = origin
	r.SourceAdapter = hash("other")
	query("uncertain")
	r.SourceAdapter = w.Compute.SHA
	r.Reader.SHA = hash("changed")
	query("uncertain")
	r.Reader.SHA = pin
	target := w.Targets["alpha"]
	delete(w.Targets, "alpha")
	query("uncertain")
	w.Targets["alpha"] = target
	if _, err := os.Stat(filepath.Join(dir, "lookups")); !os.IsNotExist(err) {
		t.Fatal("unauthorized lookup")
	}
	wrong := filepath.Join(dir, "wrong")
	if err := os.WriteFile(wrong, nil, 0600); err != nil {
		t.Fatal(err)
	}
	query("uncertain")
	if err := os.Remove(wrong); err != nil {
		t.Fatal(err)
	}
	query("succeeded")
	query("succeeded")
	if data, err := os.ReadFile(filepath.Join(dir, "lookups")); err != nil || string(data) != reply.ReceiptID+"\n"+reply.ReceiptID+"\n" {
		t.Fatal("extra lookup", err)
	}
	if _, err := next.RunJob(ctx, "compute", "default", "alpha", "new", []string{"other"}); err != ErrPolicy {
		t.Fatal("reader admitted work", err)
	}

	// Even an explicit reconcile on this route cannot cancel an unspent
	// reservation or convert it into a dispatch. Simulate another admission
	// at the pre-consumption boundary with its own immutable identity.
	pending := before.Jobs["cross"]
	pending.ID = "reserved"
	pending.ReceiptID = hash("reserved-receipt")
	pending.Status = "uncertain"
	pending.Reason = "submission_pending"
	if err := next.update(func(s *State) error { s.Jobs[pending.ID] = pending; return nil }); err != nil {
		t.Fatal(err)
	}
	if got := origin.decision(ctx, pending, "reserve", NewID(), ""); got != "reserved" {
		t.Fatal(got)
	}
	for _, action := range []string{"status", "reconcile", "logs"} {
		got, err := next.QueryJob(ctx, action, pending.ID)
		if err != nil || got.Status != "uncertain" || got.JobIdentity != pending.JobIdentity || got.Logs != "" {
			t.Fatal(got, err)
		}
	}
	if got := origin.decision(ctx, pending, "inspect", "", ""); got != "reserved" || !state(t, next).busy("alpha") {
		t.Fatal(got)
	}
	if data, err := os.ReadFile(filepath.Join(dir, "lookups")); err != nil || string(data) != reply.ReceiptID+"\n"+reply.ReceiptID+"\n" {
		t.Fatal("unspent reservation reached reader", err)
	}
}

package control

import (
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

func projectRevocationLab(t *testing.T) (*Engine, string, Job) {
	t.Helper()
	e, dir := projectLossLab(t)
	d := &e.Policy.Workloads.Compute
	script := `#!/usr/bin/env python3
import json,sys,os
q=json.load(sys.stdin)
a=q.pop("action")
with open("calls","a") as out:out.write(a+"\n")
mode=open("mode").read() if os.path.exists("mode") else ""
if a=="revoke-project":
    assert q.pop("projectSource")=="b"*64
    marker=q.pop("projectRevocation")
    assert len(marker)==64 and "argv" not in q
    with open("decision","x") as f:f.write(marker)
    if mode=="lost":sys.exit(8)
    if mode=="false-positive":
        print(json.dumps(dict(q,status="failed",reason="revoked")))
        sys.exit(0)
    print(json.dumps(dict(q,status="running",reason="revocation_pending")))
    sys.exit(0)
assert "projectSource" not in q and "projectRevocation" not in q and "argv" not in q
if a=="status":
    if mode=="lost":sys.exit(8)
    r=dict(q,status="failed",reason="revoked")
    if mode=="bad":r["receiptId"]="c"*64
    if mode=="wrong-code":r["exitCode"]=0
    if mode=="natural":r=dict(q,status="succeeded",reason="exited",exitCode=0)
    if mode=="still":r=dict(q,status="running",reason="revocation_pending")
    if mode=="expired":r["reason"]="expired"
elif a=="collect":
    r=dict(q,status="failed",reason="revoked",result=dict(status="unavailable",reason="revoked",
        sha256="d"*64,sourceSha256="b"*64))
    if mode=="swap-loss":r["result"]["reason"]="supervisor_lost"
elif a=="discard":
    assert q.pop("lossSha256")=="d"*64
    r=dict(q,status="failed",reason="revoked",result=dict(status="discarded",sha256="d"*64))
else:
    raise ValueError("unexpected_action")
print(json.dumps(r))
`
	if err := os.WriteFile(d.Path, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	digest, err := AdapterDigest(d.Path)
	if err != nil {
		t.Fatal(err)
	}
	d.SHA = digest
	d.Supports = append(d.Supports, projectControlCapability)
	var j Job
	if err = e.update(func(s *State) error {
		j = s.Jobs["lost"]
		j.Reason, j.Status, j.Adapter = "running", "running", d.SHA
		s.Jobs[j.ID] = j
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	e.Policy.Workloads.ProjectRevocations = map[string]ProjectRevocationGrant{j.ID: {
		Name: j.Name, Generation: j.Generation, External: j.External, Environment: j.Environment, Boot: j.Boot,
		ReceiptID: j.ReceiptID, Source: j.ProjectSource, Adapter: j.Adapter,
	}}
	delete(e.Policy.Workloads.Targets, j.Name)
	if !e.Policy.Workloads.valid() || state(t, e).Version != 11 {
		t.Fatal("wrong fixture")
	}
	return e, dir, j
}

func setProjectReply(t *testing.T, dir, mode string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(dir, "mode"), []byte(mode), 0600); err != nil {
		t.Fatal(err)
	}
}

func TestProjectRevocationNeedsExplicitExactGrant(t *testing.T) {
	e, dir, j := projectRevocationLab(t)
	w := &e.Policy.Workloads
	original := w.ProjectRevocations[j.ID]
	if _, err := e.RevokeProject(ctx, j.ID, ""); err != ErrInput {
		t.Fatal(err)
	}
	if _, err := e.RevokeProject(ctx, j.ID, hash("other")); err != ErrConflict {
		t.Fatal(err)
	}
	if _, err := e.RevokeProject(ctx, "other", j.ReceiptID); err != ErrMissing {
		t.Fatal(err)
	}
	w.ProjectRevocations["other"] = original
	if w.valid() {
		t.Fatal("duplicate receipt")
	}
	delete(w.ProjectRevocations, "other")
	delete(w.ProjectRevocations, j.ID)
	if _, err := e.RevokeProject(ctx, j.ID, j.ReceiptID); err != ErrPolicy {
		t.Fatal(err)
	}
	for _, change := range []func(*ProjectRevocationGrant){
		func(g *ProjectRevocationGrant) { g.Generation++ }, func(g *ProjectRevocationGrant) { g.Name = "beta" },
		func(g *ProjectRevocationGrant) { g.Environment = "other" }, func(g *ProjectRevocationGrant) { g.External = "other" },
		func(g *ProjectRevocationGrant) { g.Boot = "other" }, func(g *ProjectRevocationGrant) { g.Source = hash("other") },
		func(g *ProjectRevocationGrant) { g.ReceiptID = hash("other") }, func(g *ProjectRevocationGrant) { g.Adapter = hash("other") },
	} {
		bad := original
		change(&bad)
		w.ProjectRevocations[j.ID] = bad
		if _, err := e.RevokeProject(ctx, j.ID, j.ReceiptID); err != ErrPolicy {
			t.Fatal(bad, err)
		}
	}
	w.ProjectRevocations[j.ID] = original
	w.Compute.Supports = w.Compute.Supports[:2]
	if w.valid() {
		t.Fatal("missing explicit capability")
	}
	if _, err := e.RevokeProject(ctx, j.ID, j.ReceiptID); err != ErrPolicy {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(dir, "calls")); !os.IsNotExist(err) {
		t.Fatal("unexpected delivery")
	}
	if state(t, e).Version != 11 {
		t.Fatal("refusal changed state")
	}
}

func TestProjectRevocationLostReplyAndExactDiscard(t *testing.T) {
	e, dir, j := projectRevocationLab(t)
	setProjectReply(t, dir, "lost")
	r, err := e.RevokeProject(ctx, j.ID, j.ReceiptID)
	if err != nil || r.Status != "uncertain" {
		t.Fatal(r, err)
	}
	s := state(t, e)
	raw, err := os.ReadFile(filepath.Join(dir, "decision"))
	if err != nil || s.Version != 17 || string(raw) != j.revocationDigest() ||
		s.Jobs[j.ID].ProjectRevocation != string(raw) || !s.busy(j.Name) {
		t.Fatal(s.Version, err)
	}
	if _, err = e.QueryJob(ctx, "collect", j.ID); err != ErrBusy {
		t.Fatal(err)
	}
	if r, err = e.QueryJob(ctx, "logs", j.ID); err != nil || r.Status != "uncertain" || r.Logs != "" {
		t.Fatal(r, err)
	}
	for _, mode := range []string{"lost", "bad", "wrong-code"} {
		setProjectReply(t, dir, mode)
		r, err = e.RevokeProject(ctx, j.ID, j.ReceiptID)
		if err != nil || r.Status != "uncertain" || !state(t, e).busy(j.Name) {
			t.Fatal(mode, r, err)
		}
	}
	setProjectReply(t, dir, "still")
	if r, err = e.QueryJob(ctx, "status", j.ID); err != nil || r.Reason != "revocation_pending" || !state(t, e).busy(j.Name) {
		t.Fatal(r, err)
	}
	setProjectReply(t, dir, "")
	if r, err = e.QueryJob(ctx, "status", j.ID); err != nil || r.Reason != "revoked" || !projectLossTerminal(r) || state(t, e).busy(j.Name) {
		t.Fatal(r, err)
	}
	if _, err = e.QueryJob(ctx, "collect", j.ID); err != ErrPolicy {
		t.Fatal(err)
	}
	if !state(t, e).projectResultPending(j.Name, j.Generation) {
		t.Fatal("missing quarantine")
	}
	e.Policy.Workloads.Targets[j.Name] = WorkTarget{j.Generation, j.Environment, j.External, j.Boot, []string{"compute"}}
	setProjectReply(t, dir, "swap-loss")
	if r, err = e.QueryJob(ctx, "collect", j.ID); err != nil || r.Status != "uncertain" || r.Result != nil {
		t.Fatal(r, err)
	}
	setProjectReply(t, dir, "")
	if _, err = e.QueryJob(ctx, "discard", j.ID); err != ErrInput {
		t.Fatal(err)
	}
	if r, err = e.DiscardLostProject(ctx, j.ID, strings.Repeat("d", 64)); err != nil || r.Result == nil || r.Result.Status != "discarded" || state(t, e).projectResultPending(j.Name, j.Generation) {
		t.Fatal(r, err)
	}
	calls, err := os.ReadFile(filepath.Join(dir, "calls"))
	if err != nil || strings.Count(string(calls), "revoke-project\n") != 1 || strings.Count(string(calls), "discard\n") != 1 ||
		strings.Contains(string(calls), "submit") || strings.Contains(string(calls), "logs") {
		t.Fatal(string(calls), err)
	}
}

func TestProjectRevocationRaceAndNaturalCompletion(t *testing.T) {
	e, dir, j := projectRevocationLab(t)
	setProjectReply(t, dir, "still")
	var wg sync.WaitGroup
	for range 4 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if r, err := e.RevokeProject(ctx, j.ID, j.ReceiptID); err != nil || r.Status != "running" || r.Reason != "revocation_pending" {
				t.Error(r, err)
			}
		}()
	}
	wg.Wait()
	calls, err := os.ReadFile(filepath.Join(dir, "calls"))
	if err != nil || strings.Count(string(calls), "revoke-project\n") != 1 {
		t.Fatal(string(calls), err)
	}
	setProjectReply(t, dir, "natural")
	r, err := e.QueryJob(ctx, "status", j.ID)
	if err != nil || r.Status != "succeeded" || r.Reason != "exited" || r.ExitCode == nil || *r.ExitCode != 0 {
		t.Fatal(r, err)
	}
	late, err := e.RevokeProject(ctx, j.ID, j.ReceiptID)
	if err != nil || late.Status != "succeeded" || late.Reason != "exited" {
		t.Fatal(late, err)
	}
	if _, err = e.DiscardLostProject(ctx, j.ID, hash("not a loss")); err != ErrPolicy {
		t.Fatal("stop-only grant allowed discard", err)
	}
	e.Policy.Workloads.Targets[j.Name] = WorkTarget{j.Generation, j.Environment, j.External, j.Boot, []string{"compute"}}
	if _, err = e.DiscardLostProject(ctx, j.ID, hash("not a loss")); err != ErrConflict {
		t.Fatal(err)
	}
}

func TestProjectRevocationRejectsUnboundStateAndForgedAck(t *testing.T) {
	e, dir, j := projectRevocationLab(t)
	setProjectReply(t, dir, "false-positive")
	r, err := e.RevokeProject(ctx, j.ID, j.ReceiptID)
	if err != nil || r.Status != "uncertain" || !state(t, e).busy(j.Name) {
		t.Fatal(r, err)
	}
	for _, change := range []func(*Job){
		func(x *Job) { x.ProjectSource = hash("other") }, func(x *Job) { x.ReceiptID = hash("other") },
		func(x *Job) { x.Mode = "thread" }, func(x *Job) { x.Intent = hash("other") }, func(x *Job) { x.ProjectRevocation = hash("other") },
		func(x *Job) { x.Queue = &WarmTicket{Order: 1} },
	} {
		s := state(t, e)
		altered := s.Jobs[j.ID]
		change(&altered)
		s.Jobs[j.ID] = altered
		if s.validJobs() {
			t.Fatal("forged revocation", altered)
		}
	}
	s := state(t, e)
	dupe := j
	dupe.ID, dupe.Status = "other", "failed"
	s.Jobs[dupe.ID] = dupe
	if s.validJobs() {
		t.Fatal("duplicate project receipt")
	}
}

func TestProjectRevocationExpiryAndArdiaSchema(t *testing.T) {
	e, dir, j := projectRevocationLab(t)
	e.Policy.Workloads.Targets[j.Name] = WorkTarget{j.Generation, j.Environment, j.External, j.Boot, []string{"compute"}}
	setProjectReply(t, dir, "expired")
	r, err := e.QueryJob(ctx, "status", j.ID)
	if err != nil || !projectLossTerminal(r) || r.Reason != "expired" || state(t, e).Version != 17 {
		t.Fatal(r, err)
	}
	s := State{Operations: map[string]*Operation{"browser": {Plan: Plan{Request: Request{ArdiaPolicy: hash("policy")}}}},
		Jobs: map[string]Job{"queued": {Queue: &WarmTicket{ProjectGrants: []string{hash("grant")}}}}}
	if s.schemaVersion() != 17 {
		t.Fatal("older writer can drop browser policy")
	}
}

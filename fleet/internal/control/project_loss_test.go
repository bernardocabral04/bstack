package control

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"fleet/internal/profile"
)

func TestProjectLossResultFormat(t *testing.T) {
	source := hash("source")
	r := ProjectResult{Status: "unavailable", Reason: "supervisor_lost", SHA: hash("loss"), Source: source}
	if !r.valid("collect", source) || r.valid("discard", source) || r.valid("collect", hash("other")) {
		t.Fatal("wrong declaration binding")
	}
	for _, change := range []func(*ProjectResult){
		func(r *ProjectResult) { r.SHA = "" },
		func(r *ProjectResult) { r.Reason = "result_lost" },
		func(r *ProjectResult) { r.Path = "/partial" },
		func(r *ProjectResult) { r.Changes = new(int) },
		func(r *ProjectResult) { r.Patch = hash("partial") },
	} {
		bad := r
		change(&bad)
		if bad.valid("collect", source) {
			t.Fatal("unconfirmed or partial result", bad)
		}
	}
}

func projectLossLab(t *testing.T) (*Engine, string) {
	t.Helper()
	e := lab(t)
	e.Simulated = false
	dir := filepath.Dir(filepath.Dir(e.Path))
	path := filepath.Join(dir, "driver")
	script := `#!/usr/bin/env python3
import json,sys,os
q=json.load(sys.stdin)
a=q.pop('action')
sha=q.pop('lossSha256',None)
with open('calls','a') as f: f.write(a+' '+str(sha)+'\n')
mode=open('mode').read() if os.path.exists('mode') else ''
r=dict(q,status='failed',reason='operator_resolved')
if a=='collect':
    assert sha is None
    r['result']=dict(status='unavailable',reason='supervisor_lost',sha256='a'*64,sourceSha256='b'*64)
    if mode=='swapped': r['receiptId']='e'*64
    if mode=='partial': r['result']['path']='/partial'
    if mode=='generation': r['generation']=2
    if mode=='source': r['result']['sourceSha256']='d'*64
    if mode=='other': r['reason']='spawn_failed'
    if mode=='exit': r['exitCode']=1
elif a=='discard':
    assert sha=='a'*64
    if mode=='lost': sys.exit(7)
    r['result']=dict(status='discarded',sha256='f'*64 if mode=='mismatch' else sha)
    if mode=='changed': r['reason']='spawn_failed'
print(json.dumps(r))
`
	if err := os.WriteFile(path, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	driverSHA, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	e.Policy = Policy{
		Profiles: map[string]string{"default": "digest"},
		Workloads: Workloads{
			Compute: Driver{Mode: "automatic", Path: path, SHA: driverSHA, Limit: 1, Supports: []string{projectTask, "receipt-v1"}},
			Targets: map[string]WorkTarget{"alpha": {1, "env", "ext", "boot", []string{"compute"}}},
		},
	}
	if err = e.update(func(s *State) error {
		s.Generations["alpha"] = 1
		m := &Machine{Endpoint: Endpoint{Name: "alpha", Generation: 1, ExternalID: "ext", EnvironmentID: "env"},
			BootID: "boot", Phase: "ready", Profile: profile.Profile{Name: "default", Digest: "digest"}, Observed: e.now()}
		s.Machines[m.Name] = m
		id := jobIdentity(m, "lost")
		id.ReceiptID = hash("admission")
		s.Jobs = map[string]Job{id.ID: {
			JobReply: JobReply{JobIdentity: id, Status: "uncertain", Reason: "supervisor_lost"},
			Mode:     "compute", Profile: "default", Intent: hash("intent"), Adapter: driverSHA,
			ProjectSource: strings.Repeat("b", 64), Updated: e.now(),
		}}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	return e, dir
}

func TestProjectLossRequiresAcknowledgementAfterTerminalProof(t *testing.T) {
	e, dir := projectLossLab(t)
	digest := strings.Repeat("a", 64)
	pending := func() {
		t.Helper()
		if !state(t, e).projectResultPending("alpha", 1) {
			t.Fatal("retirement no longer blocked")
		}
	}
	pending()
	for _, bad := range []string{"", "123", strings.ToUpper(digest)} {
		if _, err := e.DiscardLostProject(ctx, "lost", bad); err != ErrInput {
			t.Fatal(err)
		}
	}
	if _, err := e.DiscardLostProject(ctx, "lost", digest); err != ErrBusy {
		t.Fatal("active job", err)
	}
	if _, err := os.Stat(filepath.Join(dir, "calls")); !os.IsNotExist(err) {
		t.Fatal("contacted executor too early")
	}
	r, err := e.QueryJob(ctx, "status", "lost")
	if err != nil || !projectLossTerminal(r) {
		t.Fatal(r, err)
	}
	pending()
	collected, err := e.QueryJob(ctx, "collect", "lost")
	if err != nil || collected.Result == nil || collected.Result.SHA != digest || collected.Result.Status != "unavailable" {
		t.Fatal(collected, err)
	}
	if _, err := e.QueryJob(ctx, "discard", "lost"); err != ErrInput {
		t.Fatal("ordinary discard", err)
	}
	if _, err := e.DiscardLostProject(ctx, "lost", hash("other")); err != ErrConflict {
		t.Fatal("wrong approval", err)
	}
	setMode := func(mode string) {
		t.Helper()
		if err := os.WriteFile(filepath.Join(dir, "mode"), []byte(mode), 0600); err != nil {
			t.Fatal(err)
		}
	}
	for _, mode := range []string{"swapped", "partial", "source", "generation", "other", "exit"} {
		setMode(mode)
		r, err := e.DiscardLostProject(ctx, "lost", digest)
		if err != nil || r.Status != "uncertain" || r.Result != nil {
			t.Fatal(mode, r, err)
		}
		pending()
	}
	if calls, err := os.ReadFile(filepath.Join(dir, "calls")); err != nil || strings.Contains(string(calls), "discard") {
		t.Fatal(string(calls), err)
	}
	for _, mode := range []string{"lost", "mismatch", "changed"} {
		setMode(mode)
		r, err := e.DiscardLostProject(ctx, "lost", digest)
		if err != nil || r.Status != "uncertain" || r.Result != nil {
			t.Fatal(mode, r, err)
		}
		pending()
	}
	setMode("")
	for range 2 {
		done, err := e.DiscardLostProject(ctx, "lost", digest)
		if err != nil || done.Result == nil || done.Result.Status != "discarded" || !projectLossTerminal(done) {
			t.Fatal(done, err)
		}
		s := state(t, e)
		j := s.Jobs["lost"]
		if s.projectResultPending("alpha", 1) || j.ProjectClosed != digest || j.ReceiptID != r.ReceiptID || !projectLossTerminal(j.JobReply) {
			t.Fatal(j)
		}
	}
}

func TestProjectLossRejectsRecycledOrRevokedTarget(t *testing.T) {
	e, dir := projectLossLab(t)
	if err := e.update(func(s *State) error {
		j := s.Jobs["lost"]
		j.Status, j.Reason = "failed", "operator_resolved"
		s.Jobs[j.ID] = j
		s.Machines[j.Name].Generation++
		s.Generations[j.Name]++
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := e.DiscardLostProject(ctx, "lost", hash("loss")); err != ErrConflict {
		t.Fatal(err)
	}
	delete(e.Policy.Workloads.Targets, "alpha")
	if _, err := e.DiscardLostProject(ctx, "lost", hash("loss")); err != ErrPolicy {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(dir, "calls")); !os.IsNotExist(err) {
		t.Fatal("contacted wrong executor")
	}
}

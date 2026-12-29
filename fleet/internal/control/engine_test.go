package control

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"fleet/internal/profile"
)

var ctx = context.Background()

func lab(t *testing.T) *Engine {
	t.Helper()
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	return &Engine{Path: filepath.Join(root, "state", "test.sqlite"), Simulated: true, Policy: Simulation(), Now: func() time.Time { return time.Unix(1600000000, 0) }}
}
func submit(t *testing.T, e *Engine, r Request, status string) *Operation {
	t.Helper()
	o, err := e.Submit(ctx, r, false)
	if err != nil {
		t.Fatal(err)
	}
	if o.Status != status {
		t.Fatalf("%s: %s (%s) at %s", r.ID, o.Status, o.Reason, o.Stage)
	}
	return o
}
func state(t *testing.T, e *Engine) *State {
	t.Helper()
	s, err := e.Read()
	if err != nil {
		t.Fatal(err)
	}
	return s
}
func create(name string) Request {
	return Request{ID: "create-" + name, Action: "create", Provider: "anthropic", Name: name}
}
func TestLostReceiptNoReplay(t *testing.T) {
	e := lab(t)
	r := create("alpha")
	r.Fault = "lost-reply"
	if _, err := e.Preview(r); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Dir(e.Path)); !os.IsNotExist(err) {
		t.Fatal("plan wrote state")
	}
	o := submit(t, e, r, "uncertain")
	if o.Pending == nil || o.Pending.Action != "create" {
		t.Fatal(o)
	}
	submit(t, e, r, "uncertain")
	if _, err := e.Cancel(r.ID); !errors.Is(err, ErrBusy) {
		t.Fatal(err)
	}
	var actions []string
	e.Invoke = func(_ context.Context, c Call) Reply { actions = append(actions, c.Action); return e.simulate(c) }
	resumed, err := e.Resume(ctx, r.ID)
	if err != nil || resumed.Status != "completed" || !slices.Equal(actions, []string{"lookup", "bootstrap", "verify", "integrations"}) {
		t.Fatal(resumed, err, actions)
	}
	submit(t, e, r, "completed")
	if len(actions) != 4 {
		t.Fatal(actions)
	}
	r.Profile = "development"
	if _, err := e.Submit(ctx, r, false); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
}
func TestMeshAndGeneration(t *testing.T) {
	e := lab(t)
	for _, r := range []Request{create("alpha"), {ID: "b", Action: "create", Provider: "openai", Name: "beta"}, {ID: "c", Action: "add", Provider: "local", Name: "gamma"}, {ID: "d", Action: "add", Provider: "ssh", Name: "delta", Target: "me@host"}} {
		submit(t, e, r, "completed")
	}
	s := state(t, e)
	ports := map[int]bool{}
	for _, m := range s.Machines {
		if m.Phase != "ready" || ports[m.Port] {
			t.Fatal(m)
		}
		ports[m.Port] = true
	}
	if len(s.Links) != 12 {
		t.Fatal(len(s.Links))
	}
	o := submit(t, e, Request{ID: "proof", Action: "mesh-verify", Name: "mesh"}, "completed")
	if len(o.Checked) != 12 {
		t.Fatal(len(o.Checked))
	}
	submit(t, e, Request{ID: "silence", Action: "health", Name: "alpha", Fault: "offline"}, "failed")
	submit(t, e, Request{ID: "reconcile", Action: "mesh-reconcile", Name: "mesh"}, "completed")
	if len(state(t, e).Links) != 12 {
		t.Fatal("lost visibility revoked a link")
	}
	submit(t, e, Request{ID: "retire", Action: "destroy", Name: "alpha", Generation: 1}, "completed")
	if len(state(t, e).Links) != 6 {
		t.Fatal("wrong revocations")
	}
	r := create("alpha")
	r.ID = "second"
	if submit(t, e, r, "completed").Generation != 2 {
		t.Fatal("generation reused")
	}
	if _, err := e.Submit(ctx, Request{ID: "stale", Action: "destroy", Name: "alpha", Generation: 1}, false); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
}
func TestRevokeContinuesAfterUnconfirmedCancellation(t *testing.T) {
	e := lab(t)
	for _, name := range []string{"alpha", "beta", "gamma"} {
		submit(t, e, Request{ID: "add-" + name, Action: "add", Provider: "local", Name: name}, "completed")
	}
	var cuts []string
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "revoke" {
			cuts = append(cuts, edgeKey(*c.Source, *c.Destination))
			if len(cuts) == 1 {
				return problem("blocked", "cancellation_unconfirmed")
			}
		}
		return e.simulate(c)
	}
	o := submit(t, e, Request{ID: "retire", Action: "remove", Name: "alpha", Generation: 1}, "blocked")
	s := state(t, e)
	if len(cuts) != 4 || o.Pending != nil || o.Reason != "cancellation_unconfirmed" ||
		len(s.Links) != 3 || s.Machines["alpha"] == nil {
		t.Fatal(cuts, o, s.Links)
	}
	if l := s.Links[cuts[0]]; l.Verified || !l.CancellationPending {
		t.Fatal(l)
	}
	o, err := e.Resume(ctx, "retire")
	if err != nil || o.Status != "completed" || len(cuts) != 5 || cuts[4] != cuts[0] || len(state(t, e).Links) != 2 {
		t.Fatal(err, o, cuts)
	}
}

func TestQueueBudgetCancelAndCapacity(t *testing.T) {
	e := lab(t)
	d := e.Policy.Providers["anthropic"]
	d.Limit = 1
	price := 10
	d.Cost = &price
	e.Policy.Providers["anthropic"] = d
	r := create("one")
	if p, err := e.Preview(r); err != nil || !slices.Contains(p.Obstacles, "budget_exceeded") {
		t.Fatal(p, err)
	}
	submit(t, e, r, "blocked")
	e.Policy.Budget = 20
	if o, err := e.Resume(ctx, r.ID); err != nil || o.Status != "completed" {
		t.Fatal(o, err)
	}
	b := create("two")
	if o := submit(t, e, b, "queued"); o.Reason != "capacity" {
		t.Fatal(o)
	}
	if _, err := e.Cancel(b.ID); err != nil {
		t.Fatal(err)
	}
	if len(state(t, e).Machines) != 1 {
		t.Fatal("leaked reservation")
	}
	c := create("three")
	c.Provider = "openai"
	if o, err := e.Submit(ctx, c, true); err != nil || o.Status != "queued" {
		t.Fatal(o, err)
	}
	if err := e.Tick(ctx, "owner"); err != nil {
		t.Fatal(err)
	}
	if err := e.Tick(ctx, "second"); !errors.Is(err, ErrBusy) {
		t.Fatal(err)
	}
	if s := state(t, e); len(s.Machines) != 2 || s.Operations[c.ID].Status != "completed" {
		t.Fatal(s)
	}
}
func TestAuthIdentityAndInterruption(t *testing.T) {
	e := lab(t)
	r := create("auth")
	r.Fault = "auth"
	if submit(t, e, r, "blocked").Reason != "authentication_required" {
		t.Fatal("auth")
	}
	if len(state(t, e).Machines) != 0 {
		t.Fatal("auth reserved")
	}
	if o, err := e.Resume(ctx, r.ID); err != nil || o.Status != "completed" {
		t.Fatal(o, err)
	}
	r = create("wrong")
	r.Fault = "identity"
	if submit(t, e, r, "uncertain").Reason != "identity_mismatch" {
		t.Fatal("identity")
	}
	if state(t, e).Machines[r.Name].Phase != "quarantined" {
		t.Fatal("not quarantined")
	}
	e.Invoke = func(_ context.Context, c Call) Reply { t.Fatal("retry", c); return Reply{} }
	if o, err := e.Resume(ctx, r.ID); err != nil || o.Status != "uncertain" {
		t.Fatal(o, err)
	}
}
func TestProvenStopOnly(t *testing.T) {
	e := lab(t)
	submit(t, e, create("one"), "completed")
	start := e.now()
	var now time.Time
	e.Now = func() time.Time { return now }
	repairs := 0
	reason := "unreachable"
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "observe" {
			return Reply{Version: 1, Status: "blocked", Reason: reason, ExternalID: c.ExternalID, EnvironmentID: c.EnvironmentID}
		}
		if c.Action == "recover" {
			repairs++
		}
		return e.simulate(c)
	}
	for i, cause := range []string{"unreachable", "t3_stopped"} {
		reason = cause
		now = start.Add(time.Duration(i+1) * 6 * time.Minute)
		if err := e.Tick(ctx, "daemon"); err != nil {
			t.Fatal(err)
		}
		if repairs != i {
			t.Fatalf("%s: %d repairs", cause, repairs)
		}
	}
}
func TestDriverProtocol(t *testing.T) {
	e := lab(t)
	e.Simulated = false
	root := filepath.Dir(filepath.Dir(e.Path))
	path := filepath.Join(root, "driver")
	script := `#!/usr/bin/env python3
import sys,json
v=json.load(sys.stdin)
assert set(v['profile'])==set('tools agents agentHomeSync server desktop scope peers cpa transport os revision'.split())
assert v['profile']['peers']=='' and v['name']=='a'
with open('calls','a') as f:f.write(v['requestId']+'\n')
if v['action']=='preflight':
    print(json.dumps(dict(version=1,status='ok')))
    sys.exit(0)
print(json.dumps(dict(version=1,status='ok',externalId='vm',environmentId='environment',verified=True)))
`
	if err := os.WriteFile(path, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	digest, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	r := create("a")
	r.File = "../../examples/pilot.yaml"
	p, err := profile.Load(r.File, "")
	if err != nil {
		t.Fatal(err)
	}
	zero := 0
	e.Policy = Policy{Version: 1, Profiles: map[string]string{p.Name: p.Digest}, Providers: map[string]Driver{"anthropic": {Path: path, SHA: digest, Cost: &zero, Limit: 1, Mode: "automatic", Supports: []string{"t3", "tool:git"}}}}
	submit(t, e, r, "completed")
	data, err := os.ReadFile(filepath.Join(root, "calls"))
	if err != nil {
		t.Fatal(err)
	}
	ids := map[string]bool{}
	for _, s := range strings.Fields(string(data)) {
		ids[string(s)] = true
	}
	if len(ids) != 4 {
		t.Fatal("non-unique step ids", string(data))
	}
	if err := os.WriteFile(path, []byte("exit 0"), 0700); err != nil {
		t.Fatal(err)
	}
	r.Name = "b"
	r.ID = "untrusted"
	if submit(t, e, r, "blocked").Reason != "adapter_not_approved" {
		t.Fatal("replaced driver")
	}
}
func TestStrictAndTrust(t *testing.T) {
	for _, bad := range []string{`{"version":1,"Version":1}`, `{"version":1,"private":"x"}`, `{"version":1}{}`} {
		if strict([]byte(bad), &Reply{}) == nil {
			t.Fatal(bad)
		}
	}
	e := lab(t)
	e.Simulated = false
	e.Policy = Policy{}
	if p, err := e.Preview(create("one")); err != nil || p.CostKnown || !slices.Contains(p.Obstacles, "integration_proof_required") {
		t.Fatal(p, err)
	}
	s := state(t, e)
	for _, name := range []string{"a", "b"} {
		s.Machines[name] = &Machine{Endpoint: Endpoint{Name: name, Generation: 1, EnvironmentID: name}, Profile: profile.Profile{Peers: "same", Scope: "full-access"}, Phase: "ready"}
	}
	e.Policy.Trusted = map[string]string{"a": "1:a", "b": "2:b"}
	if len(e.desired(s)) != 0 {
		t.Fatal("wrong generation authorized")
	}
	e.Policy.Trusted["b"] = "1:b"
	if len(e.desired(s)) != 2 {
		t.Fatal("expected duplex")
	}
	for _, edge := range e.desired(s) {
		b, _ := wire(edgeCall(&Operation{}, "verify", edge))
		var fields map[string]any
		if json.Unmarshal(b, &fields) != nil || len(fields) != 6 {
			t.Fatal(string(b))
		}
	}
}

func TestArchiveDoesNotReleaseReservation(t *testing.T) {
	for _, trial := range []struct{ provider, status, reason string }{
		{"anthropic", "ok", "archived"}, {"anthropic", "blocked", "archive_manual"},
		{"openai", "ok", "archived"}, {"openai", "blocked", "archive_manual"},
	} {
		t.Run(trial.provider+"/"+trial.reason, func(t *testing.T) {
			e := lab(t)
			r := create("trial")
			r.Provider = trial.provider
			submit(t, e, r, "completed")
			m := state(t, e).Machines[r.Name]
			e.Invoke = func(_ context.Context, c Call) Reply {
				if c.Action != "destroy" {
					t.Fatal(c)
				}
				return Reply{Version: 1, Status: trial.status, Reason: trial.reason, ExternalID: c.ExternalID}
			}
			o := submit(t, e, Request{ID: "archive", Action: "destroy", Name: m.Name, Generation: 1}, "blocked")
			if o.Stage != "cleanup_pending" || state(t, e).Machines[m.Name] == nil {
				t.Fatal(o)
			}
			if _, err := e.ConfirmRelease(o.ID, m.ExternalID, 2); !errors.Is(err, ErrConflict) {
				t.Fatal(err)
			}
			if _, err := e.ConfirmRelease(o.ID, "other", 1); !errors.Is(err, ErrConflict) {
				t.Fatal(err)
			}
			if end, err := e.ConfirmRelease(o.ID, m.ExternalID, 1); err != nil || end.Reason != "operator_confirmed_release" {
				t.Fatal(end, err)
			}
			if state(t, e).Machines[m.Name] != nil {
				t.Fatal("not released")
			}
		})
	}
}

func TestConcurrentRequestsDoNotDoubleBook(t *testing.T) {
	e := lab(t)
	d := e.Policy.Providers["anthropic"]
	d.Limit = 1
	e.Policy.Providers["anthropic"] = d
	started := make(chan struct{})
	release := make(chan struct{})
	done := make(chan error, 1)
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "create" {
			close(started)
			<-release
		}
		return e.simulate(c)
	}
	go func() { _, err := e.Submit(ctx, create("one"), false); done <- err }()
	select {
	case <-started:
	case err := <-done:
		t.Fatalf("first: %v", err)
	case <-time.After(5 * time.Second):
		t.Fatal("no intent")
	}
	o, err := e.Submit(ctx, create("two"), false)
	close(release)
	if first := <-done; first != nil || err != nil || o.Status != "queued" {
		t.Fatal(first, err, o)
	}
	if err = e.Tick(ctx, "owner"); err != nil {
		t.Fatal(err)
	}
	if s := state(t, e); len(s.Machines) != 1 || s.Operations[o.ID].Reason != "capacity" {
		t.Fatal(s)
	}
}

func TestOnlyVerifyIsRepeated(t *testing.T) {
	e := lab(t)
	r := create("single")
	r.File = "../../examples/pilot.yaml"
	submit(t, e, r, "completed")
	var actions []string
	e.Invoke = func(_ context.Context, c Call) Reply {
		actions = append(actions, c.Action)
		return e.simulate(c)
	}
	check := Request{Action: "verify", ID: "check", Name: r.Name}
	if _, err := e.Preview(check); !errors.Is(err, ErrInput) {
		t.Fatal(err)
	}
	check.Generation = 1
	submit(t, e, check, "completed")
	if !slices.Equal(actions, []string{"verify"}) || state(t, e).Machines[r.Name].Phase != "ready" {
		t.Fatal(actions)
	}
}

func TestArchiveReconciliationNeverRepeatsDestroy(t *testing.T) {
	for _, provider := range []string{"anthropic", "openai"} {
		t.Run(provider, func(t *testing.T) {
			e := lab(t)
			r := create("single")
			r.Provider = provider
			submit(t, e, r, "completed")
			var actions []string
			e.Invoke = func(_ context.Context, c Call) Reply {
				actions = append(actions, c.Action)
				if len(actions) == 1 {
					return problem("uncertain", "archive_unconfirmed")
				}
				reply := Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: c.ExternalID}
				if provider == "anthropic" {
					reply.Status, reply.Reason = "blocked", "archive_manual"
				}
				if len(actions) == 2 {
					reply.ExternalID = "wrong"
				}
				return reply
			}
			o := submit(t, e, Request{Action: "destroy", Name: r.Name, ID: "stop", Generation: 1}, "uncertain")
			if x, err := e.Resume(ctx, o.ID); err != nil || x.Status != "uncertain" {
				t.Fatal(x, err)
			}
			if x, err := e.Resume(ctx, o.ID); err != nil || x.Stage != "cleanup_pending" {
				t.Fatal(x, err)
			}
			if !slices.Equal(actions, []string{"destroy", "check_archive", "check_archive"}) || state(t, e).Machines[r.Name].Phase != "cleanup_pending" {
				t.Fatal(actions)
			}
		})
	}
}

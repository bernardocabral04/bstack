package control

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"fleet/internal/profile"
)

func TestJobReservations(t *testing.T) {
	e := lab(t)
	submit(t, e, create("alpha"), "completed")
	submit(t, e, create("beta"), "completed")
	first, err := e.RunJob(ctx, "compute", "default", "", "first", []string{"echo", "private-argument"})
	if err != nil || first.Name != "alpha" || first.Status != "running" {
		t.Fatal(first, err)
	}
	second, err := e.RunJob(ctx, "thread", "default", "", "second", []string{"private-prompt"})
	if err != nil || second.Name != "beta" || second.ThreadID == "" {
		t.Fatal(second, err)
	}
	if _, err = e.RunJob(ctx, "thread", "default", "", "third", []string{"x"}); err != ErrBusy {
		t.Fatal(err)
	}
	if _, err = e.RunJob(ctx, "compute", "default", "", "first", []string{"different"}); err != ErrConflict {
		t.Fatal(err)
	}
	s := state(t, e)
	raw, _ := json.Marshal(s)
	if strings.Contains(string(raw), "private-") || s.Version != 3 {
		t.Fatal("payload retained or wrong version")
	}
	submit(t, e, Request{ID: "retire", Action: "destroy", Name: "alpha", Generation: 1}, "queued")
	if v, err := e.QueryJob(ctx, "logs", "first"); err != nil || v.Logs != "simulated" || !state(t, e).busy("alpha") {
		t.Fatal(v, err)
	}
	if v, err := e.RunJob(ctx, "compute", "default", "", "first", []string{"echo", "private-argument"}); err != nil || v.Status != "succeeded" {
		t.Fatal(v, err)
	}
	now := e.now().Add(2 * time.Minute)
	e.Now = func() time.Time { return now }
	if err = e.Tick(ctx, "tick"); err != nil {
		t.Fatal(err)
	}
	s = state(t, e)
	if s.Machines["alpha"] != nil || s.busy("beta") || s.Jobs["second"].Status != "succeeded" {
		t.Fatal(s.Jobs)
	}
	now = now.Add(6 * time.Minute)
	if _, err = e.RunJob(ctx, "thread", "default", "", "stale", []string{"x"}); err != ErrBusy {
		t.Fatal(err)
	}
}
func TestJobConcurrent(t *testing.T) {
	e := lab(t)
	submit(t, e, create("alpha"), "completed")
	ch := make(chan error, 2)
	for _, mode := range []string{"compute", "thread"} {
		go func() { _, err := e.RunJob(ctx, mode, "default", "alpha", mode, []string{"x"}); ch <- err }()
	}
	a, b := <-ch, <-ch
	if !(a == nil && errors.Is(b, ErrBusy) || b == nil && errors.Is(a, ErrBusy)) || len(state(t, e).Jobs) != 1 {
		t.Fatal(a, b)
	}
}
func TestJobLostReceiptReplica(t *testing.T) {
	a, b, dir := replicated(t)
	seed(t, a)
	path := filepath.Join(dir, "runner")
	if err := os.WriteFile(path, []byte(`#!/usr/bin/env python3
import sys,json
q=json.load(sys.stdin)
act=q.pop('action')
q.pop('argv',None)
with open('actions','a') as f: f.write(act+'\n')
if act=='submit': sys.exit(7)
if act=='status': q['bootId']='wrong'
print(json.dumps(dict(q,status='succeeded',exitCode=0)))
`), 0700); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(path)
	if err != nil {
		t.Fatal(err)
	}
	a.Policy.Workloads = Workloads{Compute: Driver{Mode: "automatic", Path: path, SHA: sha, Limit: 1}, Targets: map[string]WorkTarget{"alpha": {1, "env", "ext", "boot", []string{"compute"}}}}
	p := profile.Profile{Name: "default", Digest: "digest"}
	a.Policy.Profiles = map[string]string{"default": p.Digest}
	if err = a.update(func(s *State) error {
		s.Generations["alpha"] = 1
		s.Machines["alpha"] = &Machine{Endpoint: Endpoint{Name: "alpha", Generation: 1, ExternalID: "ext", EnvironmentID: "env"}, BootID: "boot", Phase: "ready", Profile: p, Observed: a.now()}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 2; i++ {
		v, err := a.RunJob(ctx, "compute", "default", "alpha", "once", []string{"echo", "x"})
		if err != nil || v.Status != "uncertain" {
			t.Fatal(v, err)
		}
	}
	if v := state(t, b); !v.busy("alpha") || v.Version != 4 {
		t.Fatal(v.Jobs)
	}
	calls, err := os.ReadFile(filepath.Join(dir, "actions"))
	if err != nil || string(calls) != "submit\nstatus\n" {
		t.Fatal(string(calls), err)
	}
}
func TestAutomaticRenewal(t *testing.T) {
	e := lab(t)
	submit(t, e, create("alpha"), "completed")
	submit(t, e, create("beta"), "completed")
	now := e.now().Add(56 * time.Minute)
	e.Now = func() time.Time { return now }
	count := 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "renew" {
			count++
		}
		return e.simulate(c)
	}
	if len(e.Mesh(state(t, e))["renew"].([]string)) != 2 {
		t.Fatal("missing renewals")
	}
	if err := e.Tick(ctx, "owner"); err != nil {
		t.Fatal(err)
	}
	if count != 2 || len(e.Mesh(state(t, e))["renew"].([]string)) != 0 {
		t.Fatal(count)
	}
}
func TestIntegrationBootBinding(t *testing.T) {
	e := lab(t)
	e.Invoke = func(_ context.Context, c Call) Reply {
		r := e.simulate(c)
		if c.Action == "integrations" {
			if c.BootID == "" || c.BootID != r.BootID {
				t.Fatal("missing boot")
			}
			r.BootID = "wrong"
		}
		return r
	}
	o := submit(t, e, create("alpha"), "uncertain")
	if o.Reason != "identity_mismatch" || state(t, e).Machines["alpha"].Phase != "quarantined" {
		t.Fatal(o)
	}
}

func TestGrantLimitsRenewal(t *testing.T) {
	e := lab(t)
	submit(t, e, create("alpha"), "completed")
	submit(t, e, create("beta"), "completed")
	now := e.now().Add(56 * time.Minute)
	e.Now = func() time.Time { return now }
	var renew, revoke int
	e.Invoke = func(_ context.Context, c Call) Reply {
		switch c.Action {
		case "renew":
			renew++
			if c.Source.Name == "alpha" {
				return problem("blocked", "grant_limits_renewal")
			}
		case "revoke":
			revoke++
			if c.Source.Name != "alpha" {
				t.Fatal("wrong direction")
			}
		case "link":
			t.Fatal("replaced a grant without permission")
		}
		return e.simulate(c)
	}
	for i := 0; i < 2; i++ {
		if err := e.Tick(ctx, "owner"); err != nil {
			t.Fatal(err)
		}
	}
	if renew != 2 || revoke != 0 || len(state(t, e).Links) != 2 {
		t.Fatal(renew, revoke)
	}
	now = now.Add(3 * time.Minute)
	if err := e.Tick(ctx, "owner"); err != nil {
		t.Fatal(err)
	}
	if renew != 2 || revoke != 1 || len(state(t, e).Links) != 1 {
		t.Fatal(renew, revoke)
	}
}

func TestJobProvision(t *testing.T) {
	e := lab(t)
	calls := 0
	e.Invoke = func(_ context.Context, c Call) Reply {
		if c.Action == "create" {
			calls++
		}
		return e.simulate(c)
	}
	for i := 0; i < 2; i++ {
		v, err := e.ProvisionJob(ctx, "compute", "default", "", "dedicated", "auto", "", []string{"true"})
		if err != nil || v.(JobReply).Status != []string{"running", "succeeded"}[i] {
			t.Fatal(v, err)
		}
	}
	if calls != 1 {
		t.Fatal(calls)
	}
	if _, err := e.ProvisionJob(ctx, "compute", "default", "", "dedicated", "auto", "", []string{"false"}); err != ErrConflict {
		t.Fatal(err)
	}
	if _, err := e.ProvisionJob(ctx, "thread", "default", "", "bad", "auto", "", nil); err != ErrInput || calls != 1 {
		t.Fatal(err, calls)
	}
}

func TestWorkloadGrants(t *testing.T) {
	w := Workloads{Targets: map[string]WorkTarget{"sample": {1, "env", "ext", "boot", []string{"compute", "thread"}}}}
	if !w.valid() {
		t.Fatal("valid target")
	}
	for _, bad := range []WorkTarget{{0, "env", "ext", "boot", []string{"thread"}}, {1, "env", "ext", "", []string{"thread"}}, {1, "env", "ext", "boot", []string{"admin"}}, {1, "env", "ext", "boot", []string{"thread", "thread"}}} {
		w.Targets["sample"] = bad
		if w.valid() {
			t.Fatal(bad)
		}
	}
}

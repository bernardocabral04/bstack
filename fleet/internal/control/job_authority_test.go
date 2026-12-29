package control

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"fleet/internal/profile"
)

func authorityFixture(t *testing.T) (*Engine, string) {
	t.Helper()
	e := lab(t)
	e.Simulated = false
	root := filepath.Dir(filepath.Dir(e.Path))
	t.Setenv("HOME", root)
	gate, err := filepath.Abs("../../adapters/authority/fleet-authority")
	if err != nil {
		t.Fatal(err)
	}
	if err = exec.Command(gate, "init").Run(); err != nil {
		t.Fatal(err)
	}
	pin, err := AdapterDigest(gate)
	if err != nil {
		t.Fatal(err)
	}
	driver := filepath.Join(root, "worker")
	if err = os.WriteFile(driver, []byte(`#!/usr/bin/env python3
import json,pathlib,sys
q=json.load(sys.stdin)
act=q.pop("action")
with open("calls","a") as f: f.write(act+"\n")
if act=="submit":
    assert q.pop("argv")==["private-argument"]
    pathlib.Path("receipt").write_text(q["receiptId"])
    sys.exit(5)
assert q["receiptId"]==pathlib.Path("receipt").read_text()
print(json.dumps(dict(q,status="succeeded",exitCode=0)))
`), 0700); err != nil {
		t.Fatal(err)
	}
	sha, err := AdapterDigest(driver)
	if err != nil {
		t.Fatal(err)
	}
	e.Policy.Workloads = Workloads{Authority: &Authority{Path: gate, SHA: pin}, Compute: Driver{Path: driver, SHA: sha, Mode: "automatic", Limit: 1, Supports: []string{"receipt-v1"}}, Targets: map[string]WorkTarget{"alpha": {1, "env", "ext", "boot", []string{"compute"}}}}
	e.Policy.Profiles = map[string]string{"default": "digest"}
	if err = e.update(func(s *State) error {
		s.Generations["alpha"] = 1
		s.Machines["alpha"] = &Machine{Endpoint: Endpoint{Name: "alpha", Generation: 1, EnvironmentID: "env", ExternalID: "ext"}, BootID: "boot", Phase: "ready", Profile: profile.Profile{Name: "default", Digest: "digest"}, Observed: e.now()}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	return e, root
}

func TestJobAuthorityRecovery(t *testing.T) {
	e, root := authorityFixture(t)
	run := func() JobReply {
		r, err := e.RunJob(ctx, "compute", "default", "alpha", "first", []string{"private-argument"})
		if err != nil {
			t.Fatal(err)
		}
		return r
	}
	r := run()
	s := state(t, e)
	if r.Status != "uncertain" || s.Version != 7 || s.Jobs[r.ID].Authority == "" {
		t.Fatal(r, s.Version)
	}
	a := e.Policy.Workloads.Authority
	e.Policy.Workloads.Authority = nil
	if r2 := run(); r2.Reason != "authority_unconfirmed" || r2.JobIdentity != r.JobIdentity {
		t.Fatal(r2)
	}
	e.Policy.Workloads.Authority = a
	if r2, err := e.QueryJob(ctx, "reconcile", r.ID); err != nil || r2.Status != "succeeded" || r2.JobIdentity != r.JobIdentity {
		t.Fatal(r2, err)
	}
	if run().Status != "succeeded" {
		t.Fatal("terminal receipt lost")
	}
	got, err := os.ReadFile(filepath.Join(root, "calls"))
	if err != nil || string(got) != "submit\nstatus\n" {
		t.Fatal(string(got), err)
	}
	b, err := os.ReadFile(filepath.Join(root, ".local/state/fleet/authority/tickets.sqlite"))
	if err != nil || strings.Contains(string(b), "private-argument") || strings.Contains(string(b), r.ReceiptID) {
		t.Fatal("unexpected data at authority", err)
	}
}

func TestJobAuthorityLostStore(t *testing.T) {
	e, root := authorityFixture(t)
	path := filepath.Join(root, ".local/state/fleet/authority/tickets.sqlite")
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	r, err := e.RunJob(ctx, "compute", "default", "alpha", "first", []string{"private-argument"})
	if err != nil || r.Reason != "authority_unconfirmed" {
		t.Fatal(r, err)
	}
	if _, err = os.Stat(path); !os.IsNotExist(err) {
		t.Fatal("missing store was recreated")
	}
	if _, err = os.Stat(filepath.Join(root, "calls")); !os.IsNotExist(err) {
		t.Fatal("dispatched without authority")
	}
}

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

const provisionYAML = `version: 1
defaultProfile: wired
profiles:
  wired:
    tools:
      git: required
    agents:
      claude: required
    agentHome:
      sync: true
      revision: approved
    network:
      transport: tailscale
    t3:
      server: required
      desktop: required
    integrations:
      cpa: work
  plain:
    tools:
      git: required
    t3:
      server: optional
  task-cpa:
    agents:
      claude: required
    t3:
      server: optional
    integrations:
      cpa: work
`

// provisionWorld answers like the three adapters. Replies can be overridden
// per stage; every call is recorded with its wire form.
type provisionWorld struct {
	t       *testing.T
	calls   []Call
	wires   map[string]map[string]any
	replies map[string]Reply
	created int
}

func (w *provisionWorld) invoke(_ context.Context, c Call) Reply {
	w.calls = append(w.calls, c)
	raw, err := wire(c)
	if err != nil {
		w.t.Fatal(err)
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		w.t.Fatal(err)
	}
	w.wires[c.Action] = doc
	if r, ok := w.replies[c.Action]; ok {
		return r
	}
	ok := Reply{Version: 1, Status: "ok"}
	ext, env, boot := "ant-"+strings.Repeat("a", 32), "env-"+c.Name, "11111111-2222-4333-8444-555555555555"
	switch c.Action {
	case stagePreflight, stageIntegrationsPreflight:
		ok.Reason = "preflight_ready"
	case "create":
		w.created++
		ok.Reason, ok.ExternalID, ok.BootID = "created", ext, boot
	case "lookup":
		ok.Reason, ok.ExternalID, ok.BootID = "known", ext, boot
	case "bootstrap":
		ok.Reason, ok.ExternalID, ok.EnvironmentID = "bootstrapped", ext, env
	case "verify":
		ok.Reason, ok.ExternalID, ok.EnvironmentID, ok.Verified = "verified", ext, env, true
	case "integrations":
		ok.Reason, ok.ExternalID, ok.EnvironmentID, ok.BootID, ok.Verified = "verified", ext, env, boot, true
	default:
		w.t.Fatalf("unexpected %s", c.Action)
	}
	return ok
}

func (w *provisionWorld) actions() []string {
	out := []string{}
	for _, c := range w.calls {
		out = append(out, c.Action)
	}
	return out
}

func provisionLab(t *testing.T) (*Engine, *provisionWorld, string) {
	t.Helper()
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(root, "fleet.yaml")
	if err := os.WriteFile(file, []byte(provisionYAML), 0600); err != nil {
		t.Fatal(err)
	}
	bin := filepath.Join(root, "driver")
	if err := os.WriteFile(bin, []byte("#!/bin/sh\nexit 3\n"), 0700); err != nil {
		t.Fatal(err)
	}
	sum, err := AdapterDigest(bin)
	if err != nil {
		t.Fatal(err)
	}
	zero, one := 0, 1
	driver := func(cost *int, supports ...string) Driver {
		return Driver{Path: bin, SHA: sum, Mode: "automatic", Limit: 2, Cost: cost, OS: "linux", Supports: supports}
	}
	profiles := map[string]string{}
	for _, name := range []string{"wired", "plain", "task-cpa"} {
		p, err := profile.Load(file, name)
		if err != nil {
			t.Fatal(err)
		}
		profiles[name] = p.Digest
	}
	w := &provisionWorld{t: t, wires: map[string]map[string]any{}, replies: map[string]Reply{}}
	e := &Engine{
		Path: filepath.Join(root, "state", "fleet.sqlite"),
		Now:  func() time.Time { return time.Unix(1700000000, 0) },
		Policy: Policy{
			Version: 1, Revision: strings.Repeat("a", 40), Budget: 10, Profiles: profiles,
			Providers: map[string]Driver{
				"anthropic": driver(&one, "tool:git", "agent:claude", "t3"),
				"openai":    driver(&zero, "tool:git", "agent:claude", "t3"),
			},
			Integrations: driver(&zero, "agentHome", "transport:tailscale", "cpa:work", "desktop"),
			Hosts:        map[string]Host{}, Trusted: map[string]string{},
		},
		Invoke: w.invoke,
	}
	return e, w, file
}

func createRequest(file, provider, prof string) Request {
	return Request{ID: "prov-1", Action: "create", Provider: provider, Name: "vm-1", Profile: prof, File: file}
}

func TestProvisionLiveProofRefreshesOnlyTheSameBoot(t *testing.T) {
	e, w, file := provisionLab(t)
	w.replies["integrations"] = problem("blocked", "probe_incomplete")
	r := createRequest(file, "anthropic", "wired")
	submit(t, e, r, "blocked")
	start := e.Now()
	now := start.Add(25 * time.Minute)
	e.Now = func() time.Time { return now }
	if _, err := e.Resume(ctx, r.ID); err != nil {
		t.Fatal(err)
	}
	if m := state(t, e).Machines[r.Name]; !m.Observed.Equal(start) {
		t.Fatal("refusal refreshed observation", m)
	}
	delete(w.replies, "integrations")
	if op, err := e.Resume(ctx, r.ID); err != nil || op.Status != "completed" {
		t.Fatal(op, err)
	}
	s := state(t, e)
	m := s.Machines[r.Name]
	if !m.Observed.Equal(now) || !s.jobEligible(m, "wired", now) || s.jobEligible(m, "wired", now.Add(301*time.Second)) {
		t.Fatal("live verification must start a fresh, bounded window", m)
	}
}

func TestProvisionChecksBothSidesBeforeCreating(t *testing.T) {
	e, w, file := provisionLab(t)
	r := createRequest(file, "anthropic", "wired")
	preview, err := e.ProvisionPreview(r)
	if err != nil || !slices.Equal(preview.Steps, []string{stagePreflight, stageIntegrationsPreflight, "create", "bootstrap", "verify", "integrations", "mesh"}) || len(preview.Obstacles) != 0 {
		t.Fatal(preview, err)
	}
	if _, err := os.Stat(filepath.Dir(e.Path)); !os.IsNotExist(err) {
		t.Fatal("preview wrote state")
	}
	o := submit(t, e, r, "completed")
	want := []string{stagePreflight, stageIntegrationsPreflight, "create", "bootstrap", "verify", "integrations"}
	if !slices.Equal(w.actions(), want) || !slices.Equal(o.Steps, preview.Steps) {
		t.Fatal(w.actions(), o.Steps)
	}
	// The provider sees its stripped profile; the verifier sees everything and no identity.
	pre := w.wires[stageIntegrationsPreflight]
	prof := pre["profile"].(map[string]any)
	if pre["action"] != "preflight" || prof["cpa"] != "work" || prof["desktop"] != "required" || pre["externalId"] != "" || pre["bootId"] != nil {
		t.Fatal(pre)
	}
	if p := w.wires[stagePreflight]["profile"].(map[string]any); p["cpa"] != "" || p["transport"] != "" || p["desktop"] != "" || p["agentHomeSync"] != false {
		t.Fatal(p)
	}
	if m := state(t, e).Machines["vm-1"]; m == nil || m.Phase != "ready" || m.BootID == "" {
		t.Fatal(m)
	}
	// Replay is status-only. Another content under the same ID is refused.
	submit(t, e, r, "completed")
	if len(w.calls) != len(want) {
		t.Fatal(w.actions())
	}
	r.Profile = "plain"
	if _, err := e.Submit(ctx, r, false); !errors.Is(err, ErrConflict) {
		t.Fatal(err)
	}
}

func TestProvisionRefusalReleasesReservation(t *testing.T) {
	for _, tc := range []struct {
		stage, status, reason, want string
		reply                       Reply
	}{
		{stage: stageIntegrationsPreflight, status: "blocked", reason: "cpa_pool_unapproved", reply: problem("blocked", "cpa_pool_unapproved")},
		{stage: stageIntegrationsPreflight, status: "blocked", reason: "desktop_pairing_unavailable", reply: problem("blocked", "desktop_pairing_unavailable")},
		{stage: stagePreflight, status: "blocked", reason: "chrome_unavailable", reply: problem("blocked", "chrome_unavailable")},
		{stage: stagePreflight, status: "blocked", reason: "preflight_inconclusive", reply: problem("uncertain", "invalid_receipt")},
		{stage: stagePreflight, status: "blocked", reason: "preflight_inconclusive", reply: Reply{Version: 1, Status: "ok", ExternalID: "ant-x"}},
		{stage: stageIntegrationsPreflight, status: "blocked", reason: "preflight_inconclusive", reply: Reply{Version: 7, Status: "ok"}},
	} {
		t.Run(tc.reason, func(t *testing.T) {
			e, w, file := provisionLab(t)
			w.replies[tc.stage] = tc.reply
			r := createRequest(file, "anthropic", "wired")
			o := submit(t, e, r, tc.status)
			if o.Reason != tc.reason || slices.Contains(w.actions(), "create") || o.Pending != nil {
				t.Fatal(o, w.actions())
			}
			who := "provider:"
			if tc.stage == stageIntegrationsPreflight {
				who = "integrations:"
			}
			if !slices.Contains(o.Obstacles, who+tc.reason) {
				t.Fatal(o.Obstacles)
			}
			s := state(t, e)
			if len(s.Machines) != 0 || s.Generations["vm-1"] != 0 {
				t.Fatal(s.Machines, s.Generations)
			}
			// Once the operator fixes the policy, the same request repeats the same
			// check under the same ID and creates exactly once.
			ids := map[string]string{}
			for _, c := range w.calls {
				ids[c.Action] = c.ID
			}
			delete(w.replies, tc.stage)
			resumed, err := e.Resume(ctx, r.ID)
			if err != nil || resumed.Status != "completed" || w.created != 1 {
				t.Fatal(resumed, err, w.actions())
			}
			for _, c := range w.calls {
				if id, ok := ids[c.Action]; ok && id != c.ID {
					t.Fatal("request ID changed", c.Action)
				}
			}
		})
	}
}

func TestProvisionCancelAfterPreflightOnly(t *testing.T) {
	e, w, file := provisionLab(t)
	w.replies[stageIntegrationsPreflight] = problem("blocked", "transport_unapproved")
	r := createRequest(file, "anthropic", "wired")
	if o := submit(t, e, r, "blocked"); o.Index != 1 {
		t.Fatal(o.Index)
	}
	o, err := e.Cancel(r.ID)
	if err != nil || o.Status != "cancelled" {
		t.Fatal(o, err)
	}
	// A different request may now use the name; the generation was never spent.
	delete(w.replies, stageIntegrationsPreflight)
	r.ID = "prov-2"
	if o := submit(t, e, r, "completed"); o.Generation != 1 {
		t.Fatal(o.Generation)
	}
}

func TestProvisionFailedPreflightIsTerminal(t *testing.T) {
	e, w, file := provisionLab(t)
	w.replies[stagePreflight] = problem("failed", "generation_exists")
	o := submit(t, e, createRequest(file, "anthropic", "wired"), "failed")
	if o.Reason != "generation_exists" || len(state(t, e).Machines) != 0 || len(w.calls) != 1 {
		t.Fatal(o, w.actions())
	}
}

func TestProvisionRespectsTurnScope(t *testing.T) {
	e, w, file := provisionLab(t)
	o := submit(t, e, createRequest(file, "openai", "task-cpa"), "blocked")
	if !slices.Equal(o.Obstacles, []string{"integration_turn_scoped"}) || o.Reason != "integration_turn_scoped" || len(w.calls) != 0 {
		t.Fatal(o, w.actions())
	}
	// A turn-scoped profile still gets its read-only check, without the verifier.
	e2, w2, file2 := provisionLab(t)
	o = submit(t, e2, createRequest(file2, "openai", "plain"), "completed")
	if !slices.Equal(w2.actions(), []string{stagePreflight, "create", "bootstrap", "verify"}) {
		t.Fatal(w2.actions())
	}
	if m := state(t, e2).Machines["vm-1"]; m.Phase != "task_verified" {
		t.Fatal(m.Phase)
	}
	// `auto` prefers the cheaper Codex task but never for a profile it cannot hold.
	e3, w3, file3 := provisionLab(t)
	r := createRequest(file3, "auto", "task-cpa")
	plan, err := e3.ProvisionPreview(r)
	if err != nil || plan.Provider != "anthropic" || !slices.Contains(plan.Excluded["openai"], "integration_turn_scoped") {
		t.Fatal(plan, err)
	}
	o = submit(t, e3, r, "completed")
	if o.Provider != "anthropic" || w3.calls[0].Provider != "anthropic" {
		t.Fatal(o.Provider)
	}
}

func TestProvisionInterruptedPreflightIsRepeated(t *testing.T) {
	o := &Operation{Plan: Plan{Request: Request{Action: "create"}}, Pending: &Call{Action: stageIntegrationsPreflight}}
	if !canInspect(o) {
		t.Fatal("a read-only check must be repeatable")
	}
	e, w, file := provisionLab(t)
	cancelled, cancel := context.WithCancel(ctx)
	w.replies[stagePreflight] = Reply{}
	e.Invoke = func(c context.Context, call Call) Reply {
		if call.Action == stagePreflight && len(w.calls) == 0 {
			w.calls = append(w.calls, call)
			cancel()
			return problem("uncertain", "interrupted")
		}
		return w.invoke(c, call)
	}
	r := createRequest(file, "anthropic", "wired")
	if _, err := e.Submit(cancelled, r, false); err != nil {
		t.Fatal(err)
	}
	delete(w.replies, stagePreflight)
	resumed, err := e.Resume(ctx, r.ID)
	if err != nil || resumed.Status != "completed" || w.created != 1 {
		t.Fatal(resumed, err, w.actions())
	}
}

func TestProvisionSimulationUnchanged(t *testing.T) {
	e := lab(t)
	o := submit(t, e, create("sim"), "completed")
	if slices.ContainsFunc(o.Steps, isPreflight) {
		t.Fatal(o.Steps)
	}
	if r := e.simulate(Call{Version: 1, Action: stagePreflight, ID: "x", Endpoint: &Endpoint{Name: "n", Provider: "anthropic", Generation: 1}}); r.Status != "ok" || r.Verified {
		t.Fatal(r)
	}
}

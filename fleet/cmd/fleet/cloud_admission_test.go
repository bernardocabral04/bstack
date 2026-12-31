package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"maps"
	"slices"
	"strings"
	"testing"

	"fleet/internal/control"
	"fleet/internal/store"
)

// The pool may create machines, but not for this project, and its only target
// is occupied. The doctor and the dry run must both say so in JSON and in text
// without naming the machine, the job or the project.
func TestCloudAdmissionOccupiedProjectCLI(t *testing.T) {
	home := poolHome(t, `{"pools":{"cloud":{"members":[],"strategy":"capacity"}}}`)
	l := newPoolReportLab(t, home)
	command(t, 0, "create", "anthropic", "--simulate", "--name", "segredo-maquina", "--request-id", "seed", "--file", l.file, "--profile", "publico")
	sim, err := control.Home(true)
	if err != nil {
		t.Fatal(err)
	}
	s, err := sim.Read()
	if err != nil {
		t.Fatal(err)
	}
	m := s.Machines["segredo-maquina"]
	receipt := fmt.Sprintf("%x", sha256.Sum256([]byte("receipt")))
	l.private = append(l.private, m.ExternalID, m.EnvironmentID, m.BootID, receipt)
	s.Simulated = false
	s.Jobs = map[string]control.Job{"segredo-trabalho": {Mode: "compute", Profile: "publico", Intent: receipt, Adapter: l.sha, Updated: s.Heartbeat,
		JobReply: control.JobReply{Status: "running", JobIdentity: control.JobIdentity{Version: 1, ID: "segredo-trabalho", Name: m.Name,
			Generation: m.Generation, Environment: m.EnvironmentID, External: m.ExternalID, Boot: m.BootID, ReceiptID: receipt}}}}
	s.Version = 5 // The schema of a job bound to a receipt.
	raw, err := json.Marshal(s)
	if err != nil {
		t.Fatal(err)
	}
	live, err := control.Home(false)
	if err != nil {
		t.Fatal(err)
	}
	if err := store.Update(live.Path, func([]byte) ([]byte, error) { return raw, nil }); err != nil {
		t.Fatal(err)
	}
	l.policy.Providers = map[string]control.Driver{"anthropic": l.driver(0, 2, "tool:git", "t3")}
	l.policy.CloudPool = &control.CloudPool{Profile: "publico", File: l.file, Provision: "anthropic", Targets: []string{m.Name}, Commands: l.commands()}
	l.policy.Workloads = control.Workloads{
		Compute: control.Driver{Path: l.adapter, SHA: l.sha, Mode: "automatic", Limit: 2, Supports: []string{"project-v1", "receipt-v1"}},
		Targets: map[string]control.WorkTarget{m.Name: {Generation: m.Generation, Environment: m.EnvironmentID, External: m.ExternalID, Boot: m.BootID, Modes: []string{"compute"}}},
	}
	l.save()

	const refused = "dedicated_not_approved,ready_capacity_required"
	doctor := func(git string) poolReportReply {
		t.Helper()
		r := l.doctor(0, l.file, "publico")
		r.expect(t, "same",
			poolRouteJSON("git-roundtrip-v1", "git_proof", "dedicated", 1, git, poolDedicatedChecks),
			poolRouteJSON("project-v1", "project_execution", "none", 1, refused, ""),
			poolRouteJSON("command", "command_execution", "none", 2, refused, ""))
		return r
	}
	doctor("").expectText(t, `Pool configurado · relação com o perfil pedido · same
  git-roundtrip-v1 · git_proof · dedicated · comandos 1
    Por confirmar com o fornecedor · availability, identity, isolation, model, price, quota, release
  project-v1 · project_execution · none · comandos 1
    Bloqueios locais · dedicated_not_approved, ready_capacity_required
  command · command_execution · none · comandos 2
    Bloqueios locais · dedicated_not_approved, ready_capacity_required
Esta leitura local não autoriza envios.
`)

	project := l.policy.CloudPool.Commands[1]
	before := l.files()
	ask := func(code int, flags ...string) (string, string) {
		t.Helper()
		var out, stderr bytes.Buffer
		args := append([]string{"run", "--pool", "cloud", "--request-id", "ask"}, flags...)
		if got := run(append(append(args, "--"), project...), &out, &stderr); got != code {
			t.Fatal(got, out.String(), stderr.String())
		}
		l.hidden(out.String())
		l.hidden(stderr.String())
		if !maps.Equal(before, l.files()) {
			t.Fatal("the request changed files or called a program")
		}
		return out.String(), stderr.String()
	}
	out, _ := ask(0, "--dry-run", "--json")
	var plan struct {
		Status string `json:"status"`
		Data   struct {
			Obstacles []string        `json:"obstacles"`
			Reuse     json.RawMessage `json:"reuseExclusions"`
		} `json:"data"`
	}
	if json.Unmarshal([]byte(out), &plan) != nil || plan.Status != "planned" ||
		!slices.Equal(plan.Data.Obstacles, []string{"ready_capacity_required", "dedicated_not_approved"}) ||
		string(plan.Data.Reuse) != `{"candidates":1,"occupied":1,"recommendation":"wait"}` {
		t.Fatal(out)
	}
	text, _ := ask(0, "--dry-run")
	for _, line := range []string{"Bloqueio · ready_capacity_required\n", "Bloqueio · dedicated_not_approved\n",
		"candidatas 1 · ocupadas 1 · em retirada 0 · prova desatualizada 0 · sem autorização 0 · executor cheio 0 · outras 0\n", "Recomendação · wait\n"} {
		if !strings.Contains(text, line) {
			t.Fatalf("missing %q in %s", line, text)
		}
	}
	// The refusal shows no more than the plan did, and starts nothing.
	ask(3, "--json")
	ask(3)

	// With the executor full, the fixed task says so before any creation.
	l.policy.Workloads.Compute.Limit = 1
	l.save()
	doctor("compute_full")
}

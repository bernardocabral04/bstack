package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"fleet/internal/control"
	"fleet/internal/profile"
	"fleet/internal/store"
)

// Everything private in these fixtures contains "segredo", so one search
// covers names, commands, paths and tools.
const poolReportProfiles = `version: 1
defaultProfile: publico
profiles:
  publico:
    tools:
      git: required
    t3:
      server: required
  segredo-lab:
    extends: publico
    tools:
      segredo-tool: required
  turno:
    tools:
      git: required
    t3:
      server: optional
  sem-git:
    tools:
      git: optional
    t3:
      server: optional
`

const (
	poolReuseChecks     = "price,quota,session"
	poolDedicatedChecks = "availability,identity,isolation,model,price,quota,release"
	poolTurnChecks      = "availability,identity,isolation,model,price,quota,release,session"
)

type poolReportLab struct {
	t             *testing.T
	home, file    string
	adapter, sha  string
	policy        control.Policy
	private       []string
	project, tree string
}

type poolReportReply struct {
	result
	data map[string]json.RawMessage
	text string
}

// newPoolReportLab leaves only programs that record being called where the
// adapter and the usual clients would be.
func newPoolReportLab(t *testing.T, home string) *poolReportLab {
	t.Helper()
	l := &poolReportLab{t: t, home: home, file: filepath.Join(home, "segredo.yaml"), adapter: filepath.Join(home, "segredo-adapter"),
		project: strings.Repeat("c", 64), tree: strings.Repeat("d", 40)}
	l.write(l.file, poolReportProfiles, 0600)
	spy := "#!/bin/sh\necho call >> '" + filepath.Join(home, "calls") + "'\nexit 1\n"
	l.write(l.adapter, spy, 0700)
	bin := filepath.Join(home, "bin")
	for _, name := range []string{"ssh", "curl", "uv", "t3", "claude", "codex", "tailscale", "open", "osascript"} {
		l.write(filepath.Join(bin, name), spy, 0700)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	var err error
	if l.sha, err = control.AdapterDigest(l.adapter); err != nil {
		t.Fatal(err)
	}
	l.policy = control.Policy{Version: 1, Profiles: map[string]string{}}
	for _, name := range []string{"publico", "segredo-lab", "turno", "sem-git"} {
		l.policy.Profiles[name] = l.digest(name)
	}
	l.private = []string{"segredo", home, l.sha, l.project, l.tree, l.digest("segredo-lab")}
	return l
}

func (l *poolReportLab) write(path, body string, mode os.FileMode) {
	l.t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		l.t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), mode); err != nil {
		l.t.Fatal(err)
	}
}

func (l *poolReportLab) digest(name string) string {
	l.t.Helper()
	p, err := profile.Load(l.file, name)
	if err != nil {
		l.t.Fatal(err)
	}
	return p.Digest
}

func (l *poolReportLab) save() {
	l.t.Helper()
	raw, err := json.Marshal(l.policy)
	if err != nil {
		l.t.Fatal(err)
	}
	l.write(filepath.Join(l.home, ".config/fleet/policy.json"), string(raw), 0600)
}

func (l *poolReportLab) driver(cost, limit int, supports ...string) control.Driver {
	return control.Driver{Path: l.adapter, SHA: l.sha, Mode: "automatic", Limit: limit, Cost: &cost, Supports: supports}
}

// commands covers a fixed task, a pinned project and two arbitrary commands.
func (l *poolReportLab) commands(more ...[]string) [][]string {
	return append(append([][]string{{"git-roundtrip-v1"}}, more...),
		[]string{"project-v1", "segredo-projeto", "sha256:" + l.project, "segredo-teste"},
		[]string{"sh", "-c", "segredo um"}, []string{"sh", "-c", "segredo dois"})
}

// files describes the whole home: a write, a lock left behind or a call to an
// adapter all change it.
func (l *poolReportLab) files() map[string]string {
	l.t.Helper()
	out := map[string]string{}
	err := filepath.WalkDir(l.home, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		info, err := d.Info()
		if err != nil {
			return err
		}
		out[path] = info.Mode().String()
		if info.Mode().IsRegular() {
			body, err := os.ReadFile(path)
			if err != nil {
				return err
			}
			out[path] += fmt.Sprintf(" %x", sha256.Sum256(body))
		}
		return nil
	})
	if err != nil {
		l.t.Fatal(err)
	}
	return out
}

func (l *poolReportLab) hidden(output string) {
	l.t.Helper()
	for _, v := range l.private {
		if v == "" || strings.Contains(output, v) {
			l.t.Fatalf("private value %q in %s", v, output)
		}
	}
}

// doctor asks in both formats and checks what holds for every answer: the exit
// code follows only the automatic creation, nothing private is shown and
// nothing in the home changes.
func (l *poolReportLab) doctor(code int, file, name string, more ...string) poolReportReply {
	l.t.Helper()
	before := l.files()
	args := append([]string{"doctor", "cloud", "--file", file, "--profile", name}, more...)
	var raw, text, stderr bytes.Buffer
	if got := run(args, &text, &stderr); got != code || stderr.Len() != 0 {
		l.t.Fatal(got, text.String(), stderr.String())
	}
	if got := run(append(args, "--json"), &raw, &stderr); got != code || stderr.Len() != 0 {
		l.t.Fatal(got, raw.String(), stderr.String())
	}
	if !maps.Equal(before, l.files()) {
		l.t.Fatal("the diagnostic changed files or called a program")
	}
	l.hidden(text.String())
	l.hidden(raw.String())
	r := poolReportReply{text: text.String()}
	var body struct {
		Data map[string]json.RawMessage `json:"data"`
	}
	if json.Unmarshal(raw.Bytes(), &r.result) != nil || json.Unmarshal(raw.Bytes(), &body) != nil {
		l.t.Fatal(raw.String())
	}
	r.data = body.Data
	source, status, reasons := "fleet", "planned", 0
	if slices.Contains(more, "--simulate") {
		source = "simulation"
	}
	if code == 3 {
		status, reasons = "blocked", 1
	}
	if r.Version != 1 || r.Command != "doctor cloud" || r.Source != source || r.Status != status || r.Next != "" || len(r.Reasons) != reasons ||
		reasons == 1 && (r.Reasons[0].Code != "no_eligible_provider" || r.Reasons[0].Machine != "") ||
		strings.Contains(r.text, "Sem fornecedor elegível para create auto\n") != (code == 3) {
		l.t.Fatal(raw.String(), r.text)
	}
	return r
}

func (r poolReportReply) expect(t *testing.T, relation string, routes ...string) {
	t.Helper()
	want := `{"profileRelation":"` + relation + `","routes":[` + strings.Join(routes, ",") + `]}`
	if got := string(r.data["cloudPool"]); got != want {
		t.Fatalf("got  %s\nwant %s", got, want)
	}
}

func (r poolReportReply) expectText(t *testing.T, want string) {
	t.Helper()
	_, got, _ := strings.Cut(r.text, " vagas para comandos aprovados\n")
	if got != want {
		t.Fatalf("got\n%s\nwant\n%s", got, want)
	}
}

// poolRouteJSON is one route of the JSON contract, with every field present.
func poolRouteJSON(task, effect, path string, commands int, obstacles, unconfirmed string) string {
	list := func(v string) string {
		if v == "" {
			return "[]"
		}
		return `["` + strings.ReplaceAll(v, ",", `","`) + `"]`
	}
	return fmt.Sprintf(`{"task":%q,"effect":%q,"path":%q,"commands":%d,"localObstacles":%s,"providerUnconfirmed":%s}`,
		task, effect, path, commands, list(obstacles), list(unconfirmed))
}

func TestCloudPoolReportAbsentCLI(t *testing.T) {
	home, _ := standaloneHome(t)
	l := newPoolReportLab(t, home)
	want := `Perfil publico · política local · sem contacto com a cloud
Orçamento 0 · reservado 0 (cêntimos)
anthropic · session · unconfigured · 0/0 · custo desconhecido
  Bloqueios · adapter_not_approved, cost_unknown, profile_not_approved, unsupported:t3, unsupported:tool:git
openai · turn · unconfigured · 0/0 · custo desconhecido
  Bloqueios · adapter_not_approved, cost_unknown, profile_not_approved, server_turn_scoped, unsupported:t3, unsupported:tool:git
Sem fornecedor elegível para create auto
Reutilização · not_configured · 0 máquinas prontas · 0 vagas para comandos aprovados
`
	keys := []string{"budgetCents", "digest", "profile", "providers", "reservedCents", "reuse"}
	check := func(r poolReportReply, want ...string) {
		t.Helper()
		if got := slices.Sorted(maps.Keys(r.data)); !slices.Equal(got, want) {
			t.Fatal(got)
		}
		r.expectText(t, "")
	}
	r := l.doctor(3, l.file, "publico")
	check(r, keys...)
	if r.text != want {
		t.Fatal(r.text)
	}

	// A policy without the section behaves the same.
	l.policy.Budget = 5
	l.policy.Providers = map[string]control.Driver{"anthropic": l.driver(5, 1, "tool:git", "t3")}
	l.save()
	check(l.doctor(0, l.file, "publico"), "budgetCents", "digest", "profile", "providers", "reservedCents", "reuse", "selected")

	// Simulation never reads the private pool.
	l.policy.CloudPool = &control.CloudPool{Profile: "segredo-lab", File: l.file, Provision: "anthropic", Commands: [][]string{{"git-roundtrip-v1"}}}
	l.save()
	r = l.doctor(0, l.file, "publico", "--simulate")
	check(r, "budgetCents", "digest", "profile", "providers", "reservedCents", "reuse", "selected")
	if !strings.HasPrefix(r.text, "Simulação · estado isolado\n") {
		t.Fatal(r.text)
	}
}

func TestCloudPoolReportDedicatedCLI(t *testing.T) {
	home, _ := standaloneHome(t)
	l := newPoolReportLab(t, home)
	bun := strings.Repeat("b", 64)
	l.private = append(l.private, bun)
	l.policy.Budget = 5
	l.policy.Providers = map[string]control.Driver{"anthropic": l.driver(5, 1, "tool:git", "t3")}
	// A dedicated creation needs the same pinned adapter on both sides.
	l.policy.Workloads.Compute = control.Driver{Path: l.adapter, SHA: l.sha, Mode: "automatic", Limit: 1, Supports: []string{"receipt-v1"}}
	pool := &control.CloudPool{Profile: "publico", File: l.file, Provision: "anthropic", BunProjectSHA256: bun, Commands: l.commands([]string{"bun", "test"})}
	l.policy.CloudPool = pool
	routes := func(git, project string) []string {
		return []string{
			poolRouteJSON("git-roundtrip-v1", "git_proof", "dedicated", 1, git, poolDedicatedChecks),
			poolRouteJSON("bun-project", "project_execution", "dedicated", 1, project, poolDedicatedChecks),
			poolRouteJSON("project-v1", "project_execution", "none", 1, "invalid_policy", ""),
			poolRouteJSON("command", "command_execution", "none", 2, "invalid_policy", ""),
		}
	}

	// Blocked tasks do not change an eligible automatic creation.
	l.save()
	r := l.doctor(0, l.file, "publico")
	r.expect(t, "same", routes("", "bun_required")...)
	r.expectText(t, `Pool configurado · relação com o perfil pedido · same
  git-roundtrip-v1 · git_proof · dedicated · comandos 1
    Por confirmar com o fornecedor · availability, identity, isolation, model, price, quota, release
  bun-project · project_execution · dedicated · comandos 1
    Bloqueios locais · bun_required
    Por confirmar com o fornecedor · availability, identity, isolation, model, price, quota, release
  project-v1 · project_execution · none · comandos 1
    Bloqueios locais · invalid_policy
  command · command_execution · none · comandos 2
    Bloqueios locais · invalid_policy
Esta leitura local não autoriza envios.
`)
	l.policy.CloudPool = nil
	l.save()
	plain := l.doctor(0, l.file, "publico")
	for _, key := range []string{"profile", "digest", "budgetCents", "reservedCents", "selected", "providers"} {
		if string(plain.data[key]) != string(r.data[key]) {
			t.Fatal("the pool changed", key, string(plain.data[key]), string(r.data[key]))
		}
	}
	with, _, _ := strings.Cut(r.text, "Reutilização ·")
	if without, _, _ := strings.Cut(plain.text, "Reutilização ·"); with != without {
		t.Fatal(with, without)
	}

	// Another definition of the name: automatic creation is refused, while the
	// pool keeps the approved one.
	l.policy.CloudPool = pool
	l.save()
	other := filepath.Join(home, "segredo-outro.yaml")
	l.write(other, strings.Replace(poolReportProfiles, "      git: required\n", "      git: required\n      gh: optional\n", 1), 0600)
	l.doctor(3, other, "publico").expect(t, "other_definition", routes("", "bun_required")...)

	l.policy.Budget = 4
	l.save()
	l.doctor(3, l.file, "publico").expect(t, "same", routes("budget_exceeded", "budget_exceeded,bun_required")...)

	// Neither the name of the pool's profile nor its tools reach the answer.
	l.policy.Budget, pool.Profile = 5, "segredo-lab"
	l.save()
	r = l.doctor(0, l.file, "publico")
	r.expect(t, "other_name", routes("unsupported:tool", "bun_required,unsupported:tool")...)
	if got := string(r.data["reuse"]); got != `{"state":"profile_mismatch","ready":0,"slots":0}` {
		t.Fatal(got)
	}
}

// A full provider refuses a creation, but an authorized machine still takes
// some of the approved tasks.
func TestCloudPoolReportReuseCLI(t *testing.T) {
	home, _ := standaloneHome(t)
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
	if m == nil || m.Phase != "ready" || m.ExternalID == "" || m.EnvironmentID == "" || m.BootID == "" {
		t.Fatalf("%+v", m)
	}
	l.private = append(l.private, m.ExternalID, m.EnvironmentID, m.BootID)
	s.Simulated = false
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
	l.policy.Providers = map[string]control.Driver{"anthropic": l.driver(0, 1, "tool:git", "t3")}
	l.policy.CloudPool = &control.CloudPool{Profile: "publico", File: l.file, Targets: []string{m.Name}, Commands: l.commands()}
	l.policy.Workloads = control.Workloads{
		Compute: control.Driver{Path: l.adapter, SHA: l.sha, Mode: "automatic", Limit: 1, Supports: []string{"receipt-v1"}},
		Targets: map[string]control.WorkTarget{m.Name: {Generation: m.Generation, Environment: m.EnvironmentID, External: m.ExternalID, Boot: m.BootID, Modes: []string{"compute"}}},
	}
	l.save()
	r := l.doctor(3, l.file, "publico")
	r.expect(t, "same",
		poolRouteJSON("git-roundtrip-v1", "git_proof", "reuse", 1, "", poolReuseChecks),
		poolRouteJSON("project-v1", "project_execution", "none", 1, "invalid_policy", ""),
		poolRouteJSON("command", "command_execution", "reuse", 2, "", poolReuseChecks))
	r.expectText(t, `Pool configurado · relação com o perfil pedido · same
  git-roundtrip-v1 · git_proof · reuse · comandos 1
    Por confirmar com o fornecedor · price, quota, session
  project-v1 · project_execution · none · comandos 1
    Bloqueios locais · invalid_policy
  command · command_execution · reuse · comandos 2
    Por confirmar com o fornecedor · price, quota, session
Esta leitura local não autoriza envios.
`)
	if got := string(r.data["reuse"]); got != `{"state":"ready","ready":1,"slots":1}` {
		t.Fatal(got)
	}
	if r.Capacity == nil || r.Capacity.Basis != "local_policy" || r.Capacity.ProviderVerified ||
		!strings.Contains(r.text, "A capacidade no fornecedor continua por confirmar.") {
		t.Fatal("a local slot must not be presented as provider evidence")
	}

	// Without a grant no plan resolves a profile, so its relation is unknown.
	l.policy.Workloads.Targets = nil
	l.save()
	l.doctor(3, l.file, "publico").expect(t, "unconfirmed",
		poolRouteJSON("git-roundtrip-v1", "git_proof", "none", 1, "ready_capacity_required", ""),
		poolRouteJSON("project-v1", "project_execution", "none", 1, "invalid_policy", ""),
		poolRouteJSON("command", "command_execution", "none", 2, "ready_capacity_required", ""))
}

func (l *poolReportLab) turn(name string) {
	l.policy.Budget = 5
	l.policy.Providers = map[string]control.Driver{"openai": l.driver(5, 1, "tool:git", "t3", "git-roundtrip-v1", "git-revision-v1")}
	l.policy.CloudPool = &control.CloudPool{Profile: name, File: l.file, Provision: "openai", Commands: [][]string{{"git-roundtrip-v1"}}}
}

func (l *poolReportLab) revision() *control.RevisionCheck {
	return &control.RevisionCheck{Operation: "git-revision-v1", Project: "segredo-projeto", Profile: l.digest("turno"), Revision: strings.Repeat("e", 40), Tree: l.tree}
}

func TestCloudPoolReportTurnCLI(t *testing.T) {
	home, _ := standaloneHome(t)
	l := newPoolReportLab(t, home)
	l.turn("turno")
	l.save()
	r := l.doctor(0, l.file, "turno")
	r.expect(t, "same", poolRouteJSON("git-roundtrip-v1", "git_proof", "openai_turn", 1, "", poolTurnChecks))
	r.expectText(t, `Pool configurado · relação com o perfil pedido · same
  git-roundtrip-v1 · git_proof · openai_turn · comandos 1
    Por confirmar com o fornecedor · availability, identity, isolation, model, price, quota, release, session
Esta leitura local não autoriza envios.
`)

	d := l.policy.Providers["openai"]
	d.Mode = "assisted"
	l.policy.Providers["openai"] = d
	l.save()
	l.doctor(3, l.file, "turno").expect(t, "same", poolRouteJSON("git-roundtrip-v1", "git_proof", "openai_turn", 1, "not_automatic", poolTurnChecks))

	// The revision has its own route. Its approval stays private.
	l.turn("turno")
	l.policy.CloudPool.RevisionCheck = l.revision()
	l.private = append(l.private, l.policy.CloudPool.RevisionCheck.Revision)
	l.save()
	var pool control.CloudPoolReport
	if json.Unmarshal(l.doctor(0, l.file, "turno").data["cloudPool"], &pool) != nil || len(pool.Routes) != 2 {
		t.Fatalf("%+v", pool)
	}
	first, second := pool.Routes[0], pool.Routes[1]
	if first.Task != "git-roundtrip-v1" || len(first.Obstacles) != 0 || slices.Contains(first.Unconfirmed, "revision") {
		t.Fatalf("%+v", first)
	}
	// This driver is not the terminal that the revision needs.
	if second.Task != "git-revision-v1" || second.Effect != "git_proof" || second.Path != "openai_turn" || second.Commands != 1 ||
		len(second.Obstacles) != 1 || !slices.Contains(second.Unconfirmed, "revision") {
		t.Fatalf("%+v", second)
	}
}

// The doctor explains what a dry run of the same task answers, so a code that
// names nothing private must be the same in both.
func TestCloudPoolReportPlanCodesCLI(t *testing.T) {
	for want, c := range map[string]struct {
		code   int
		name   string
		change func(*poolReportLab)
	}{
		"unsupported:git-roundtrip-v1": {0, "turno", func(l *poolReportLab) {
			l.policy.Providers["openai"] = l.driver(5, 1, "tool:git", "t3")
		}},
		"budget_exceeded":      {3, "turno", func(l *poolReportLab) { l.policy.Budget = 4 }},
		"profile_not_approved": {3, "turno", func(l *poolReportLab) { l.policy.Profiles = nil }},
		"git_required":         {0, "sem-git", func(*poolReportLab) {}},
		"ardia_terminal_required": {0, "turno", func(l *poolReportLab) {
			l.policy.CloudPool.RevisionCheck = l.revision()
		}},
	} {
		t.Run(strings.ReplaceAll(want, ":", "_"), func(t *testing.T) {
			l := newPoolReportLab(t, poolHome(t, `{"pools":{"cloud":{"members":[],"strategy":"capacity"}}}`))
			l.turn(c.name)
			c.change(l)
			l.save()
			args := []string{"git-roundtrip-v1"}
			if v := l.policy.CloudPool.RevisionCheck; v != nil {
				args = []string{v.Operation, v.Project, v.Revision}
			}
			var out, stderr bytes.Buffer
			var plan struct {
				Data struct {
					Obstacles []string `json:"obstacles"`
				} `json:"data"`
			}
			if code := run(append([]string{"run", "--pool", "cloud", "--dry-run", "--json", "--"}, args...), &out, &stderr); code != 0 || json.Unmarshal(out.Bytes(), &plan) != nil {
				t.Fatal(code, out.String(), stderr.String())
			}
			slices.Sort(plan.Data.Obstacles)
			if got := slices.Compact(plan.Data.Obstacles); !slices.Equal(got, []string{want}) {
				t.Fatal("dry run", got)
			}
			var pool control.CloudPoolReport
			if err := json.Unmarshal(l.doctor(c.code, l.file, c.name).data["cloudPool"], &pool); err != nil {
				t.Fatal(err)
			}
			i := slices.IndexFunc(pool.Routes, func(r control.CloudRoute) bool { return r.Task == args[0] })
			if i < 0 || !slices.Equal(pool.Routes[i].Obstacles, []string{want}) {
				t.Fatalf("the dry run says %s and the doctor says %+v", want, pool.Routes)
			}
		})
	}
}

func TestCloudPoolReportInvalidPolicyCLI(t *testing.T) {
	home, _ := standaloneHome(t)
	l := newPoolReportLab(t, home)
	for name, pool := range map[string]string{
		"no command":    `{"profile":"segredo-lab","provision":"anthropic","commands":[]}`,
		"no path":       `{"profile":"segredo-lab","commands":[["git-roundtrip-v1"]]}`,
		"unknown field": `{"profile":"segredo-lab","provision":"anthropic","commands":[["git-roundtrip-v1"]],"segredo":true}`,
	} {
		t.Run(name, func(t *testing.T) {
			l.write(filepath.Join(home, ".config/fleet/policy.json"), `{"version":1,"cloudPool":`+pool+`}`, 0600)
			before := l.files()
			args := []string{"doctor", "cloud", "--file", l.file, "--profile", "publico"}
			if r := command(t, 3, args...); r.Status != "error" || r.Data != nil || len(r.Reasons) != 1 || r.Reasons[0].Code != "invalid_policy" {
				t.Fatal(r)
			}
			var out, stderr bytes.Buffer
			if code := run(args, &out, &stderr); code != 3 || out.Len() != 0 || stderr.String() != messages["invalid_policy"]+"\n" {
				t.Fatal(code, out.String(), stderr.String())
			}
			if !maps.Equal(before, l.files()) {
				t.Fatal("the refusal changed files or called a program")
			}
		})
	}
}

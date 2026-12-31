package control

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strings"
	"syscall"

	"fleet/internal/inference"
	"fleet/internal/jsoncheck"
	"fleet/internal/profile"
)

type Driver struct {
	Path  string `json:"path,omitempty"`
	SHA   string `json:"sha256,omitempty"`
	Mode  string `json:"mode"`
	Limit int    `json:"limit"`
	Cost  *int   `json:"costCents"`
	OS    string `json:"os,omitempty"`
	// Operator-tested capabilities. An absent capability is unknown.
	Supports []string `json:"supports"`
}
type Host struct {
	ExternalID    string `json:"externalId"`
	EnvironmentID string `json:"environmentId"`
	Port          int    `json:"port"`
}
type Policy struct {
	// Set only by DiagnosticHome. The daily policy cannot enable it.
	Diagnostics map[string]string `json:"-"`

	ReconcileReleases bool                        `json:"reconcileReleases,omitempty"`
	Warm              *WarmPolicy                 `json:"warm,omitempty"`
	CloudPool         *CloudPool                  `json:"cloudPool,omitempty"`
	Workloads         Workloads                   `json:"workloads,omitempty"`
	Protection        *Protection                 `json:"protection,omitempty"`
	Replica           *Replica                    `json:"replica,omitempty"`
	Manager           *Manager                    `json:"manager,omitempty"`
	Journals          map[string]Journal          `json:"journals,omitempty"`
	Inference         map[string]inference.Config `json:"inference,omitempty"`
	Hosts             map[string]Host             `json:"hosts"`

	Version      int               `json:"version"`
	Profiles     map[string]string `json:"profiles"`
	Revision     string            `json:"revision"`
	Budget       int               `json:"budgetCents"`
	Providers    map[string]Driver `json:"providers"`
	Integrations Driver            `json:"integrations"`
	Mesh         Driver            `json:"mesh"`
	Trusted      map[string]string `json:"trusted"` // machine -> generation:environmentId
}

func Home(sim bool) (*Engine, error) {
	e, err := homePolicy(sim)
	if err != nil {
		return nil, err
	}
	if err := e.selectPair(); err != nil {
		return nil, err
	}
	return e, nil
}

// A caller may have waited for stdin or a writer. Check the effective
// policy against the same snapshot used for admission, without opening
// another SQLite reader. A change requires a new plan for the whole request.
func (e *Engine) admissionPolicyCurrent(s *State) bool {
	if !e.livePolicy {
		return true
	}
	current, err := homePolicy(false)
	if err != nil || current.Path != e.Path {
		return false
	}
	current.selectRecordedPair(s.Mirror)
	return hash(current.Policy) == hash(e.Policy)
}

// Read the file and local driver pins without opening the management store.
// Resolving a replacement replica pair requires a separate database read.
func homePolicy(sim bool) (*Engine, error) {
	home, err := os.UserHomeDir()
	if err != nil || !filepath.IsAbs(home) {
		return nil, ErrPolicy
	}
	mode := "live"
	if sim {
		mode = "simulation"
	}
	e := &Engine{livePolicy: !sim, Path: filepath.Join(home, ".local", "state", "fleet", mode, "fleet.sqlite"), Simulated: sim}
	if sim {
		e.Policy = Simulation()
		return e, nil
	}
	path := filepath.Join(home, ".config", "fleet", "policy.json")
	st, err := os.Lstat(path)
	if os.IsNotExist(err) {
		return e, nil
	}
	if real, err := filepath.EvalSymlinks(path); err != nil || real != path {
		return nil, ErrPolicy
	}
	if err != nil || !st.Mode().IsRegular() || st.Mode().Perm()&0077 != 0 || st.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) || st.Size() > 256<<10 {
		return nil, ErrPolicy
	}
	b, err := os.ReadFile(path)
	if err != nil || strict(b, &e.Policy) != nil || e.Policy.Version != 1 || e.Policy.Budget < 0 || e.Policy.Budget > 1000000000 {
		return nil, ErrPolicy
	}
	if !e.Policy.Workloads.valid() || !e.Policy.CloudPool.valid() || e.Policy.Warm != nil && !e.Policy.Warm.Valid() {
		return nil, ErrPolicy
	}
	if p, w := e.Policy.CloudPool, e.Policy.Warm; p != nil && (p.UseWarm || p.UseWarmProjects) && (w == nil || p.Profile != w.Profile || w.Provider != "anthropic") {
		return nil, ErrPolicy
	}
	if m := e.Policy.Manager; m != nil && !m.valid() {
		return nil, ErrPolicy
	}
	if r := e.Policy.Replica; r != nil && !r.valid(e.Policy.Manager) {
		return nil, ErrPolicy
	}
	for name, d := range e.Policy.Providers {
		if !slices.Contains([]string{"local", "ssh", "anthropic", "openai"}, name) || d.Limit < 1 || d.Limit > 1000 || d.Cost != nil && (*d.Cost < 0 || *d.Cost > 1000000000) || d.Mode != "automatic" && d.Mode != "assisted" {
			return nil, ErrPolicy
		}
	}
	if e.Policy.Protection != nil && !e.Policy.Protection.valid(e.Policy.Replica, e.Policy.Manager) {
		return nil, ErrPolicy
	}
	return e, nil
}

func strict(b []byte, v any) error {
	if !jsoncheck.Unique(b) {
		return ErrInput
	}

	dec := json.NewDecoder(bytes.NewReader(b))
	dec.DisallowUnknownFields()
	if dec.Decode(v) != nil || dec.Decode(&struct{}{}) != io.EOF {
		return ErrInput
	}
	return nil
}
func Simulation() Policy {
	zero := 0
	d := Driver{Limit: 8, Cost: &zero, Mode: "automatic", OS: "linux", Supports: []string{"*"}}
	return Policy{Version: 1, Revision: "simulation", Providers: map[string]Driver{"local": d, "ssh": d, "anthropic": d, "openai": d}, Mesh: d}
}

// strayPython reports importable code at path, or anywhere below it. Python
// cannot import a name with a leading dot. The official launchers compile their
// own sources, so bytecode in __pycache__ is harmless, and never import tests.
func strayPython(path string) bool {
	name := filepath.Base(path)
	if strings.HasPrefix(name, ".") || name == "__pycache__" || name == "tests" {
		return false
	}
	for _, suffix := range []string{".py", ".pyc", ".so"} {
		if strings.HasSuffix(name, suffix) {
			return true
		}
	}
	st, err := os.Stat(path)
	if err != nil {
		return !os.IsNotExist(err)
	}
	if !st.IsDir() {
		return false
	}
	entries, err := os.ReadDir(path)
	return err != nil || slices.ContainsFunc(entries, func(f os.DirEntry) bool {
		return strayPython(filepath.Join(path, f.Name()))
	})
}

// AdapterDigest includes the fixed probe and imported Python sources of the
// bundled drivers. A standalone executable is hashed as a single file. The
// official cloud drivers are refused beside Python code that the digest does
// not cover, or a lock file from which uv would choose their dependencies.
func AdapterDigest(path string) (string, error) {
	real, err := filepath.EvalSymlinks(path)
	if err != nil || !filepath.IsAbs(path) || real != path {
		return "", ErrPolicy
	}
	files := []string{path}
	dir := filepath.Dir(path)
	switch filepath.Base(path) {
	case "fleet-compute":
		files = append(files, filepath.Join(dir, "fleet_compute.py"), filepath.Join(dir, "agent.py"))
	case "fleet-host":
		files = append(files, filepath.Join(dir, "fleet_host.py"), filepath.Join(dir, "probe.sh"))
	case "fleet-openai", "fleet-anthropic", "fleet-openai-cli", "fleet-anthropic-cli", ardiaLauncher:
		name := strings.TrimSuffix(strings.TrimSuffix(filepath.Base(path), "-cli"), "-ardia")
		pkg := filepath.Join(dir, strings.ReplaceAll(name, "-", "_"))
		if name == filepath.Base(path) { // Started by uv.
			if _, err := os.Lstat(path + ".lock"); !os.IsNotExist(err) {
				return "", ErrPolicy
			}
		}
		beside, err := os.ReadDir(dir)
		if err != nil {
			return "", ErrPolicy
		}
		for _, f := range beside {
			if other := filepath.Join(dir, f.Name()); other != pkg && strayPython(other) {
				return "", ErrPolicy
			}
		}
		entries, err := os.ReadDir(pkg)
		if err != nil {
			return "", ErrPolicy
		}
		for _, f := range entries {
			if strings.HasSuffix(f.Name(), ".py") {
				files = append(files, filepath.Join(pkg, f.Name()))
			} else if strayPython(filepath.Join(pkg, f.Name())) {
				return "", ErrPolicy
			}
		}
		if len(files) == 1 {
			return "", ErrPolicy
		}
	}
	sum := sha256.New()
	for i, f := range files {
		st, err := os.Lstat(f)
		if err != nil || !st.Mode().IsRegular() || st.Mode().Perm()&0022 != 0 || i == 0 && st.Mode().Perm()&0111 == 0 || st.Size() > 64<<20 {
			return "", ErrPolicy
		}
		if v, err := filepath.EvalSymlinks(f); err != nil || v != f {
			return "", ErrPolicy
		}
		owner := st.Sys().(*syscall.Stat_t).Uid
		if owner != 0 && owner != uint32(os.Getuid()) {
			return "", ErrPolicy
		}
		data, err := os.ReadFile(f)
		if err != nil {
			return "", ErrPolicy
		}
		if len(files) > 1 {
			fmt.Fprintf(sum, "%s\x00%d\x00", filepath.Base(f), len(data))
		}
		sum.Write(data)
	}
	return fmt.Sprintf("%x", sum.Sum(nil)), nil
}
func pinned(d Driver) bool {
	digest, err := AdapterDigest(d.Path)
	return err == nil && digest == d.SHA
}
func (e *Engine) allowed(m *Machine) bool {
	return e.Simulated || m.EnvironmentID != "" && e.Policy.Trusted[m.Name] == fmt.Sprintf("%d:%s", m.Generation, m.EnvironmentID)
}
func (e *Engine) obstacles(p profile.Profile, provider string) ([]string, []string) {
	bad, warn := []string{}, []string{}
	d, ok := e.Policy.Providers[provider]
	if !e.Simulated {
		if e.Policy.Profiles[p.Name] != p.Digest {
			bad = append(bad, "profile_not_approved")
		}
		if p.AgentHomeSync && (!regexp.MustCompile("^([0-9a-f]{40}|[0-9a-f]{64})$").MatchString(p.Revision) || p.Revision != e.Policy.Revision) {
			bad = append(bad, "revision_not_pinned")
		}
		if !ok || !pinned(d) {
			bad = append(bad, "adapter_not_approved")
		}
	}
	if d.Cost == nil {
		bad = append(bad, "cost_unknown")
	} else if *d.Cost > e.Policy.Budget {
		bad = append(bad, "budget_exceeded")
	}
	if p.OS != "" && p.OS != d.OS {
		bad = append(bad, "os_incompatible")
	}
	check := func(s, need string) {
		if need == "" || e.Simulated || slices.Contains(d.Supports, s) {
			return
		}
		delegated := s == "agentHome" && cloud(provider) || s == "desktop" && p.Desktop == "required" || strings.HasPrefix(s, "transport:") || strings.HasPrefix(s, "cpa:")
		if delegated && slices.Contains(e.Policy.Integrations.Supports, s) {
			return
		}
		if need == "optional" {
			warn = append(warn, "optional:"+s)
		} else {
			bad = append(bad, "unsupported:"+s)
		}
	}
	for k, v := range p.Tools {
		check("tool:"+k, v)
	}
	for k, v := range p.Agents {
		check("agent:"+k, v)
	}
	check("t3", p.Server)
	check("desktop", p.Desktop)
	if p.AgentHomeSync {
		check("agentHome", "required")
	}
	if p.CPA != "" {
		check("cpa:"+p.CPA, "required")
	}
	if p.Transport != "" {
		check("transport:"+p.Transport, "required")
	}
	if !e.Simulated {
		if provider == "openai" && (p.Server == "required" || p.Peers != "" || p.AutoRecover) {
			bad = append(bad, "server_turn_scoped")
		}
		if p.Replace {
			bad = append(bad, "replacement_unavailable")
		}
		if needsIntegration(p, provider) && !pinned(e.Policy.Integrations) {
			bad = append(bad, "integration_proof_required")
		}
	}
	if p.Peers != "" && p.Scope != "full-access" {
		bad = append(bad, "unsupported_scope")
	}
	if p.Peers != "" && !e.Simulated && !pinned(e.Policy.Mesh) {
		bad = append(bad, "mesh_adapter_not_approved")
	}
	if p.AutoRecover {
		check("recover", "required")
	}
	if p.Replace {
		check("replace", "required")
	}
	sort.Strings(bad)
	sort.Strings(warn)
	return bad, warn
}
func (e *Engine) plan(s *State, r Request) (Plan, error) {
	p, err := e.planRequest(s, r)
	if err == nil {
		if reason := e.ownerRestriction(s, &Operation{Plan: p}); reason != "" {
			p.Obstacles = append(p.Obstacles, reason)
		}
	}
	return p, err
}

func (e *Engine) planRequest(s *State, r Request) (Plan, error) {
	plan := Plan{Request: r, Obstacles: []string{}, Warnings: []string{}}
	if !idRE.MatchString(r.ID) || !nameRE.MatchString(r.Name) || r.Generation < 0 {
		return plan, ErrInput
	}
	if r.Fault != "" && (!e.Simulated || !slices.Contains([]string{"lost-reply", "auth", "failure", "identity", "offline", "stopped"}, r.Fault)) {
		return plan, ErrInput
	}
	if r.Task != nil && (!r.Task.valid() || r.JobID == "" && r.Action == "create" || r.Action != "create" && r.Action != "destroy") {
		return plan, ErrInput
	}
	m := s.Machines[r.Name]
	switch r.Action {
	case "create", "add":
		if m != nil {
			return plan, ErrConflict
		}
		if r.Action == "create" {
			if !slices.Contains([]string{"anthropic", "openai", "auto"}, r.Provider) || r.Target != "" {
				return plan, ErrInput
			}
			plan.Steps = []string{"create", "bootstrap", "verify", "mesh"}
		} else {
			if !(r.Provider == "local" && r.Target == "" || r.Provider == "ssh" && targetRE.MatchString(r.Target) && !strings.Contains(r.Target, "..")) {
				return plan, ErrInput
			}
			plan.Steps = []string{"adopt", "bootstrap", "verify", "mesh"}
		}
		if r.Generation != 0 {
			return plan, ErrInput
		}
		plan.Generation = s.Generations[r.Name] + 1
	case "mesh-reconcile", "mesh-verify", "mesh-expire":
		plan.Steps = []string{r.Action}
		return plan, nil
	default:
		if m == nil {
			return plan, ErrMissing
		}
		if r.Generation != 0 && r.Generation != m.Generation {
			return plan, ErrConflict
		}
		plan.Generation = m.Generation
		plan.Provider = m.Provider
		plan.Target = m.Target
		plan.Resolved = m.Profile
		switch r.Action {
		case "drain":
			plan.Steps = []string{"drain", "revoke"}
			return plan, nil
		case "remove", "destroy":
			if m.Managed != (r.Action == "destroy") || r.Generation == 0 {
				return plan, ErrInput
			}
			plan.Steps = []string{"drain", "revoke", r.Action}
			return plan, nil
		case "apply":
			plan.Steps = []string{"bootstrap", "verify", "mesh"}
		case "verify":
			if r.Generation == 0 || m.EnvironmentID == "" || m.ExternalID == "" ||
				!slices.Contains([]string{"ready", "degraded", "blocked", "task_verified"}, m.Phase) || m.Profile.Peers != "" || needsIntegration(m.Profile, m.Provider) {
				return plan, ErrInput
			}
			plan.Steps = []string{"verify", "mesh"}
			if r.JobID != "" && r.WakePolicy != "" {
				if m.Provider != "anthropic" || !m.Profile.AutoRecover || e.Policy.CloudPool == nil || !e.Policy.CloudPool.WakeOnDemand || r.WakePolicy != e.wakePolicy() {
					return plan, ErrPolicy
				}
				plan.Steps = []string{"wake", recoverIfRebooted, "verify", "mesh"}
			}
		case "wake", "recover":
			if r.Action == "recover" && m.Provider == "openai" && !e.Simulated && !recoverable(m, r.Generation) {
				return plan, ErrInput
			}
			plan.Steps = []string{r.Action, "verify", "mesh"}
			if r.Action == "wake" && m.Provider == "anthropic" && m.Profile.AutoRecover {
				plan.Steps = []string{"wake", recoverIfRebooted, "verify", "mesh"}
			}
		case "health":
			plan.Steps = []string{"observe"}
			return plan, nil
		default:
			return plan, ErrInput
		}
	}
	if r.Action != "verify" && r.Action != "wake" && r.Action != "recover" {
		p, err := profile.Load(r.File, r.Profile)
		if err != nil {
			return plan, ErrInput
		}
		if p.Revision == "approved" {
			p.Revision = e.Policy.Revision
		}
		plan.Resolved = p
	}
	if r.Action == "apply" && m.Phase == "ready" && m.Profile.Digest == plan.Resolved.Digest && m.Profile.Revision == plan.Resolved.Revision {
		plan.Steps = []string{"verify", "mesh"}
	}
	if needsIntegration(plan.Resolved, plan.Provider) {
		i := slices.Index(plan.Steps, "verify")
		if i >= 0 {
			plan.Steps = slices.Insert(plan.Steps, i+1, "integrations")
		}
	}
	if r.Provider == "auto" {
		report := e.cloudCandidates(s, plan.Resolved)
		plan.Excluded = report.exclusions()
		if report.Selected != "" {
			plan.Provider = report.Selected
		}
		if plan.Provider == "auto" {
			plan.Obstacles = []string{"no_eligible_provider"}
			return plan, nil
		}
	}
	plan.Obstacles, plan.Warnings = e.admissionObstacles(plan.Resolved, plan.Provider, r.Action)
	if r.Action == "recover" && plan.Provider == "openai" && !e.Simulated && !slices.Contains(e.Policy.Providers["openai"].Supports, "recover") {
		plan.Obstacles = append(plan.Obstacles, "unsupported:recover")
	}
	if r.Action == "add" && !e.Simulated && !validHost(e.Policy.Hosts[r.Name]) {
		plan.Obstacles = append(plan.Obstacles, "host_identity_required")
	}
	if d := e.Policy.Providers[plan.Provider]; d.Cost != nil && m == nil {
		plan.Cost = *d.Cost
		plan.CostKnown = true
	}
	if m == nil && used(s, plan.Provider) >= e.Policy.Providers[plan.Provider].Limit && len(plan.Obstacles) == 0 {
		plan.Warnings = append(plan.Warnings, "capacity_queue")
	}
	if m == nil && spent(s)+plan.Cost > e.Policy.Budget {
		plan.Obstacles = append(plan.Obstacles, "budget_exceeded")
	}
	return plan, nil
}
func used(s *State, provider string) int {
	n := 0
	for _, m := range s.Machines {
		if m.Provider == provider {
			n++
		}
	}
	return n
}
func spent(s *State) int {
	n := 0
	for _, m := range s.Machines {
		n += m.Cost
	}
	return n
}
func (e *Engine) Preview(r Request) (Plan, error) {
	s, err := e.Read()
	if err != nil {
		return Plan{}, err
	}
	return e.plan(s, r)
}

func DefaultName(provider, id string) string { return provider + "-" + hash(id)[:12] }
func (e *Engine) Providers() map[string]any {
	result := map[string]any{}
	for _, provider := range []string{"local", "ssh", "anthropic", "openai", "mesh", "integrations", "compute", "thread"} {
		d := e.Policy.Providers[provider]
		if provider == "compute" || provider == "thread" {
			d = e.jobDriver(provider)
		}
		if provider == "integrations" {
			d = e.Policy.Integrations
		}
		if provider == "mesh" {
			d = e.Policy.Mesh
		}
		mode := d.Mode
		if mode == "" {
			mode = "unconfigured"
		}
		result[provider] = map[string]any{"mode": mode, "approved": e.Simulated || pinned(d), "limit": d.Limit, "costCents": d.Cost, "capabilities": d.Supports}
	}
	return result
}

func validHost(h Host) bool {
	return idRE.MatchString(h.ExternalID) && idRE.MatchString(h.EnvironmentID) && h.Port > 0 && h.Port <= 65535
}

func cloud(provider string) bool {
	return provider == "openai" || provider == "anthropic" || provider == "auto"
}
func needsIntegration(p profile.Profile, provider string) bool {
	return cloud(provider) && p.AgentHomeSync || p.CPA != "" || p.Transport != "" || p.Desktop == "required"
}

func recoverable(m *Machine, generation int) bool {
	return m != nil && m.Managed && generation > 0 && m.Generation == generation &&
		m.EnvironmentID != "" && m.ExternalID != "" && m.BootID != "" &&
		slices.Contains([]string{"task_verified", "degraded", "blocked"}, m.Phase)
}

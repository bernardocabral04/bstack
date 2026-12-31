package control

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"

	"fleet/internal/profile"
	"fleet/internal/store"
)

type Call struct {
	Task *TaskCall `json:"task,omitempty"`

	BootID  string `json:"bootId,omitempty"`
	Version int    `json:"version"`
	Action  string `json:"action"`
	ID      string `json:"requestId"`
	*Endpoint
	Target      string           `json:"target,omitempty"`
	Profile     *profile.Profile `json:"profile,omitempty"`
	Source      *Endpoint        `json:"source,omitempty"`
	Destination *Endpoint        `json:"destination,omitempty"`
	Scope       string           `json:"scope,omitempty"`
	Fault       string           `json:"-"`
}
type Reply struct {
	Version       int       `json:"version"`
	Status        string    `json:"status"`
	Reason        string    `json:"reason,omitempty"`
	ExternalID    string    `json:"externalId,omitempty"`
	EnvironmentID string    `json:"environmentId,omitempty"`
	BootID        string    `json:"bootId,omitempty"`
	ProbeID       string    `json:"probeId,omitempty"`
	Verified      bool      `json:"verified,omitempty"`
	Expires       time.Time `json:"expiresAt,omitempty"`
}

func problem(status, why string) Reply { return Reply{Version: 1, Status: status, Reason: why} }

var reasonRE = regexp.MustCompile("^[a-z][a-z0-9_]{0,62}$")

func valid(r Reply) bool {
	if r.Version != 1 || r.Reason != "" && !reasonRE.MatchString(r.Reason) {
		return false
	}
	for _, v := range []string{r.ExternalID, r.EnvironmentID, r.BootID, r.ProbeID} {
		if v != "" && !idRE.MatchString(v) {
			return false
		}
	}
	return r.Status == "ok" || r.Status == "failed" || r.Status == "blocked" || r.Status == "uncertain"
}

type limited struct{ buf bytes.Buffer }

func (w *limited) Write(b []byte) (int, error) {
	if w.buf.Len()+len(b) > 16<<10 {
		return 0, ErrState
	}
	return w.buf.Write(b)
}
func (e *Engine) call(ctx context.Context, c Call) Reply {
	return e.callAuthorized(ctx, c, "")
}

func (e *Engine) callAuthorized(ctx context.Context, c Call, owner string) Reply {
	if !e.Simulated {
		d := e.driverFor(c)
		if owner != "" || ardiaDriver(d) {
			if c.Endpoint == nil || c.Provider != "openai" || c.Profile == nil || owner == "" ||
				d.Path != e.Policy.Providers["openai"].Path || !ardiaDriver(d) || owner != e.ownerPolicy() {
				return problem("blocked", "ardia_pool_required")
			}
			current, err := e.cloudCurrent(e.Policy.CloudPool)
			if err != nil || current.ownerPolicy() != owner || current.ownerObstacle(*c.Profile) != "" {
				return problem("blocked", "ardia_policy_changed")
			}
		}
	}
	if e.Invoke != nil {
		return e.Invoke(ctx, c)
	}
	if e.Simulated {
		return e.simulate(c)
	}
	d := e.driverFor(c)
	if !pinned(d) {
		return problem("blocked", "adapter_not_approved")
	}
	input, err := wire(c)
	if err != nil {
		return problem("failed", "invalid_request")
	}
	ctx, cancel := context.WithTimeout(ctx, 6*time.Minute)
	defer cancel()
	cmd := exec.CommandContext(ctx, d.Path)
	cmd.WaitDelay = 2 * time.Second
	cmd.Dir = filepath.Dir(d.Path)
	cmd.Stdin = bytes.NewReader(input)
	cmd.Env = []string{"HOME=" + os.Getenv("HOME"), "PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "LANG=C.UTF-8", "PYTHONDONTWRITEBYTECODE=1"}
	var w limited
	cmd.Stdout = &w
	if err := cmd.Start(); err != nil {
		return problem("blocked", "adapter_unavailable")
	}
	err = cmd.Wait()
	var reply Reply
	if ctx.Err() != nil || strict(w.buf.Bytes(), &reply) != nil || !valid(reply) || err != nil && reply.Status == "ok" {
		return problem("uncertain", "invalid_receipt")
	}
	return reply
}

func (e *Engine) driverFor(c Call) Driver {
	if c.Action == "integrations" || c.Action == stageIntegrationsPreflight {
		return e.Policy.Integrations
	}
	if c.Endpoint != nil {
		return e.Policy.Providers[c.Provider]
	}
	return e.Policy.Mesh
}

// Separate state models effects that outlive a disconnected coordinator.
type laboratory struct {
	Resources map[string]Reply `json:"resources"`
	Receipts  map[string]Reply `json:"receipts"`
	Links     map[string]bool  `json:"links"`
}

func (e *Engine) simulate(c Call) Reply {
	var reply Reply
	err := store.Update(filepath.Join(filepath.Dir(e.Path), "provider.sqlite"), func(b []byte) ([]byte, error) {
		l := laboratory{map[string]Reply{}, map[string]Reply{}, map[string]bool{}}
		if len(b) > 0 && json.Unmarshal(b, &l) != nil {
			return nil, ErrState
		}
		reply = Reply{Version: 1, Status: "ok", Verified: true}
		if c.Source != nil {
			key := edgeKey(*c.Source, *c.Destination)
			switch c.Action {
			case "link":
				l.Links[key] = true
			case "verify", "renew":
				if !l.Links[key] {
					reply = problem("blocked", "link_missing")
				}
			case "revoke":
				delete(l.Links, key)
			default:
				reply = problem("uncertain", "unknown_effect")
			}
			if c.Action != "revoke" {
				reply.Expires = e.now().Add(time.Hour)
			}
		} else if isPreflight(c.Action) {
			reply.Verified = false
			reply.Reason = "preflight_ready"
		} else if c.Action == "lookup" {
			var ok bool
			if reply, ok = l.Receipts[c.ID]; !ok {
				reply = problem("uncertain", "unknown_effect")
			}
		} else if c.Fault == "auth" {
			reply = problem("blocked", "authentication_required")
		} else if c.Fault == "failure" {
			reply = problem("failed", "provider_failure")
		} else if c.Fault == "offline" {
			reply = problem("blocked", "unreachable")
		} else if c.Fault == "stopped" {
			reply = problem("blocked", "t3_stopped")
			reply.ExternalID = c.ExternalID
			reply.EnvironmentID = c.EnvironmentID
		} else {
			key := fmt.Sprintf("%s-%s-%d", c.Provider, c.Name, c.Generation)
			switch c.Action {
			case "create", "adopt":
				if _, ok := l.Resources[key]; ok {
					return nil, ErrConflict
				}
				reply.ExternalID = "sim-" + hash(key)[:24]
				reply.EnvironmentID = "env-" + hash(key + "-env")[:24]
				reply.BootID = NewID()
				l.Resources[key] = reply
				l.Receipts[c.ID] = reply
			case "remove", "destroy":
				delete(l.Resources, key)
			default:
				var ok bool
				if reply, ok = l.Resources[key]; !ok {
					reply = problem("blocked", "resource_missing")
				}
				if ok && c.Action == "observe" && c.Provider == "anthropic" && e.presenceEnabled() {
					reply.Reason, reply.ProbeID, reply.Expires = "verified", c.ID, e.now().Add(45*time.Second)
				}
				if c.Fault == "identity" {
					reply.EnvironmentID = "unexpected"
				}
			}
		}
		return json.Marshal(l)
	})
	if err != nil || c.Fault == "lost-reply" {
		return problem("uncertain", "lost_reply")
	}
	return reply
}

func edgeKey(a, b Endpoint) string {
	return fmt.Sprintf("%s.%d>%s.%d", a.Name, a.Generation, b.Name, b.Generation)
}
func edgeCall(o *Operation, action string, l Link) Call {
	return Call{Version: 1, Action: action, ID: "edge-" + hash([]any{o.ID, action, l.Source, l.Destination}), Source: &l.Source, Destination: &l.Destination, Scope: "full-access"}
}
func (e *Engine) desired(s *State) map[string]Link {
	out := map[string]Link{}
	for _, a := range s.Machines {
		if !eligible(a) || !e.allowed(a) {
			continue
		}
		for _, b := range s.Machines {
			if a == b || !eligible(b) || !e.allowed(b) || a.Profile.Peers != b.Profile.Peers {
				continue
			}
			out[edgeKey(a.Endpoint, b.Endpoint)] = Link{Source: a.Endpoint, Destination: b.Endpoint, Scope: "full-access"}
		}
	}
	return out
}
func eligible(m *Machine) bool {
	return m != nil && m.EnvironmentID != "" && m.Profile.Peers != "" && m.Profile.Scope == "full-access" && (m.Phase == "ready" || m.Phase == "linking")
}
func (e *Engine) Mesh(s *State) map[string]any {
	desired := e.desired(s)
	missing := []string{}
	stale := []string{}
	renew := []string{}
	for key, want := range desired {
		if !fresh(s.Links[key], want, e.now()) {
			missing = append(missing, key)
		} else if e.renewSoon(s.Links[key], e.now()) {
			renew = append(renew, key)
		}
	}
	for k := range s.Links {
		if _, ok := desired[k]; !ok && (!e.hold(s, s.Links[k]) || !s.Links[k].Expires.After(e.now().Add(time.Minute))) {
			stale = append(stale, k)
		}
	}
	slices.Sort(missing)
	slices.Sort(stale)
	slices.Sort(renew)
	return map[string]any{"links": s.Links, "expected": len(desired), "missing": missing, "stale": stale, "renew": renew}
}

// Only rotate a verified live link. Leave time to revoke if rotation fails.
func (e *Engine) renewSoon(l Link, now time.Time) bool {
	if l.RenewalLimited || !l.Verified || !e.Simulated && !slices.Contains(e.Policy.Mesh.Supports, "renew") {
		return false
	}
	// A late verification refreshes Checked without extending the session.
	// Keep at least a minute for rotation before the mandatory cutoff.
	window := max(2*time.Minute, min(5*time.Minute, l.Expires.Sub(l.Checked)/4))
	return !l.Expires.After(now.Add(window)) && l.Expires.After(now.Add(time.Minute))
}
func fresh(l, w Link, now time.Time) bool {
	return l.Verified && l.Source == w.Source && l.Destination == w.Destination && l.Scope == w.Scope && l.Expires.After(now.Add(time.Minute))
}
func related(l Link, name string) bool { return l.Source.Name == name || l.Destination.Name == name }
func isMesh(action string) bool        { return strings.HasPrefix(action, "mesh-") }

// Keep the coordinator's policy, local identifiers and recovery settings out
// of the provider protocol. The driver receives only its own resolved checks.
func wire(c Call) ([]byte, error) {
	type fields struct {
		Tools     map[string]string `json:"tools"`
		Agents    map[string]string `json:"agents"`
		Revision  string            `json:"revision"`
		Sync      bool              `json:"agentHomeSync"`
		Server    string            `json:"server"`
		Desktop   string            `json:"desktop"`
		Scope     string            `json:"scope"`
		Peers     string            `json:"peers"`
		CPA       string            `json:"cpa"`
		Transport string            `json:"transport"`
		OS        string            `json:"os"`
	}
	if c.Action == stageIntegrationsPreflight {
		// The verifier receives the whole resolved profile and no identity yet.
		c.Action = stagePreflight
		return json.Marshal(c)
	}
	if c.Profile == nil || c.Action == "integrations" {
		return json.Marshal(c)
	}
	p := *c.Profile
	if c.Endpoint != nil && cloud(c.Provider) {
		p.AgentHomeSync = false
		p.Revision = ""
	}
	if p.Desktop == "required" {
		p.Desktop = ""
	}
	return json.Marshal(struct {
		Call
		Profile fields `json:"profile"`
	}{c, fields{p.Tools, p.Agents, p.Revision, p.AgentHomeSync, p.Server, p.Desktop, "", "", "", "", p.OS}})
}

// A missing observation never authorizes a cut. Explicit drain and revoked
// identity approval still take precedence over a temporary loss of visibility.
func (e *Engine) hold(s *State, l Link) bool {
	a, b := s.Machines[l.Source.Name], s.Machines[l.Destination.Name]
	if a == nil || b == nil || a.Endpoint != l.Source || b.Endpoint != l.Destination || !e.allowed(a) || !e.allowed(b) || a.Profile.Peers == "" || a.Profile.Peers != b.Profile.Peers {
		return false
	}
	return a.Phase != "draining" && b.Phase != "draining" && a.Phase != "quarantined" && b.Phase != "quarantined" && (a.Phase == "degraded" || b.Phase == "degraded")
}

// Discover reads the operator-configured target without reserving or adopting it.
func (e *Engine) Discover(ctx context.Context, provider, name, target string) (Reply, error) {
	if e.Simulated || !nameRE.MatchString(name) || !(provider == "local" && target == "" || provider == "ssh" && targetRE.MatchString(target) && !strings.Contains(target, "..")) {
		return Reply{}, ErrInput
	}
	return e.call(ctx, Call{Version: 1, ID: NewID(), Action: "lookup", Endpoint: &Endpoint{Provider: provider, Name: name}, Target: target}), nil
}

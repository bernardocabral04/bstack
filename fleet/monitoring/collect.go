package monitoring

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"regexp"
	"slices"
	"strings"
	"sync"
	"syscall"
	"time"

	"fleet/internal/jsoncheck"
)

// Reading states. Only sourceOK is evidence about the condition it describes.
const (
	sourceOK            = "ok"
	sourceFailed        = "failed"
	sourceNotConfigured = "not_configured"
	sourceUnsupported   = "unsupported"
	sourceSkipped       = "skipped"
)

const (
	maxOutput     = 17 << 20 // the control store accepts 16 MiB
	maxOperations = 64
	clockSkew     = time.Minute
)

var (
	codeRE = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$`)
	idRE   = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$`)
	linkRE = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,62}\.[0-9]{1,9}>[a-z0-9][a-z0-9-]{0,62}\.[0-9]{1,9}$`)
)

// code keeps reasons from the CLI and its adapters only when they are codes.
// Anything else could carry private text and is replaced, never repeated.
func code(s string) string {
	if s == "" || codeRE.MatchString(s) {
		return s
	}
	return "unrecognised"
}

func codes(in []string) []string {
	out := []string{}
	for _, s := range in {
		if c := code(s); c != "" && !slices.Contains(out, c) {
			out = append(out, c)
		}
	}
	slices.Sort(out)
	return out[:min(len(out), 16)]
}

// Source is the outcome of one read. It says what the run could not see.
type Source struct {
	Name     string    `json:"name"`
	Status   string    `json:"status"`
	Reason   string    `json:"reason,omitempty"`
	Observed time.Time `json:"observedAt,omitzero"`
	LastOK   time.Time `json:"lastOkAt,omitzero"`
	Failures int       `json:"consecutiveFailures,omitempty"`
	records  int
}

type envelope struct {
	Version int             `json:"version"`
	Status  string          `json:"status"`
	At      time.Time       `json:"observedAt"`
	Data    json.RawMessage `json:"data"`
	Reasons []struct {
		Code string `json:"code"`
	} `json:"reasons"`
}

type machine struct {
	Generation     int       `json:"generation"`
	Provider       string    `json:"provider"`
	Phase          string    `json:"phase"`
	Reason         string    `json:"reason"`
	Observed       time.Time `json:"observedAt"`
	Cost           int       `json:"costCents"`
	Managed        bool      `json:"managed"`
	ReleaseState   string    `json:"releaseState"`
	ReleaseBlocker string    `json:"releaseBlocker"`
}
type job struct {
	Name       string    `json:"name"`
	Generation int       `json:"generation"`
	Status     string    `json:"status"`
	Updated    time.Time `json:"updatedAt"`
}
type link struct {
	Cancelling bool      `json:"cancellationPending"`
	Checked    time.Time `json:"checkedAt"`
}
type mesh struct {
	Links   map[string]link `json:"links"`
	Missing []string        `json:"missing"`
	Stale   []string        `json:"stale"`
}
type statusData struct {
	Machines   map[string]machine `json:"machines"`
	Jobs       map[string]job     `json:"jobs"`
	Operations map[string]string  `json:"operations"`
	Mesh       *mesh              `json:"mesh"`
}
type operation struct {
	ID         string    `json:"requestId"`
	Action     string    `json:"action"`
	Name       string    `json:"name"`
	Generation int       `json:"generation"`
	Status     string    `json:"status"`
	Stage      string    `json:"stage"`
	Reason     string    `json:"reason"`
	Created    time.Time `json:"createdAt"`
	Until      time.Time `json:"until"`
	Events     []struct {
		At time.Time `json:"at"`
	} `json:"events"`
}
type cloudData struct {
	Budget    *int `json:"budgetCents"`
	Reserved  *int `json:"reservedCents"`
	Providers []struct {
		Provider           string   `json:"provider"`
		Mode               string   `json:"mode"`
		Cost               *int     `json:"costCents"`
		Limit              int      `json:"limit"`
		Used               int      `json:"used"`
		Uncertain          int      `json:"uncertainOperations"`
		Cleanup            int      `json:"cleanupPending"`
		CleanupActive      *int     `json:"cleanupActive"`
		ArchivedUnverified *int     `json:"archivedUnverified"`
		Obstacles          []string `json:"obstacles"`
	} `json:"providers"`
}
type daemonData struct {
	Active *bool     `json:"active"`
	Last   time.Time `json:"lastTick"`
	Error  string    `json:"error"`
}
type warmData struct {
	Ready       *int      `json:"ready"`
	Target      *int      `json:"target"`
	Max         int       `json:"maxMachines"`
	Occupied    int       `json:"occupied"`
	Starting    int       `json:"starting"`
	Working     int       `json:"working"`
	Unproven    int       `json:"unproven"`
	Blockers    []string  `json:"blockers"`
	NextAttempt time.Time `json:"nextAttemptAt"`
}
type transportItem struct {
	Status string `json:"status"`
	Reason string `json:"reason"`
	Record *struct {
		ID          string `json:"requestId"`
		Destination struct {
			Name       string `json:"name"`
			Generation int    `json:"generation"`
		} `json:"destination"`
		Claimed  time.Time `json:"claimedAt"`
		State    string    `json:"state"`
		Remote   string    `json:"remote"`
		Cancel   string    `json:"cancel"`
		Receipts []struct {
			At time.Time `json:"at"`
		} `json:"receipts"`
	} `json:"record"`
}
type meshReady struct {
	Cuts    map[string]string `json:"pendingCuts"`
	Reasons []string          `json:"reasons"`
}
type poolData struct {
	Pool    string `json:"pool"`
	Members []struct {
		Name     string   `json:"name"`
		Blockers []string `json:"blockers"`
	} `json:"members"`
	Target string `json:"target"`
}

// readings holds only what this run proved. A nil field was not read.
type readings struct {
	sources    map[string]*Source
	order      []string
	status     *statusData
	operations map[string]operation
	missing    map[string]bool // operations the store no longer knows
	cloud      *cloudData
	daemon     *daemonData
	warm       *warmData
	transport  []transportItem
	mesh       *meshReady
	pools      map[string]*poolData
}

func (r *readings) source(name string) *Source {
	s := r.sources[name]
	if s == nil {
		s = &Source{Name: name, Status: sourceSkipped}
		r.sources[name] = s
		r.order = append(r.order, name)
	}
	return s
}

func (r *readings) ok(name string) bool {
	s := r.sources[name]
	return s != nil && s.Status == sourceOK
}

type capped struct {
	buf  bytes.Buffer
	over bool
}

func (w *capped) Write(b []byte) (int, error) {
	if w.buf.Len()+len(b) > maxOutput {
		w.over = true
		return 0, io.ErrShortWrite
	}
	return w.buf.Write(b)
}

// environment passes what the CLI needs to find its own configuration. Keys
// of the calling agent, such as a CPA pool key, never reach the child.
func environment() []string {
	var out []string
	for _, kv := range os.Environ() {
		k, _, _ := strings.Cut(kv, "=")
		if slices.Contains([]string{"HOME", "PATH", "TMPDIR", "USER", "LOGNAME", "LANG", "LC_ALL", "SSH_AUTH_SOCK"}, k) ||
			strings.HasPrefix(k, "FLEET_") || strings.HasPrefix(k, "AGENT_HOME_") {
			out = append(out, kv)
		}
	}
	return append(out, "PYTHONDONTWRITEBYTECODE=1")
}

// read runs one CLI query and returns its data, or a code that explains why it
// proves nothing. Diagnostics on stderr are discarded: they may be private.
func (o options) read(ctx context.Context, data any, args ...string) (time.Time, string) {
	ctx, cancel := context.WithTimeout(ctx, o.timeout)
	defer cancel()
	args = append(slices.Clone(args), "--json")
	if o.simulate {
		args = append(args, "--simulate")
	}
	cmd := exec.CommandContext(ctx, o.fleet, args...)
	cmd.Env = environment()
	cmd.Cancel = func() error { return cmd.Process.Signal(syscall.SIGTERM) }
	cmd.WaitDelay = 2 * time.Second
	var out capped
	cmd.Stdout = &out
	start := time.Now()
	err := cmd.Run()
	var exit *exec.ExitError
	switch {
	case ctx.Err() != nil:
		return time.Time{}, "timeout"
	case out.over:
		return time.Time{}, "output_too_large"
	case err != nil && (!errors.As(err, &exit) || !exit.Exited()):
		if exit != nil {
			return time.Time{}, "terminated"
		}
		return time.Time{}, "fleet_unavailable"
	case out.buf.Len() == 0:
		return time.Time{}, "no_output"
	}
	var e envelope
	if !jsoncheck.Unique(out.buf.Bytes()) || json.Unmarshal(out.buf.Bytes(), &e) != nil {
		return time.Time{}, "invalid_output"
	}
	if e.Version != 1 {
		return time.Time{}, "unsupported_version"
	}
	if e.Status == "error" || len(e.Data) == 0 || string(e.Data) == "null" {
		if len(e.Reasons) > 0 && e.Reasons[0].Code != "" {
			return time.Time{}, code(e.Reasons[0].Code)
		}
		return time.Time{}, "no_data"
	}
	if e.Status == "" || e.Status == "ok" && err != nil {
		return time.Time{}, "invalid_output"
	}
	// A cached or replayed answer must not close an alert.
	if e.At.Before(start.Add(-clockSkew)) || e.At.After(time.Now().Add(clockSkew)) {
		return time.Time{}, "stale_reading"
	}
	if json.Unmarshal(e.Data, data) != nil {
		return time.Time{}, "unexpected_format"
	}
	return e.At.UTC(), ""
}

func (s *Source) done(at time.Time, why string) bool {
	s.Observed, s.Reason, s.Status = at, why, sourceOK
	if why != "" {
		s.Status = sourceFailed
	}
	return why == ""
}

// collect reads every requested source once. A failure in one never hides the
// others and is never turned into an empty reading.
func (o options) collect(ctx context.Context, prev state) *readings {
	r := &readings{sources: map[string]*Source{}, operations: map[string]operation{}, missing: map[string]bool{}, pools: map[string]*poolData{}}
	var wg sync.WaitGroup
	// Each reader touches only its own source, resolved before it starts.
	query := func(name string, keep func(s *Source, at time.Time, why string), data any, args ...string) {
		s := r.source(name)
		wg.Add(1)
		go func() {
			defer wg.Done()
			at, why := o.read(ctx, data, args...)
			keep(s, at, why)
		}()
	}
	status, cloud, daemon, warm := &statusData{}, &cloudData{}, &daemonData{}, &warmData{}
	query("status", func(s *Source, at time.Time, why string) {
		if why == "" && (status.Machines == nil || status.Jobs == nil || status.Operations == nil || status.Mesh == nil) {
			why = "unexpected_format"
		}
		if s.done(at, why) {
			r.status, s.records = status, len(status.Jobs)
		}
	}, status, "status")
	args := []string{"doctor", "cloud"}
	if o.file != "" {
		args = append(args, "--file", o.file)
	}
	if o.profile != "" {
		args = append(args, "--profile", o.profile)
	}
	r.source("operations")
	query("cloud", func(s *Source, at time.Time, why string) {
		if why == "" && (cloud.Budget == nil || cloud.Reserved == nil || cloud.Providers == nil) {
			why = "unexpected_format"
		}
		if s.done(at, why) {
			r.cloud = cloud
		}
	}, cloud, args...)
	query("daemon", func(s *Source, at time.Time, why string) {
		if why == "" && daemon.Active == nil {
			why = "unexpected_format"
		} else if why == "" && daemon.Error != "" {
			why = code(daemon.Error)
		}
		if s.done(at, why) {
			r.daemon = daemon
		}
	}, daemon, "daemon", "status")
	query("warm", func(s *Source, at time.Time, why string) {
		if why == "" && (warm.Ready == nil || warm.Target == nil) {
			why = "unexpected_format"
		}
		if s.done(at, why) {
			r.warm = warm
		}
	}, warm, "warm", "status")
	var items []transportItem
	r.source("transport")
	if !o.simulate { // the transport has no simulated state
		query("transport", func(s *Source, at time.Time, why string) {
			for _, it := range items {
				if it.Record == nil || !idRE.MatchString(it.Record.ID) {
					why = "unexpected_format"
				}
			}
			if s.done(at, why) {
				r.transport, s.records = items, len(items)
			}
		}, &items, "transport", "list")
	}
	r.source("mesh")
	if o.mesh {
		ready := &meshReady{}
		query("mesh", func(s *Source, at time.Time, why string) {
			if why == "" && ready.Cuts == nil {
				why = "unexpected_format"
			} else if why == "" && slices.Contains(ready.Reasons, "cpa_status_unreadable") {
				why = "cpa_status_unreadable"
			}
			if s.done(at, why) {
				r.mesh = ready
			}
		}, ready, "mesh", "ready")
	}
	var mu sync.Mutex
	for _, name := range o.pools {
		p := &poolData{}
		query("pool:"+name, func(s *Source, at time.Time, why string) {
			if why == "" && (p.Pool != name || p.Members == nil) {
				why = "unexpected_format"
			}
			if s.done(at, why) {
				mu.Lock()
				r.pools[name] = p
				mu.Unlock()
			}
		}, p, "pool", "status", name)
	}
	wg.Wait()
	o.classify(r, prev)
	o.operations(ctx, r, prev)
	return r
}

// classify separates "not in use here" from "could not be read". The policy
// loaded for `status`, so the same refusal elsewhere has a narrower meaning.
func (o options) classify(r *readings, prev state) {
	if s := r.sources["warm"]; s.Reason == "invalid_policy" && r.status != nil {
		s.Status, s.Reason = sourceNotConfigured, ""
	}
	if s := r.sources["cloud"]; s.Reason == "invalid_policy" && r.status != nil {
		s.Status, s.Reason = sourceUnsupported, "replicated_or_remote_manager"
	}
	if s := r.sources["transport"]; s.Reason == "home_missing" {
		if prev.open("transport") {
			s.Reason = "journal_disappeared"
		} else {
			s.Status, s.Reason = sourceNotConfigured, ""
		}
	}
}

// operations asks for each pending operation, and for each one that an open
// alert still names. An operation leaves the queue only with a final receipt.
func (o options) operations(ctx context.Context, r *readings, prev state) {
	s := r.sources["operations"]
	if r.status == nil {
		s.Status, s.Reason = sourceFailed, "status_unavailable"
		return
	}
	ids := []string{}
	for id := range r.status.Operations {
		ids = append(ids, id)
	}
	for _, a := range prev.Alerts {
		if id := a.Evidence.Operation; id != "" && a.State != stateResolved && a.Source == "operations" && !slices.Contains(ids, id) {
			ids = append(ids, id)
		}
	}
	// Uncertain work first, in case the limit is reached.
	slices.SortFunc(ids, func(a, b string) int {
		if x, y := r.status.Operations[a] == "uncertain", r.status.Operations[b] == "uncertain"; x != y {
			if x {
				return -1
			}
			return 1
		}
		return strings.Compare(a, b)
	})
	s.Status, s.Observed = sourceOK, r.sources["status"].Observed
	for i, id := range ids {
		var op operation
		why := "too_many_operations"
		var at time.Time
		if i < maxOperations {
			why = "invalid_identifier"
			if idRE.MatchString(id) {
				at, why = o.read(ctx, &op, "operation", "get", id)
			}
		}
		if why == "not_found" {
			r.missing[id] = true
			continue
		}
		if why == "" && (op.ID != id || op.Status == "") {
			why = "unexpected_format"
		}
		if why != "" {
			s.done(time.Time{}, why)
			return
		}
		s.Observed = at
		r.operations[id] = op
	}
}

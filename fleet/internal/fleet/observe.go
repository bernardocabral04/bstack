package fleet

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"time"

	"fleet/executor"
	"fleet/internal/jsoncheck"
)

type Observation struct {
	At               time.Time `json:"observedAt"`
	Machine          string    `json:"machine"`
	Host             string    `json:"host"`
	Environment      string    `json:"environment"`
	Matches          bool      `json:"environment_matches"`
	Cores            int       `json:"cores"`
	Load             float64   `json:"load"`
	RAM              float64   `json:"ram_gib"`
	Available        float64   `json:"available_gib"`
	Disk             float64   `json:"disk_free_gib"`
	Jobs             int       `json:"heavy_jobs"`
	Blockers         []string  `json:"blockers"`
	Git              string    `json:"git,omitempty"`
	Heavy            bool      `json:"heavy"`
	Revision         string    `json:"agent_home,omitempty"`
	PoolAdmission    int       `json:"pool_admission,omitempty"`
	PoolVerification int       `json:"pool_verification,omitempty"`
	PoolOutputDrain  int       `json:"pool_output_drain,omitempty"`
	probeIssue       executor.ProbeIssue
	probeTimeout     executor.ProbeTimeout
}

// Neither a worker nor a saved snapshot can supply these hints.
func (o Observation) ProbeIssue() executor.ProbeIssue     { return o.probeIssue }
func (o Observation) ProbeTimeout() executor.ProbeTimeout { return o.probeTimeout }

// A missing measurement must not silently become zero load or zero running jobs.
// Reject incomplete probes independently so an urgent local fallback can still work.
func (o *Observation) UnmarshalJSON(b []byte) error {
	type wire Observation
	v := wire{Load: -1, Available: -1, Disk: -1, Jobs: -1}
	if err := json.Unmarshal(b, &v); err != nil {
		return err
	}
	*o = Observation(v)
	return nil
}

// A snapshot is data only. It never selects a program or initiates a live probe.
type Snapshot struct {
	Inventory
	Observations map[string]Observation `json:"observations"`
}

func Replay(path string) (Snapshot, error) {
	var s Snapshot
	if err := readJSON(path, &s); err != nil {
		return s, err
	}
	return s, s.validate()
}

func output(timeout time.Duration, program string, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, program, args...)
	cmd.WaitDelay = time.Second
	return cmd.Output()
}

// A local measurement and an SSH measurement use the same worker protocol.
// Never retry a failed request using a different transport.
func (i Inventory) Inspect(home, name, source string) Observation {
	return i.inspect(context.Background(), home, name, source)
}

func (i Inventory) inspect(ctx context.Context, home, name, source string) Observation {
	if ctx.Err() != nil {
		return Observation{}
	}
	start := time.Now().UTC()
	inv, err := i.ExecutionInventory()
	if err != nil || inv.Local == "" {
		return Observation{}
	}
	worker, err := RemoteWorker(source == SourceAgentHome)
	if err != nil {
		return Observation{}
	}
	cfg := executor.Config{Home: home, Inventory: inv, RemoteWorker: worker}
	if ctx.Done() != nil {
		cfg.Transport = executor.InspectionTransport(ctx, worker)
	}
	e, err := executor.New(cfg)
	if err != nil {
		return Observation{}
	}
	b, err := e.Call(name, "inspect", nil)
	var o Observation
	if err != nil || !jsoncheck.Unique(b) || json.Unmarshal(b, &o) != nil {
		if name == inv.Local {
			return Observation{}
		}
		issue, timeout := executor.ProbeFailure(err)
		return Observation{Machine: name, probeIssue: issue, probeTimeout: timeout}
	}
	o.At = start
	if name != inv.Local && i.Check(name, o, start) == "unconfirmed" {
		return Observation{Machine: name, probeIssue: executor.WorkerReply}
	}
	return o
}

func RemoteWorker(compat bool) (string, error) {
	switch os.Getenv("FLEET_REMOTE_WORKER") {
	case "":
		if compat {
			return executor.AgentHomeWorker, nil
		}
		return executor.NativeWorker, nil
	case "agent-home":
		return executor.AgentHomeWorker, nil
	case "native":
		return executor.NativeWorker, nil
	default:
		return "", fmt.Errorf("FLEET_REMOTE_WORKER inválido")
	}
}

const MaxAge = time.Minute

// Check rejects missing proof before looking at capacity. Never expose raw SSH errors.
func (i Inventory) Check(name string, o Observation, now time.Time) string {
	m, ok := i.Machines[name]
	if !ok {
		return "unknown_machine"
	}
	if o.At.IsZero() || o.Host == "" || o.Environment == "" || o.Blockers == nil {
		return "unconfirmed"
	}
	if o.Machine != name || o.Host != m.Host || o.Environment != m.Environment || !o.Matches {
		return "identity_mismatch"
	}
	if o.At.After(now) || now.Sub(o.At) > MaxAge {
		return "stale_observation"
	}
	if o.Cores <= 0 || o.RAM <= 0 || o.Load < 0 || o.Available < 0 || o.Disk < 0 || o.Jobs < 0 {
		return "unconfirmed"
	}
	return ""
}

// Package control owns the local coordinator. No external operation runs inside
// a SQLite transaction. One durable intent precedes each provider call.
package control

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"time"

	"fleet/internal/profile"
	"fleet/internal/store"
)

var (
	nameRE      = regexp.MustCompile("^[a-z0-9][a-z0-9-]{0,62}$")
	idRE        = regexp.MustCompile("^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}$")
	targetRE    = regexp.MustCompile("^([a-zA-Z0-9_][a-zA-Z0-9_.-]{0,31}@)?[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$")
	ErrInput    = errors.New("invalid_arguments")
	ErrConflict = errors.New("request_conflict")
	ErrMissing  = errors.New("not_found")
	ErrBusy     = errors.New("operation_in_progress")
	ErrPolicy   = errors.New("invalid_policy")
	ErrState    = errors.New("invalid_state")
	// ErrIdentity is a conflict in which the document does name the resource of
	// this generation, but the manager never learned its environment.
	ErrIdentity = fmt.Errorf("identity_incomplete: %w", ErrConflict)
	// ErrEarlyRelease is a conflict in which only the stated release time is
	// wrong: it precedes the retirement of this generation.
	ErrEarlyRelease = fmt.Errorf("release_before_retirement: %w", ErrConflict)
)

func NewID() string {
	var b [12]byte
	if _, err := rand.Read(b[:]); err != nil {
		panic(err)
	}
	return hex.EncodeToString(b[:])
}
func hash(v any) string {
	b, err := json.Marshal(v)
	if err != nil {
		panic(err)
	}
	return fmt.Sprintf("%x", sha256.Sum256(b))
}

type Endpoint struct {
	Name          string `json:"name"`
	Generation    int    `json:"generation"`
	Provider      string `json:"provider"`
	ExternalID    string `json:"externalId"`
	EnvironmentID string `json:"environmentId"`
	Port          int    `json:"port"`
}
type Machine struct {
	Endpoint
	Target        string          `json:"target,omitempty"`
	BootID        string          `json:"bootId,omitempty"`
	Profile       profile.Profile `json:"profile"`
	Phase         string          `json:"phase"`
	Reason        string          `json:"reason,omitempty"`
	Observed      time.Time       `json:"observedAt"`
	Cost          int             `json:"costCents"`
	Managed       bool            `json:"managed"`
	PresenceUntil *time.Time      `json:"presenceUntil,omitempty"`
}
type Link struct {
	CancellationPending bool      `json:"cancellationPending,omitempty"`
	RenewalLimited      bool      `json:"renewalLimited,omitempty"`
	Source              Endpoint  `json:"source"`
	Destination         Endpoint  `json:"destination"`
	Scope               string    `json:"scope"`
	Verified            bool      `json:"verified"`
	Checked             time.Time `json:"checkedAt"`
	Expires             time.Time `json:"expiresAt"`
}
type Request struct {
	// Task is the exact approved revision check. Without it, a turn runs the
	// historical fixed task and keeps its original fingerprint.
	Task *RevisionCheck `json:"task,omitempty"`

	ArdiaPolicy    string `json:"ardiaPolicy,omitempty"`
	WakePolicy     string `json:"wakePolicy,omitempty"`
	DispatchPolicy string `json:"dispatchPolicy,omitempty"`
	JobID          string `json:"jobId,omitempty"`
	JobIntent      string `json:"jobIntent,omitempty"`
	ID             string `json:"requestId"`
	Action         string `json:"action"`
	Name           string `json:"name,omitempty"`
	Provider       string `json:"provider,omitempty"`
	Target         string `json:"target,omitempty"`
	Generation     int    `json:"generation,omitempty"`
	Profile        string `json:"profile,omitempty"`
	File           string `json:"-"`
	Fault          string `json:"fault,omitempty"`
}
type Plan struct {
	BunProjectSHA256 string `json:"bunProjectSha256,omitempty"`
	Request
	Resolved  profile.Profile     `json:"resolved"`
	Steps     []string            `json:"steps"`
	Obstacles []string            `json:"obstacles"`
	Warnings  []string            `json:"warnings"`
	Cost      int                 `json:"costCents"`
	CostKnown bool                `json:"costKnown"`
	CostBasis string              `json:"costBasis,omitempty"`
	Excluded  map[string][]string `json:"excluded,omitempty"`
	// Only a preview limited to existing targets can explain a refusal.
	// This includes target-only grants without a dedicated fallback.
	Reuse *ReuseExclusions `json:"reuseExclusions,omitempty"`
}
type Event struct {
	At     time.Time `json:"at"`
	Stage  string    `json:"stage"`
	Status string    `json:"status"`
	Reason string    `json:"reason,omitempty"`
}
type Operation struct {
	Workload         string            `json:"workload,omitempty"`
	Retirement       *retirementRecord `json:"retirement,omitempty"`
	BootChanged      bool              `json:"bootChanged,omitempty"`
	AutomaticProbe   bool              `json:"automaticProbe,omitempty"`
	DispatchIdentity string            `json:"dispatchIdentity,omitempty"`
	Plan
	Fingerprint  string          `json:"fingerprint"`
	Status       string          `json:"status"`
	Stage        string          `json:"stage"`
	Reason       string          `json:"reason,omitempty"`
	Created      time.Time       `json:"createdAt"`
	Events       []Event         `json:"events"`
	Index        int             `json:"step"`
	Checked      map[string]bool `json:"checked,omitempty"`
	DeferredCuts map[string]bool `json:"deferredCuts,omitempty"`
	FaultUsed    bool            `json:"faultUsed,omitempty"`
	Epoch        uint64          `json:"epoch,omitempty"`
	Receipt      *receipt        `json:"receipt,omitempty"`
	Pending      *Call           `json:"pending,omitempty"`
	Ticket       string          `json:"ticket,omitempty"`
	Until        time.Time       `json:"until"`
}

func (o *Operation) set(status, reason string, at time.Time) {
	o.Status = status
	o.Reason = reason
	if status != "running" {
		o.Ticket = ""
	}
	n := len(o.Events)
	if n == 0 || o.Events[n-1].Status != status || o.Events[n-1].Reason != reason || o.Events[n-1].Stage != o.Stage {
		o.Events = append(o.Events, Event{at, o.Stage, status, reason})
	}
}

type State struct {
	Diagnostics map[string]*DiagnosticRecord `json:"diagnostics,omitempty"` // isolated diagnostic manager only
	Migrations  map[string]MigrationLease    `json:"migrations,omitempty"`
	Jobs        map[string]Job               `json:"jobs,omitempty"`
	Mirror      *mirror                      `json:"mirror,omitempty"`
	Leadership  Leadership                   `json:"leadership"`
	Inferences  map[string]string            `json:"inferences,omitempty"` // hashed original runs -> immutable intent
	Version     int                          `json:"version"`
	Simulated   bool                         `json:"simulated"`
	Machines    map[string]*Machine          `json:"machines"`
	Generations map[string]int               `json:"generations"`
	Operations  map[string]*Operation        `json:"operations"`
	Links       map[string]Link              `json:"links"`
	Heartbeat   time.Time                    `json:"heartbeat"`
	Owner       string                       `json:"owner,omitempty"`
}
type Engine struct {
	diagnosticRelease string
	reload            func() (*Engine, error) // policy of an isolated manager
	verify            func(context.Context, Diagnostic) DiagnosticResult
	watchReady        func() error
	leader            *grant
	livePolicy        bool
	Path              string
	Simulated         bool
	Policy            Policy
	Now               func() time.Time
	Invoke            func(context.Context, Call) Reply
}

func (e *Engine) now() time.Time {
	if e.Now != nil {
		return e.Now().UTC()
	}
	return time.Now().UTC()
}
func (e *Engine) decode(b []byte) (*State, error) {
	s := &State{Version: 1, Simulated: e.Simulated, Machines: map[string]*Machine{}, Generations: map[string]int{}, Operations: map[string]*Operation{}, Links: map[string]Link{}}
	if len(b) > 0 {
		var v State
		if json.Unmarshal(b, &v) != nil {
			return nil, ErrState
		}
		if v.Version != v.schemaVersion() || !v.validJobs() || v.Simulated != e.Simulated || v.Machines == nil || v.Operations == nil || v.Generations == nil || v.Links == nil {
			return nil, ErrState
		}
		for key, m := range v.Machines {
			if m == nil || key != m.Name || m.Generation != v.Generations[key] || !nameRE.MatchString(key) {
				return nil, ErrState
			}
		}
		for key, o := range v.Operations {
			if o == nil || !v.validReservation(o) || o.Task != nil && !o.Task.valid() || key != o.ID || o.Index < 0 || o.Index > len(o.Steps) || o.Receipt != nil && (o.Pending == nil || o.Status != "running" || o.Ticket == "") {
				return nil, ErrState
			}
		}
		for _, o := range v.Operations {
			if o.Retirement != nil && !o.Retirement.valid(&v, o) {
				return nil, ErrState
			}
		}
		if !v.validMigrations() {
			return nil, ErrState
		}
		s = &v
	}
	if e.remoteManager() || s.Leadership.ID != "" && (e.Policy.Manager == nil || s.Leadership.ID != e.Policy.Manager.ID) {
		return nil, ErrPolicy
	}
	if !e.validDiagnostics(s) {
		return nil, ErrPolicy
	}
	if s.Mirror != nil {
		r := e.Policy.Replica
		if r == nil || e.Policy.Manager == nil || s.Mirror.ID != r.ID || s.Mirror.Site != r.Site || s.Mirror.Revision == 0 || s.Leadership.ID != e.Policy.Manager.ID || (s.Mirror.Promoted && r.Site != "reserve") || (s.Mirror.Pending && r.Site != "source") {
			return nil, ErrPolicy
		}
	}
	return s, nil
}
func (e *Engine) Read() (*State, error) {
	if e.source() {
		return e.readSource()
	}
	return e.readLocal(context.Background())
}
func (e *Engine) readLocal(ctx context.Context) (*State, error) {
	if e.source() {
		return nil, ErrPolicy
	}
	raw, err := store.ReadContext(ctx, e.Path)
	if err != nil {
		return nil, err
	}
	s, err := e.decode(raw)
	if err == nil && e.Policy.Replica != nil && s.Mirror == nil {
		return nil, ErrMissing
	}
	return s, err
}
func (e *Engine) update(fn func(*State) error) error {
	return e.commit(fn, false, false)
}
func (e *Engine) commit(fn func(*State) error, seed, promote bool) error {
	if err := os.MkdirAll(filepath.Dir(filepath.Dir(e.Path)), 0700); err != nil {
		return err
	}
	if e.source() {
		return e.replicate(e.mutation(fn, seed, promote))
	}
	return store.Update(e.Path, e.mutation(fn, seed, promote))
}

func (e *Engine) mutation(fn func(*State) error, seed, promote bool) func([]byte) ([]byte, error) {
	return func(b []byte) ([]byte, error) {
		s, err := e.decode(b)
		if err != nil {
			return nil, err
		}
		if r := e.Policy.Replica; r != nil {
			if s.Mirror != nil && s.Mirror.Transition != nil {
				return nil, ErrBusy
			}
			if seed {
				if r.Site != "source" || s.Mirror != nil || s.Owner != "" {
					return nil, ErrConflict
				}
				for _, op := range s.Operations {
					if op.Status == "running" {
						return nil, ErrBusy
					}
				}
			} else if s.Mirror == nil {
				return nil, ErrMissing
			} else if r.Site == "reserve" && !s.Mirror.Promoted {
				if !promote {
					return nil, ErrBusy
				}
				s.Mirror.Promoted = true
				// The old authority cannot deliver further receipts after the fence.
				// Inspect unknown effects; never trust a deadline from its wall clock.
				for _, op := range s.Operations {
					if op.Status == "running" && op.Pending != nil && op.Receipt == nil {
						op.Until = time.Time{}
					}
				}
			}
		}
		if e.leader != nil && !e.leader.matches(s) {
			return nil, ErrConflict
		}
		if m := e.Policy.Manager; m != nil && s.Leadership.ID == "" {
			if s.Owner != "" {
				return nil, ErrBusy
			}
			for _, op := range s.Operations {
				if op.Status == "running" {
					return nil, ErrBusy
				}
			}
			s.Leadership.ID = m.ID
		}
		s.expireMigrations(e.now().Unix())
		if err = fn(s); err != nil {
			return nil, err
		}
		e.releaseReservations(s)
		s.Version = s.schemaVersion()
		return json.Marshal(s)
	}
}

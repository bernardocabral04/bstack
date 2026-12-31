package control

import (
	"encoding/json"
	"io"
	"maps"
	"regexp"
	"slices"
)

var migrationJob = regexp.MustCompile("^[a-zA-Z0-9][a-zA-Z0-9:_.%-]{0,191}$")

type migrationLimits struct {
	Machines int `json:"machines"`
	Creates  int `json:"creates"`
	Cost     int `json:"costCents"`
	Seconds  int `json:"leaseSeconds"`
}

type migrationRequest struct {
	Version    int              `json:"version"`
	Op         string           `json:"op"`
	ID         string           `json:"requestId"`
	Job        string           `json:"job"`
	Generation int              `json:"generation"`
	Attempt    int              `json:"attempt,omitempty"`
	Profile    string           `json:"profile,omitempty"`
	Machines   []string         `json:"machines"`
	Exclude    []string         `json:"exclude,omitempty"`
	Limits     *migrationLimits `json:"limits,omitempty"`
	Confirm    string           `json:"confirmedStoppedIdentity,omitempty"`
}

type migrationMachine struct {
	Name     string `json:"name"`
	Identity string `json:"identity"`
}

// Only the hashes and the exact destination are replicated. The thread and its
// contents belong to the continuity receiver, never the management database.
type MigrationLease struct {
	Binding string           `json:"binding"`
	Owner   string           `json:"owner"`
	Machine migrationMachine `json:"machine"`
	Target  string           `json:"target,omitempty"`
	State   string           `json:"state"`
	Expires int64            `json:"expiresAt,omitempty"`
	Reason  string           `json:"reason,omitempty"`
}

func (l MigrationLease) active() bool { return l.State == "held" || l.State == "committed" }

func (s *State) expireMigrations(now int64) {
	for id, l := range s.Migrations {
		if l.State == "held" && l.Expires <= now {
			l.State, l.Reason = "released", "lease_expired"
			s.Migrations[id] = l
		}
	}
}

func (s *State) validMigrations() bool {
	used, owners := map[string]bool{}, map[string]bool{}
	for id, l := range s.Migrations {
		if !journalHash.MatchString(id) || !journalHash.MatchString(l.Owner) || !journalHash.MatchString(l.Binding) {
			return false
		}
		if !l.active() {
			if l.State != "released" && l.State != "refused" {
				return false
			}
			continue
		}
		m := s.Machines[l.Machine.Name]
		if m == nil || l.Expires <= 0 || !journalHash.MatchString(l.Machine.Identity) || l.Target != migrationTarget(m) || owners[l.Owner] || used[l.Machine.Name] {
			return false
		}
		for _, j := range s.Jobs {
			if j.Name == m.Name && j.active() {
				return false
			}
		}
		owners[l.Owner], used[l.Machine.Name] = true, true
	}
	return true
}

func migrationTarget(m *Machine) string {
	return hash([]any{jobIdentity(m, ""), m.Provider, m.Profile.Digest})
}

func (q migrationRequest) valid() bool {
	if q.Version != 1 || !journalHash.MatchString(q.ID) || !migrationJob.MatchString(q.Job) || q.Generation < 2 || q.Generation > 2147483647 {
		return false
	}
	if q.Op != "acquire" {
		return q.Attempt == 0 && q.Limits == nil && q.Profile == "" && q.Machines == nil && q.Exclude == nil &&
			((q.Op == "status" || q.Op == "commit" || q.Op == "release") && q.Confirm == "" || q.Op == "finish" && journalHash.MatchString(q.Confirm))
	}
	l := q.Limits
	if !nameRE.MatchString(q.Profile) || q.Confirm != "" || q.Attempt < 1 || q.Attempt > 5 || l == nil || l.Machines != 1 || l.Seconds < 300 || l.Seconds > 86400 || l.Creates < 0 || l.Creates > 1 || l.Cost < 0 || l.Cost > 1000000000 || q.Machines != nil && len(q.Machines) == 0 {
		return false
	}
	for _, group := range [][]string{q.Machines, q.Exclude} {
		if len(group) > 100 {
			return false
		}
		for i, name := range group {
			if !nameRE.MatchString(name) || slices.Contains(group[:i], name) {
				return false
			}
		}
	}
	return true
}

func (e *Engine) migrationApproved(s *State, m *Machine, identity string) bool {
	w := e.Policy.Workloads
	return m != nil && m.Phase == "ready" && identity != "" && w.MigrationTargets[m.Name] == identity && m.Profile.Server == "required" &&
		m.Provider != "openai" && e.profileApproved(s, m) && w.granted(Job{Mode: "thread", JobReply: JobReply{JobIdentity: jobIdentity(m, "")}}) &&
		e.warmReusable(s, m) && e.warmClaim(s, m) == ""
}

// This broker only reserves existing T3 destinations. Creation ceilings in a
// request are upper bounds, never a grant to buy a new machine.
func (e *Engine) reserveMigration(q migrationRequest) (MigrationLease, error) {
	if !q.valid() {
		return MigrationLease{}, ErrInput
	}
	var result MigrationLease
	owner := hash([]any{q.Job, q.Generation})
	err := e.update(func(s *State) error {
		l, exists := s.Migrations[q.ID]
		if exists && (l.Owner != owner || q.Op == "acquire" && l.Binding != hash(q)) {
			return ErrConflict
		}
		if !exists {
			if q.Op != "acquire" {
				return ErrMissing
			}
			l = MigrationLease{Owner: owner, Binding: hash(q), State: "refused", Reason: "no_eligible_destination"}
			for _, other := range s.Migrations {
				if other.Owner == owner && other.active() {
					return ErrBusy
				}
			}
			for _, name := range slices.Sorted(maps.Keys(e.Policy.Workloads.MigrationTargets)) {
				m := s.Machines[name]
				if q.Machines != nil && !slices.Contains(q.Machines, name) || slices.Contains(q.Exclude, name) {
					continue
				}
				identity := e.Policy.Workloads.MigrationTargets[name]
				if !e.migrationApproved(s, m, identity) || s.heldForAnotherJob(m, "") || !e.jobEligible(s, m, q.Profile) {
					continue
				}
				l.State, l.Reason, l.Machine, l.Target, l.Expires = "held", "", migrationMachine{name, identity}, migrationTarget(m), e.now().Unix()+int64(q.Limits.Seconds)
				break
			}
			if !e.admissionPolicyCurrent(s) {
				return ErrPolicy
			}
		}
		switch q.Op {
		case "commit":
			if l.State == "held" {
				if !e.admissionPolicyCurrent(s) {
					return ErrPolicy
				}
				m := s.Machines[l.Machine.Name]
				if !e.migrationApproved(s, m, l.Machine.Identity) || migrationTarget(m) != l.Target {
					l.State, l.Reason = "released", "approval_withdrawn"
				} else {
					l.State = "committed"
				}
			}
		case "release":
			if l.State == "held" {
				l.State = "released"
			}
		case "finish":
			if l.Machine.Identity != q.Confirm || l.State != "committed" && l.Reason != "confirmed_stopped" {
				return ErrConflict
			}
			l.State, l.Reason = "released", "confirmed_stopped"
		}
		if s.Migrations == nil {
			s.Migrations = map[string]MigrationLease{}
		}
		s.Migrations[q.ID] = l
		result = l
		return nil
	})
	return result, err
}

func ReserveMigration(in io.Reader, out io.Writer) error {
	const limit = 64 << 10
	raw, err := io.ReadAll(io.LimitReader(in, limit+1))
	var q migrationRequest
	if err != nil || len(raw) > limit || strict(raw, &q) != nil || !q.valid() {
		return ErrInput
	}
	e, err := Home(false)
	if err != nil {
		return err
	}
	l, err := e.reserveMigration(q)
	if err != nil {
		return err
	}
	reply := map[string]any{"version": 1, "requestId": q.ID, "job": q.Job, "generation": q.Generation, "state": l.State, "costCents": 0, "creates": 0}
	if l.active() {
		reply["machine"] = l.Machine
		reply["expiresAt"] = l.Expires
	}
	if l.Reason != "" {
		reply["reason"] = l.Reason
	}
	return json.NewEncoder(out).Encode(reply)
}

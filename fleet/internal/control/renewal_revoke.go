package control

import (
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"path/filepath"
	"slices"
	"time"

	"fleet/internal/profile"
)

// The T3 cut and the CPA cut are separate effects. Retiring a machine must
// complete both, at the destinations and at the issuer, and neither asks the
// retired machine for anything.
const (
	cpaRevoke    = "cpa-revoke"
	cpaPreflight = "cpa-preflight"
)

// The issuer refuses a retired generation for good. cpa_never_issued only says
// that it had issued nothing so far: a verifier still on its way could be
// answered after that reading, so the cut stays pending and is asked again.
var cpaCutFinal = []string{"cpa_revoked", "cpa_retired", "cpa_superseded"}

const cpaNeverIssued = "cpa_never_issued"

// cpaCut follows one generation from the moment the manager first sees it, so
// a machine that later leaves the inventory still has its grant withdrawn.
type cpaCut struct {
	Name          string    `json:"name"`
	Generation    int       `json:"generation"`
	EnvironmentID string    `json:"environmentId"`
	CPA           string    `json:"cpa"`
	Trusted       bool      `json:"trusted,omitempty"`
	Due           bool      `json:"due,omitempty"`
	Done          bool      `json:"done,omitempty"`
	Reason        string    `json:"reason,omitempty"`
	Request       string    `json:"requestId,omitempty"`
	Checked       time.Time `json:"checkedAt"`
	Next          time.Time `json:"nextAt"`
}

type cpaCuts struct {
	Version  int               `json:"version"`
	Machines map[string]cpaCut `json:"machines"` // name.generation
}

func cpaPath(e *Engine, name string) string { return filepath.Join(filepath.Dir(e.Path), name) }
func cutsPath(e *Engine) string             { return cpaPath(e, "cpa-revocation.json") }

func loadCuts(path string) (cpaCuts, error) {
	st := cpaCuts{Version: 1, Machines: map[string]cpaCut{}}
	b, err := readStatus(path)
	if err != nil || b == nil {
		return st, err
	}
	var kept cpaCuts // an emptied file must not read as "nothing pending"
	if strict(b, &kept) != nil || kept.Version != 1 || kept.Machines == nil {
		return st, ErrState
	}
	return kept, nil
}

// cpaRecords returns what the manager last wrote, for the readiness check.
func (e *Engine) cpaRecords() (renewalStatus, cpaCuts, error) {
	r := renewals{Path: cpaPath(e, "cpa-renewal.json")}
	grants, err := r.load()
	if err != nil {
		return grants, cpaCuts{}, err
	}
	cuts, err := loadCuts(cutsPath(e))
	return grants, cuts, err
}

// retired tells why a tracked generation must lose its CPA grant. A plain
// drain is not one: the grant is only left to expire, because revoking it
// would force a new generation.
func (e *Engine) retired(s *State, c cpaCut) string {
	m := s.Machines[c.Name]
	switch {
	case m == nil:
		return "machine_removed"
	case m.Generation != c.Generation:
		return "generation_replaced"
	case m.Phase == "cleanup_pending" || removal(s, c.Name, c.Generation):
		return "machine_leaving"
	case m.Phase == "quarantined":
		return "machine_quarantined"
	case c.Trusted && !e.allowed(m):
		return "approval_withdrawn"
	}
	return ""
}

// trackCuts adds the generations this pass can see. A listed machine that
// left before any pass is recovered from its own operations.
func (e *Engine) trackCuts(s *State, names []string, st cpaCuts) {
	for _, name := range names {
		c := cpaCut{Name: name}
		if m := s.Machines[name]; m != nil {
			c.Generation, c.EnvironmentID, c.CPA = m.Generation, m.EnvironmentID, m.Profile.CPA
			c.Trusted = c.EnvironmentID != "" && e.allowed(m)
		} else {
			c.Generation = s.Generations[name]
			for _, id := range slices.Sorted(maps.Keys(s.Operations)) {
				if o := s.Operations[id]; o.Name == name && o.Generation == c.Generation && o.Resolved.CPA != "" {
					c.CPA = o.Resolved.CPA
				}
			}
		}
		if c.Generation < 1 || c.CPA == "" {
			continue
		}
		key := fmt.Sprintf("%s.%d", name, c.Generation)
		if old, ok := st.Machines[key]; ok {
			if old.EnvironmentID == "" {
				old.EnvironmentID = c.EnvironmentID
			}
			old.Trusted = old.Trusted || c.Trusted
			c = old
		}
		st.Machines[key] = c
	}
}

// revocationPass withdraws the CPA grant of every retired generation. It runs
// before renewals, so a machine that is leaving is cut and never renewed. The
// issuer's answer is the only proof. Until it arrives the cut stays pending,
// whatever the state of the machine.
func (e *Engine) revocationPass(run context.Context, r *renewals, ttl time.Duration, held *confirmation) (bool, error) {
	if !e.meshSupports(cpaRevoke) {
		return false, nil
	}
	path := cutsPath(e)
	st, err := loadCuts(path)
	if err != nil {
		return false, fmt.Errorf("%w: %s", ErrRenewalBlocked, "revocation_status_unreadable")
	}
	s, err := e.readManager(run)
	if err != nil {
		if run.Err() != nil {
			return false, nil
		}
		return false, err
	}
	save := func() error {
		if saveStatus(path, st) != nil {
			return fmt.Errorf("%w: %s", ErrRenewalBlocked, "revocation_status_unwritable")
		}
		return nil
	}
	e.trackCuts(s, r.Names, st)
	open := false
	for _, key := range slices.Sorted(maps.Keys(st.Machines)) {
		c := st.Machines[key]
		if c.Done {
			// A confirmed cut is kept only while the generation could return.
			if s.Generations[c.Name] > c.Generation {
				delete(st.Machines, key)
			}
			continue
		}
		why := e.retired(s, c)
		if why == "" && !c.Due {
			continue
		}
		// Once due, always due: a later change of phase or approval does not
		// bring back a grant that was being withdrawn.
		now := e.now()
		if !c.Due {
			c.Due, c.Reason = true, why
		}
		if now.Before(c.Next) || run.Err() != nil || !held.fresh(ttl) {
			st.Machines[key] = c
			open = true
			continue
		}
		c.Request, c.Checked, c.Next = "cut-"+NewID(), now, now.Add(renewalRetry)
		st.Machines[key] = c
		if err := save(); err != nil {
			return open, err
		}
		reply := e.cpaCall(run, cpaRevoke, c)
		if !valid(reply) {
			reply = problem("uncertain", "invalid_receipt")
		}
		c.Checked, c.Reason = e.now(), reply.Reason
		c.Done = reply.Status == "ok" && reply.Verified && slices.Contains(cpaCutFinal, reply.Reason)
		if !c.Done && (reply.Status == "ok" && reply.Reason != cpaNeverIssued || reply.Reason == "") {
			c.Reason = "cpa_revoke_unconfirmed"
		}
		open = open || !c.Done
		st.Machines[key] = c
	}
	return open, save()
}

// cpaCutReady asks the adapter whether the issuer could cut this machine
// without passing through it.
func (e *Engine) cpaCutReady(ctx context.Context, m *Machine) string {
	if !e.meshSupports(cpaRevoke) {
		return "cpa_revocation_unsupported"
	}
	why := preflightProblem(e.cpaCall(ctx, cpaPreflight, cpaCut{Name: m.Name, Generation: m.Generation, EnvironmentID: m.EnvironmentID, CPA: m.Profile.CPA, Request: "ready-" + NewID()}))
	if why == "" || len(why) > 4 && why[:4] == "cpa_" {
		return why
	}
	return "cpa_" + why
}

// cpaCall sends the machine's name, generation and pool to the pinned mesh
// adapter, which reaches the issuer with the operator's own configuration.
func (e *Engine) cpaCall(ctx context.Context, action string, c cpaCut) Reply {
	if e.Invoke != nil {
		return e.Invoke(ctx, Call{Version: 1, Action: action, ID: c.Request, Endpoint: &Endpoint{Name: c.Name, Generation: c.Generation, EnvironmentID: c.EnvironmentID}, Profile: &profile.Profile{CPA: c.CPA}})
	}
	if e.Simulated {
		return problem("blocked", "adapter_not_approved")
	}
	input, err := json.Marshal(struct {
		Version       int    `json:"version"`
		Action        string `json:"action"`
		ID            string `json:"requestId"`
		Name          string `json:"name"`
		Generation    int    `json:"generation"`
		EnvironmentID string `json:"environmentId"`
		CPA           string `json:"cpa"`
	}{1, action, c.Request, c.Name, c.Generation, c.EnvironmentID, c.CPA})
	if err != nil {
		return problem("failed", "invalid_request")
	}
	return runPinned(ctx, e.Policy.Mesh, input)
}

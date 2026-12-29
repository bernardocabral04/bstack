package control

import (
	"context"
	"errors"
	"maps"
	"slices"
	"strings"
	"time"
)

const (
	// meshRetry spaces new attempts on a direction that gave no answer, so one
	// absent participant cannot use up the renewal window of the others.
	meshRetry = 5 * time.Minute
	// readyMargin is the shortest validity that still counts as ready. Renewal
	// starts at least two minutes before the end and the cut comes at one, so
	// a rotation in progress is not reported as a failure.
	readyMargin = 90 * time.Second
)

// retryDue reports whether a direction that failed may be tried again. A link
// that can still be saved is tried several times before its cutoff.
func retryDue(l Link, now time.Time) bool {
	wait := meshRetry
	if !l.CancellationPending {
		wait = min(wait, max(30*time.Second, l.Expires.Sub(l.Checked)/4))
	}
	return !now.Before(l.Checked.Add(wait))
}

// cutOrder puts first the cuts that take access away from the machine being
// retired. That machine can delay only the cuts it has to answer itself.
func cutOrder(s *State, name string) []string {
	keys := slices.Sorted(maps.Keys(s.Links))
	slices.SortStableFunc(keys, func(a, b string) int {
		first := func(k string) int {
			if s.Links[k].Source.Name == name {
				return 0
			}
			return 1
		}
		return first(a) - first(b)
	})
	return keys
}

// isolateEdge records a direction that did not reach a proven state and lets
// the operation go on with the others. It returns false for the outcomes that
// accept already handles. The adapter keeps its own journal, so asking again
// for a revocation or an unsettled rotation is safe.
func (e *Engine) isolateEdge(s *State, o *Operation, r Reply) bool {
	c, now := o.Pending, e.now()
	key := edgeKey(*c.Source, *c.Destination)
	l, known := s.Links[key]
	if r.Status == "ok" {
		switch {
		case !r.Verified || r.Reason == "verified_untracked_session":
			r = problem("uncertain", "unverified_link")
		case c.Action == "revoke":
			return false
		case c.Action == "renew" && !r.Expires.After(l.Expires):
			r = problem("blocked", "renewal_not_extended")
		case !r.Expires.After(now.Add(time.Minute)):
			r = problem("failed", "stale_link")
		default:
			return false
		}
	}
	if r.Reason == "" {
		r.Reason = "adapter_" + r.Status
	}
	if c.Action == "revoke" {
		l.Verified, l.CancellationPending, l.Checked = false, true, now
		s.Links[key] = l
		e.setAside(o, key, r.Reason)
		return true
	}
	mesh := isMesh(o.Action)
	if !mesh && r.Status != "uncertain" || c.Action == "renew" && r.Reason == "grant_limits_renewal" {
		return false
	}
	switch {
	case !known && r.Status == "uncertain":
		// A first link may have left a session behind. Cut it before trusting
		// this direction again.
		s.Links[key] = Link{Source: *c.Source, Destination: *c.Destination, Scope: c.Scope, CancellationPending: true, Checked: now, Expires: now}
	case !known:
	case c.Action == "renew" && r.Reason == "renewal_not_extended":
		// The session was proven, only its end did not move. Keep it to the cutoff.
		l.RenewalLimited = true
		s.Links[key] = l
	default:
		// A rotation without an answer is settled by asking for it again. Any
		// other failure goes back to a plain link, which proves what is there.
		l.Verified, l.Checked = false, now
		l.RenewalLimited = c.Action != "renew" || r.Status != "uncertain"
		s.Links[key] = l
	}
	if mesh {
		e.setAside(o, key, r.Reason)
		return true
	}
	// A machine's own operation stops here and can be resumed. Without a
	// pending call it no longer holds back the rest of the mesh.
	o.Pending = nil
	o.set("uncertain", r.Reason, now)
	return true
}

func (e *Engine) setAside(o *Operation, key, why string) {
	if o.DeferredCuts == nil {
		o.DeferredCuts = map[string]bool{}
	}
	o.DeferredCuts[key] = true
	o.Pending = nil
	if w := why + ":" + key; !slices.Contains(o.Warnings, w) {
		o.Warnings = append(o.Warnings, w)
	}
}

// waits reports whether a mesh pass must leave this direction for later. An
// overdue cut is retried one at a time, after every first cut and renewal.
func (e *Engine) waits(s *State, o *Operation, l Link) bool {
	if !isMesh(o.Action) || l.Scope == "" {
		return false
	}
	if l.CancellationPending {
		if o.Action == "mesh-verify" {
			// It cannot be proven while it waits for its cut, and the result
			// must say so instead of passing with one direction less.
			e.setAside(o, edgeKey(l.Source, l.Destination), "cancellation_unconfirmed")
			return true
		}
		return len(o.DeferredCuts) > 0 || !retryDue(l, e.now()) || o.Action == "mesh-reconcile" && len(e.Mesh(s)["renew"].([]string)) > 0
	}
	return o.Action != "mesh-verify" && !l.Verified && !retryDue(l, e.now())
}

// closeMesh ends a mesh pass that left directions aside. The links hold what
// is missing, so the operation is final and the next pass starts from them.
func (e *Engine) closeMesh(s *State, o *Operation) {
	if len(o.DeferredCuts) == 0 || !isMesh(o.Action) {
		return
	}
	why := "direction_failed"
	for k := range o.DeferredCuts {
		if s.Links[k].CancellationPending {
			why = "cancellation_unconfirmed"
		}
	}
	o.set("failed", why, e.now())
}

// repairAction chooses how to bring back an unproven link. Only an
// interrupted rotation is settled by asking for the renewal again.
func (e *Engine) repairAction(l Link, now time.Time) string {
	if l.Scope != "" && !l.Verified && !l.RenewalLimited && (e.Simulated || e.meshSupports("renew")) && l.Expires.After(now.Add(time.Minute)) {
		return "renew"
	}
	return "link"
}

// settleEdges releases operations that an interrupted or unanswered direction
// left open, including those written by earlier versions.
func (e *Engine) settleEdges() error {
	return e.update(func(s *State) error {
		for _, id := range slices.Sorted(maps.Keys(s.Operations)) {
			o := s.Operations[id]
			switch {
			case o.Status == "uncertain" && o.Pending != nil && o.Pending.Source != nil:
				e.isolateEdge(s, o, problem("uncertain", "interrupted"))
				if isMesh(o.Action) {
					e.closeMesh(s, o)
				} else {
					// Resuming the operation tries every cut again.
					o.DeferredCuts = nil
				}
			case isMesh(o.Action) && o.Pending == nil && (o.Status == "blocked" || o.Status == "uncertain"):
				o.set("failed", "superseded", e.now())
			}
		}
		return nil
	})
}

func openEdge(s *State) bool {
	for _, o := range s.Operations {
		if !terminal(o) && (o.Pending != nil && o.Pending.Source != nil || isMesh(o.Action)) {
			return true
		}
	}
	return false
}

// meshPass keeps every direction inside its validity. Expiry comes first,
// then renewal and repair. A direction that does not answer waits on its own
// and never holds back the expiry or the renewal of another.
func (e *Engine) meshPass(ctx context.Context) error {
	s, err := e.Read()
	if err != nil {
		return err
	}
	for _, o := range s.Operations {
		if !terminal(o) && o.Status != "queued" && o.Status != "running" && (isMesh(o.Action) || o.Pending != nil && o.Pending.Source != nil) {
			if err = e.settleEdges(); err != nil {
				return err
			}
			if s, err = e.Read(); err != nil {
				return err
			}
			break
		}
	}
	if openEdge(s) {
		return nil
	}
	now := e.now()
	submit := func(kind, action string) error {
		_, err := e.Submit(ctx, Request{ID: kind + NewID(), Action: action, Name: "mesh"}, false)
		if errors.Is(err, ErrBusy) {
			return nil
		}
		return err
	}
	due := false
	for _, l := range s.Links {
		if !l.Expires.After(now.Add(time.Minute)) && !l.CancellationPending {
			return submit("expire-", "mesh-expire")
		}
		due = due || l.CancellationPending && retryDue(l, now)
	}
	mesh := e.Mesh(s)
	if len(mesh["renew"].([]string)) > 0 {
		return submit("mesh-", "mesh-reconcile")
	}
	recent := false
	for _, o := range s.Operations {
		if o.Action == "mesh-reconcile" && o.Status == "failed" && len(o.Events) > 0 && now.Before(o.Events[len(o.Events)-1].At.Add(meshRetry)) {
			recent = true
		}
	}
	for _, k := range slices.Concat(mesh["missing"].([]string), mesh["stale"].([]string)) {
		l := s.Links[k]
		if l.CancellationPending {
			continue
		}
		// A direction never linked has no record of its last attempt.
		if l.Scope == "" && !recent || l.Scope != "" && (l.Verified || retryDue(l, now)) {
			due = true
		}
	}
	if !due {
		return nil
	}
	return submit("mesh-", "mesh-reconcile")
}

// MeshDirection is one directed access and the reason it is not ready.
type MeshDirection struct {
	State       string    `json:"state"`
	Reason      string    `json:"reason,omitempty"`
	Checked     time.Time `json:"checkedAt"`
	Expires     time.Time `json:"expiresAt"`
	Independent bool      `json:"cutWithoutSource"`
}

// MeshMachine keeps the CPA grant apart from the T3 access: one can end
// without the other.
type MeshMachine struct {
	Generation int       `json:"generation"`
	Phase      string    `json:"phase"`
	CPA        string    `json:"cpa,omitempty"`
	CPAExpires time.Time `json:"cpaExpiresAt"`
	Reasons    []string  `json:"reasons,omitempty"`
}

// MeshReadiness covers every machine that asks for the mesh, including those
// that cannot take part now. A smaller healthy mesh is never reported in the
// place of the one that was approved.
type MeshReadiness struct {
	Ready       bool                     `json:"ready"`
	Expected    int                      `json:"expected"`
	Verified    int                      `json:"verified"`
	ValidUntil  time.Time                `json:"validUntil"`
	OldestProof time.Time                `json:"oldestProofAt"`
	Machines    map[string]MeshMachine   `json:"machines"`
	Directions  map[string]MeshDirection `json:"directions"`
	Cuts        map[string]string        `json:"pendingCuts"`
	Reasons     []string                 `json:"reasons"`
}

// MeshReady reads the recorded state and, when the adapter declares
// "preflight", asks it whether each destination can cut its peers without
// their help. It never links, renews, proves or revokes. `mesh verify` is the
// operation that proves the matrix again. want is the number of machines the
// operator counts on, or zero.
func (e *Engine) MeshReady(ctx context.Context, want int) (MeshReadiness, error) {
	out := MeshReadiness{Machines: map[string]MeshMachine{}, Directions: map[string]MeshDirection{}, Cuts: map[string]string{}, Reasons: []string{}}
	if want < 0 || want == 1 {
		return out, ErrInput
	}
	s, err := e.Read()
	if err != nil {
		return out, err
	}
	now := e.now()
	add := func(why string) {
		if !slices.Contains(out.Reasons, why) {
			out.Reasons = append(out.Reasons, why)
		}
	}
	grants, cuts, err := e.cpaRecords()
	if err != nil {
		add("cpa_status_unreadable")
	}
	beat := 90 * time.Second
	if e.Policy.Manager != nil {
		beat = time.Duration(e.Policy.Manager.FailoverSeconds) * time.Second
	}
	if s.Owner == "" || now.Sub(s.Heartbeat) >= beat {
		// Without a coordinator nothing renews or cuts at the end of a session.
		add("coordinator_inactive")
	}
	var members []*Machine
	for _, name := range slices.Sorted(maps.Keys(s.Machines)) {
		m := s.Machines[name]
		if m.Profile.Peers == "" || leaving(s, m) {
			continue
		}
		v := MeshMachine{Generation: m.Generation, Phase: m.Phase, CPA: m.Profile.CPA}
		if m.Phase != "ready" {
			v.Reasons = append(v.Reasons, "machine_"+m.Phase)
		}
		if m.Profile.Scope != "full-access" {
			v.Reasons = append(v.Reasons, "unsupported_scope")
		}
		if !e.allowed(m) {
			v.Reasons = append(v.Reasons, "identity_approval_required")
		}
		if m.Profile.CPA != "" {
			rec := grants.Machines[name]
			v.CPAExpires = rec.Expires
			if why := cpaProblem(m, rec, now); why != "" {
				v.Reasons = append(v.Reasons, why)
			}
			if why := e.cpaCutReady(ctx, m); why != "" {
				v.Reasons = append(v.Reasons, why)
			}
		}
		for _, why := range v.Reasons {
			add(why)
		}
		out.Machines[name] = v
		members = append(members, m)
	}
	if want > 0 && len(members) != want || len(members) < 2 {
		add("participants_missing")
	}
	for _, a := range members {
		for _, b := range members {
			if a == b {
				continue
			}
			key := edgeKey(a.Endpoint, b.Endpoint)
			out.Expected++
			if a.Profile.Peers != b.Profile.Peers {
				// Separate peer groups must never look like one complete mesh.
				// Do not attempt preflight across a policy boundary.
				out.Directions[key] = MeshDirection{State: "blocked", Reason: "peer_group_mismatch"}
				add("peer_group_mismatch")
				continue
			}
			d := e.direction(s.Links[key], a, b, now)
			if why := e.cutReady(ctx, a.Endpoint, b.Endpoint); why == "" {
				d.Independent = true
			} else if d.State == "ready" {
				d.State, d.Reason = "blocked", why
			}
			if d.State == "ready" {
				out.Verified++
			} else {
				add(d.Reason)
			}
			if !d.Expires.IsZero() && (out.ValidUntil.IsZero() || d.Expires.Before(out.ValidUntil)) {
				out.ValidUntil = d.Expires
			}
			if !d.Checked.IsZero() && (out.OldestProof.IsZero() || d.Checked.Before(out.OldestProof)) {
				out.OldestProof = d.Checked
			}
			out.Directions[key] = d
		}
	}
	for key, l := range s.Links {
		if _, ok := out.Directions[key]; !ok {
			out.Cuts["t3:"+key] = "cut_pending"
		}
		if l.CancellationPending {
			out.Cuts["t3:"+key] = "cancellation_unconfirmed"
		}
	}
	for key, c := range cuts.Machines {
		if c.Due && !c.Done {
			out.Cuts["cpa:"+key] = c.Reason
		}
	}
	if len(out.Cuts) > 0 {
		add("cuts_pending")
	}
	slices.Sort(out.Reasons)
	out.Ready = len(out.Reasons) == 0
	return out, nil
}

func (e *Engine) direction(l Link, a, b *Machine, now time.Time) MeshDirection {
	d := MeshDirection{State: "ready", Checked: l.Checked, Expires: l.Expires}
	why := ""
	switch {
	case l.Scope == "":
		why = "not_linked"
	case l.Scope != "full-access":
		why = "unsupported_scope"
	case l.CancellationPending:
		why = "cancellation_unconfirmed"
	case l.Source != a.Endpoint || l.Destination != b.Endpoint:
		why = "stale_identity"
	case !l.Verified:
		why = "unverified_link"
	case !l.Expires.After(now.Add(time.Minute)):
		why = "link_expired"
	case !e.Simulated && !e.meshSupports("renew"):
		why = "renewal_unsupported"
	case l.RenewalLimited:
		// Still valid, but it ends at the cutoff unless the operator grants more.
		why = "grant_limits_renewal"
	case !l.Expires.After(now.Add(readyMargin)):
		why = "renewal_overdue"
	case a.Phase != "ready" || b.Phase != "ready":
		why = "participant_not_ready"
	case !e.allowed(a) || !e.allowed(b):
		why = "identity_approval_required"
	}
	if why != "" {
		d.State, d.Reason = "blocked", why
	}
	return d
}

// leaving: the operator asked for this machine to go, so its directions are
// cuts to finish and no longer part of the expected mesh.
func leaving(s *State, m *Machine) bool {
	if m.Phase == "draining" || m.Phase == "cleanup_pending" {
		return true
	}
	return removal(s, m.Name, m.Generation)
}

func removal(s *State, name string, generation int) bool {
	for _, o := range s.Operations {
		if o.Name == name && o.Generation == generation && (o.Action == "remove" || o.Action == "destroy") && o.Status != "cancelled" && o.Index > 0 {
			return true
		}
	}
	return false
}

// cutReady asks the adapter for the static conditions of one direction.
func (e *Engine) cutReady(ctx context.Context, a, b Endpoint) string {
	if !e.meshSupports("preflight") {
		return "independence_unproven"
	}
	r := e.call(ctx, Call{Version: 1, Action: "preflight", ID: "ready-" + NewID(), Source: &a, Destination: &b, Scope: "full-access"})
	return preflightProblem(r)
}

func preflightProblem(r Reply) string {
	switch {
	case !valid(r):
		return "invalid_receipt"
	case r.Status == "ok" && r.Reason == "preflight_ready" && !r.Verified:
		return ""
	case r.Reason == "" || r.Status == "ok":
		return "independence_unproven"
	}
	return r.Reason
}

// meshSupports is true only for what the operator listed. A simulation has no
// issuer and no control path to answer for.
func (e *Engine) meshSupports(what string) bool {
	return slices.Contains(e.Policy.Mesh.Supports, what)
}

func cpaProblem(m *Machine, rec renewalRecord, now time.Time) string {
	switch {
	case rec.Generation != m.Generation || rec.EnvironmentID != m.EnvironmentID:
		return "cpa_renewal_unmanaged"
	case rec.Stopped:
		if strings.HasPrefix(rec.Reason, "cpa_") {
			return rec.Reason
		}
		return "cpa_" + rec.Reason
	case !rec.Expires.After(now.Add(grantMinLeft)):
		return "cpa_expiring"
	case rec.Status != "ok":
		return "cpa_renewal_unsettled"
	case now.After(rec.Next.Add(renewalBlocked)):
		return "cpa_renewal_overdue"
	}
	return ""
}

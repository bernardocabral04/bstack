package monitoring

import (
	"fmt"
	"maps"
	"slices"
	"strings"
	"time"
)

// Severity orders alerts. Info records a known gap and never changes the exit
// code nor asks for a notification.
type Severity string

const (
	Info     Severity = "info"
	Warning  Severity = "warning"
	Critical Severity = "critical"
)

func (s Severity) rank() int { return slices.Index([]Severity{Info, Warning, Critical}, s) }

// Subject names what the alert is about, with the identifiers the CLI needs.
type Subject struct {
	Kind       string `json:"kind"`
	ID         string `json:"id"`
	Name       string `json:"name,omitempty"`
	Generation int    `json:"generation,omitempty"`
}

// Evidence carries only codes, counters, identifiers and times. There is no
// free text field, so there is nowhere to put private content.
type Evidence struct {
	Reason    string         `json:"reason,omitempty"`
	Codes     []string       `json:"codes,omitempty"`
	Operation string         `json:"operationId,omitempty"`
	Stage     string         `json:"stage,omitempty"`
	Proof     time.Time      `json:"proofAt,omitzero"`
	Values    map[string]int `json:"values,omitempty"`
}

// Action is a query that is safe to run as is. It never repeats a request,
// cancels work or starts a service. Only receipt_refresh writes: it asks the
// executor about the same job and records the answer.
type Action struct {
	Argv   []string `json:"argv"`
	Effect string   `json:"effect"` // local_read, remote_read, receipt_refresh
	Avoid  string   `json:"avoid"`
}

type Alert struct {
	ID          string    `json:"id"`
	Code        string    `json:"code"`
	Category    string    `json:"category"`
	Severity    Severity  `json:"severity"`
	State       string    `json:"state"`
	Change      string    `json:"change"`
	Notify      bool      `json:"notify"`
	Message     string    `json:"message"`
	Subject     Subject   `json:"subject"`
	Evidence    Evidence  `json:"evidence"`
	Action      Action    `json:"action"`
	Source      string    `json:"source"`
	FirstSeen   time.Time `json:"firstSeenAt"`
	LastSeen    time.Time `json:"lastConfirmedAt"`
	Changed     time.Time `json:"changedAt"`
	Occurrences int       `json:"occurrences"`
	Announced   bool      `json:"announced"` // asked for a notification since it opened
	Unverified  string    `json:"unverifiedReason,omitempty"`
	Resolution  string    `json:"resolution,omitempty"`
}

const (
	localRead      = "local_read"
	remoteRead     = "remote_read"
	receiptRefresh = "receipt_refresh"
)

type rule struct{ category, message, avoid string }

const (
	noRepeat    = "Não repitas o pedido nem uses outro ID. Pode já ter produzido efeitos."
	noRelease   = "Não dês o recurso como libertado nem cries outro no mesmo lugar sem confirmação do fornecedor."
	noTrust     = "Não assumas que o acesso terminou."
	noAssume    = "Não uses a última leitura como estado atual."
	noSpend     = "Não aumentes limites nem aprovações para calar o alerta."
	noStart     = "Não inicies outro coordenador sem confirmar qual é o titular."
	archiveNote = "Arquivo confirmado. Falta a prova de libertação do fornecedor. A reserva mantém-se."
)

var rules = map[string]rule{
	"cost_unknown":                 {"cost", "O fornecedor não tem custo declarado na política. A reserva não o representa.", noSpend},
	"budget_exceeded":              {"cost", "O orçamento disponível não cobre outra criação neste fornecedor.", noSpend},
	"quota_unknown":                {"quota", "A CLI não lê a quota do fornecedor. Os limites da política não a substituem.", "Não interpretes lugares livres na política como quota disponível."},
	"provider_full":                {"capacity", "O fornecedor atingiu o limite de máquinas da política.", noSpend},
	"warm_below_target":            {"capacity", "A reserva tem menos máquinas prontas do que o objetivo.", "Não cries máquinas fora da reserva para a completar."},
	"pool_full":                    {"capacity", "Nenhuma máquina do grupo aceita trabalho agora.", noSpend},
	"queue_stalled":                {"queue", "Há operações na fila sem progresso.", noRepeat},
	"transport_stalled":            {"queue", "Um pedido entregue não regista progresso.", noRepeat},
	"operation_blocked":            {"queue", "A operação parou e precisa de uma decisão.", noRepeat},
	"machine_proof_stale":          {"proof", "A última prova desta máquina está fora do prazo.", noAssume},
	"job_proof_stale":              {"proof", "O trabalho consta como ativo sem confirmação recente.", noRepeat},
	"link_proof_missing":           {"proof", "Há ligações esperadas sem prova válida.", noAssume},
	"pool_proof_stale":             {"proof", "A leitura desta máquina do grupo está fora do prazo.", noAssume},
	"coordinator_inactive":         {"availability", "O coordenador está inativo.", noStart},
	"machine_unavailable":          {"availability", "A máquina não pode aceitar trabalho.", noRelease},
	"pool_member_unavailable":      {"availability", "Não foi possível confirmar esta máquina do grupo.", noAssume},
	"source_unavailable":           {"collector", "Falhou a leitura de uma fonte. Os alertas que dependem dela continuam abertos.", noAssume},
	"collector_failed":             {"collector", "Nenhuma fonte respondeu. O estado do Fleet é desconhecido.", noAssume},
	"evidence_lost":                {"collector", "Desapareceram registos que a CLI não apaga. O estado pode ter sido reposto ou perdido.", noRepeat},
	"operation_uncertain":          {"work", "O efeito da operação não está confirmado.", noRepeat},
	"operation_overdue":            {"work", "A operação passou o prazo sem recibo.", noRepeat},
	"job_uncertain":                {"work", "O resultado do trabalho não está confirmado.", noRepeat},
	"transport_uncertain":          {"work", "O efeito do pedido entregue não está confirmado.", noRepeat},
	"release_pending":              {"release", "A libertação da máquina não está confirmada. A reserva de custo mantém-se.", noRelease},
	"link_revocation_pending":      {"revocation", "O corte de uma ligação entre T3 não está confirmado.", noTrust},
	"transport_revocation_pending": {"revocation", "O cancelamento do pedido não está confirmado no destino.", noTrust},
	"cpa_revocation_pending":       {"revocation", "A revogação da autorização CPA não está confirmada pelo emissor.", noTrust},
}

type evaluator struct {
	o      options
	r      *readings
	now    time.Time
	alerts []Alert
}

func (v *evaluator) add(name string, sev Severity, source string, s Subject, e Evidence, effect string, argv ...string) {
	k := rules[name]
	e.Reason, e.Stage = code(e.Reason), code(e.Stage)
	a := Alert{ID: alertID(name, s), Code: name, Category: k.category, Severity: sev, Message: k.message, Subject: s, Evidence: e, Source: source,
		Action: Action{Argv: append(append([]string{"fleet"}, argv...), "--json"), Effect: effect, Avoid: k.avoid}}
	if name == "release_pending" && sev == Info && e.Reason == "archived_unverified" {
		a.Message = archiveNote
	}
	if v.o.simulate {
		a.Action.Argv = append(a.Action.Argv, "--simulate")
	}
	v.alerts = append(v.alerts, a)
}

func numbered(name string, gen int) string { return fmt.Sprintf("%s.%d", name, gen) }

// old also rejects a proof from the future: a wrong clock proves nothing.
func (v *evaluator) old(at time.Time, limit time.Duration) (bool, string) {
	switch {
	case at.IsZero():
		return true, "never_proven"
	case at.After(v.now.Add(clockSkew)):
		return true, "proof_in_future"
	}
	return v.now.Sub(at) > limit, "proof_expired"
}

func evaluate(o options, r *readings, prev state, now time.Time) []Alert {
	v := &evaluator{o: o, r: r, now: now}
	v.collector(prev)
	v.cloud()
	if r.status != nil {
		v.work()
		v.machines()
		v.links()
	}
	v.coordinator()
	v.reserve()
	v.requests()
	v.pools()
	return v.alerts
}

func (v *evaluator) collector(prev state) {
	failed, read := []*Source{}, 0
	for _, name := range v.r.order {
		s := v.r.sources[name]
		if s.Status == sourceFailed {
			failed = append(failed, s)
		} else if s.Status == sourceOK {
			read++
		}
		m := prev.Sources[name]
		lost := s.Status == sourceOK && s.records < m.Records
		for _, a := range prev.Alerts {
			lost = lost || a.Source == name && a.State != stateResolved && v.r.unverified(a) == "record_missing"
		}
		if lost {
			argv := []string{"status"}
			if name == "transport" {
				argv = []string{"transport", "list"}
			}
			v.add("evidence_lost", Critical, name, Subject{Kind: "source", ID: name}, Evidence{Values: map[string]int{"records": s.records, "previous": m.Records}}, localRead, argv...)
		}
	}
	if read == 0 {
		// One cause, one alert. Those of each source stay as they were.
		why := []string{}
		for _, s := range failed {
			if s.Name != "operations" { // it only repeats the failure of status
				why = append(why, s.Reason)
			}
		}
		v.add("collector_failed", Critical, "collector", Subject{Kind: "collector", ID: "fleet"}, Evidence{Codes: codes(why)}, localRead, "status")
		return
	}
	for _, s := range failed {
		if s.Name == "operations" && s.Reason == "status_unavailable" {
			continue
		}
		sev := Warning
		if s.Name == "status" || s.Failures >= 3 {
			sev = Critical
		}
		argv := map[string][]string{"operations": {"status"}, "cloud": {"doctor", "cloud"}, "daemon": {"daemon", "status"}, "warm": {"warm", "status"}, "transport": {"transport", "list"}, "mesh": {"mesh", "status"}}[s.Name]
		if argv == nil {
			argv = []string{"status"}
		}
		if pool, ok := strings.CutPrefix(s.Name, "pool:"); ok {
			argv = []string{"pool", "status", pool}
		}
		effect := localRead
		if s.Name == "daemon" || strings.HasPrefix(s.Name, "pool:") {
			effect = remoteRead
		}
		v.add("source_unavailable", sev, s.Name, Subject{Kind: "source", ID: s.Name}, Evidence{Reason: s.Reason, Proof: s.LastOK, Values: map[string]int{"consecutiveFailures": s.Failures}}, effect, argv...)
	}
}

func (v *evaluator) cloud() {
	d := v.r.cloud
	if d == nil {
		return
	}
	args := []string{"doctor", "cloud"}
	for _, p := range d.Providers {
		if p.Mode == "unconfigured" || !idRE.MatchString(p.Provider) {
			continue
		}
		s := Subject{Kind: "provider", ID: p.Provider}
		v.add("quota_unknown", Info, "cloud", s, Evidence{Reason: "no_quota_reading"}, localRead, args...)
		free := *d.Budget - *d.Reserved
		if p.Cost == nil {
			sev := Info // a creation without a known cost is refused
			if p.Used > 0 {
				sev = Warning // the reserve no longer covers what exists
			}
			v.add("cost_unknown", sev, "cloud", s, Evidence{Values: map[string]int{"used": p.Used}}, localRead, args...)
		} else if *p.Cost > free {
			sev := Warning
			if free < 0 {
				sev = Critical
			}
			v.add("budget_exceeded", sev, "cloud", s, Evidence{Values: map[string]int{"budgetCents": *d.Budget, "reservedCents": *d.Reserved, "costCents": *p.Cost}}, localRead, args...)
		}
		if p.Used >= p.Limit {
			v.add("provider_full", Warning, "cloud", s, Evidence{Values: map[string]int{"used": p.Used, "limit": p.Limit, "uncertain": p.Uncertain, "cleanup": p.Cleanup}}, localRead, args...)
		}
	}
}

func (op operation) last() time.Time {
	if n := len(op.Events); n > 0 {
		return op.Events[n-1].At
	}
	return op.Created
}

func (op operation) removes() bool {
	return op.Action == "destroy" || op.Action == "remove" || op.Stage == "cleanup_pending"
}

// Only downgrade a warning when the manager and the corresponding retirement
// agree. A partial read or an older manager cannot establish this distinction.
func (r *readings) archived(op operation, m machine) bool {
	return r.ok("operations") && r.ok("status") && op.Status == "blocked" && r.status.Operations[op.ID] == op.Status && op.Action == "destroy" &&
		op.Stage == "cleanup_pending" && op.Reason == "archived" && m.Generation == op.Generation &&
		m.Managed && m.Phase == "cleanup_pending" && m.Reason == "archived" &&
		m.ReleaseState == "archived_unverified" && (m.Provider == "anthropic" || m.Provider == "openai") &&
		(m.ReleaseBlocker == "release_proof_missing" || m.ReleaseBlocker == "identity_incomplete")
}

// unattended is true when the coordinator is inactive and nothing explains it.
// The heartbeat stops while the scheduler itself waits for a long operation.
func (v *evaluator) unattended() bool {
	if v.r.daemon == nil || *v.r.daemon.Active {
		return false
	}
	for _, op := range v.r.operations {
		if op.Status == "running" && op.Until.After(v.now) {
			return false
		}
	}
	return true
}

func (v *evaluator) work() {
	var waiting []operation
	idle := v.unattended()
	for _, id := range slices.Sorted(maps.Keys(v.r.operations)) {
		op := v.r.operations[id]
		s := Subject{Kind: "operation", ID: id}
		if idRE.MatchString(op.Name) {
			s.Name, s.Generation = op.Name, op.Generation
		}
		e := Evidence{Reason: op.Reason, Operation: id, Stage: op.Stage, Proof: op.last()}
		get := []string{"operation", "get", id}
		stuck := op.Status == "uncertain" || op.Status == "blocked"
		switch {
		case stuck && op.removes() && s.Name != "":
			sev := Warning
			if op.Status == "uncertain" {
				sev = Critical
			}
			if m, ok := v.r.status.Machines[op.Name]; ok && m.Generation == op.Generation {
				e.Values = map[string]int{"heldCents": m.Cost}
				if v.r.archived(op, m) {
					sev, e.Reason, e.Codes = Info, m.ReleaseState, []string{m.ReleaseBlocker}
					get = []string{"operation", "releases"}
				}
			}
			v.add("release_pending", sev, "operations", Subject{"machine", numbered(op.Name, op.Generation), op.Name, op.Generation}, e, localRead, get...)
		case op.Status == "uncertain":
			v.add("operation_uncertain", Critical, "operations", s, e, localRead, get...)
		case op.Status == "blocked":
			v.add("operation_blocked", Warning, "operations", s, e, localRead, get...)
		case op.Status == "running" && !op.Until.IsZero() && v.now.Sub(op.Until) > clockSkew:
			v.add("operation_overdue", Warning, "operations", s, e, localRead, get...)
		case op.Status == "queued":
			limit := v.o.queue
			if idle {
				limit = min(limit, 90*time.Second) // nobody will take it
			}
			if late, _ := v.old(op.last(), limit); late {
				waiting = append(waiting, op)
			}
		}
	}
	if len(waiting) > 0 {
		slices.SortFunc(waiting, func(a, b operation) int { return a.last().Compare(b.last()) })
		sev := Warning
		if idle {
			sev = Critical
		}
		op := waiting[0]
		v.add("queue_stalled", sev, "operations", Subject{Kind: "queue", ID: "operations"},
			Evidence{Reason: op.Reason, Operation: op.ID, Stage: op.Stage, Proof: op.last(), Values: map[string]int{"waiting": len(waiting)}}, localRead, "operation", "get", op.ID)
	}
	for _, id := range slices.Sorted(maps.Keys(v.r.status.Jobs)) {
		j := v.r.status.Jobs[id]
		if !idRE.MatchString(id) || !idRE.MatchString(j.Name) {
			continue
		}
		s, e := Subject{"job", id, j.Name, j.Generation}, Evidence{Proof: j.Updated}
		if j.Status == "uncertain" {
			v.add("job_uncertain", Critical, "status", s, e, receiptRefresh, "job", "status", id)
		} else if late, why := v.old(j.Updated, v.o.stale); late && j.Status == "running" {
			e.Reason = why
			v.add("job_proof_stale", Warning, "status", s, e, receiptRefresh, "job", "status", id)
		}
	}
}

func (v *evaluator) machines() {
	busy := map[string]bool{}
	for _, j := range v.r.status.Jobs {
		busy[j.Name] = busy[j.Name] || j.Status == "running" || j.Status == "uncertain"
	}
	for _, name := range slices.Sorted(maps.Keys(v.r.status.Machines)) {
		m := v.r.status.Machines[name]
		if !idRE.MatchString(name) {
			continue
		}
		s, e := Subject{"machine", numbered(name, m.Generation), name, m.Generation}, Evidence{Reason: m.Reason, Proof: m.Observed}
		show := []string{"inspect", name, "--managed"}
		covered := slices.ContainsFunc(v.alerts, func(a Alert) bool { return a.Code == "release_pending" && a.Subject == s })
		stale := false
		switch m.Phase {
		case "cleanup_pending":
			if !covered {
				e.Values = map[string]int{"heldCents": m.Cost}
				v.add("release_pending", Warning, "status", s, e, localRead, show...)
			}
		case "blocked", "quarantined":
			v.add("machine_unavailable", Critical, "status", s, e, localRead, show...)
		case "degraded":
			switch m.Reason {
			case "busy": // someone is using the session
			case "idle", "observe_unavailable": // the session answers, its server is not proven
				stale = true
			default:
				v.add("machine_unavailable", Warning, "status", s, e, localRead, show...)
			}
		case "ready":
			stale = true
		}
		// The coordinator does not probe a busy machine. The job has its own proof.
		if stale && !busy[name] {
			if late, why := v.old(m.Observed, v.o.stale); late {
				e.Reason = why
				v.add("machine_proof_stale", Warning, "status", s, e, localRead, show...)
			}
		}
	}
}

func (v *evaluator) cuts() []string {
	m := v.r.status.Mesh
	out := []string{}
	for _, key := range m.Stale {
		if linkRE.MatchString(key) {
			out = append(out, key)
		}
	}
	for key, l := range m.Links {
		if l.Cancelling && linkRE.MatchString(key) {
			out = append(out, key)
		}
	}
	slices.Sort(out)
	return slices.Compact(out)
}

func (v *evaluator) links() {
	m := v.r.status.Mesh
	for _, key := range v.cuts() {
		why := "cut_pending"
		if m.Links[key].Cancelling {
			why = "cancellation_unconfirmed"
		}
		v.add("link_revocation_pending", Critical, "status", Subject{Kind: "link", ID: key}, Evidence{Reason: why, Proof: m.Links[key].Checked}, localRead, "mesh", "status")
	}
	if n := len(m.Missing); n > 0 {
		v.add("link_proof_missing", Warning, "status", Subject{Kind: "mesh", ID: "mesh"}, Evidence{Values: map[string]int{"missing": n}}, localRead, "mesh", "status")
	}
	if v.r.mesh == nil {
		return
	}
	for _, key := range slices.Sorted(maps.Keys(v.r.mesh.Cuts)) {
		if id, ok := strings.CutPrefix(key, "cpa:"); ok && idRE.MatchString(id) {
			v.add("cpa_revocation_pending", Critical, "mesh", Subject{Kind: "cpa_grant", ID: id}, Evidence{Reason: v.r.mesh.Cuts[key]}, remoteRead, "mesh", "ready")
		}
	}
}

func (v *evaluator) coordinator() {
	d := v.r.daemon
	if d == nil || *d.Active {
		return
	}
	sev, why, values := Info, "", map[string]int(nil)
	if st := v.r.status; st == nil {
		sev = Warning // it may be leaving work unattended
	} else {
		pending := len(st.Operations) + len(v.cuts())
		for _, j := range st.Jobs {
			if j.Status == "running" || j.Status == "uncertain" {
				pending++
			}
		}
		managed := 0
		for _, m := range st.Machines {
			if m.Managed {
				managed++
			}
		}
		if pending+managed == 0 && d.Last.IsZero() {
			return // this installation never had one
		}
		if !v.unattended() {
			why = "operation_in_progress"
		} else if pending > 0 {
			sev = Critical
		} else if managed > 0 {
			sev = Warning
		}
		values = map[string]int{"pending": pending, "managedMachines": managed}
	}
	v.add("coordinator_inactive", sev, "daemon", Subject{Kind: "coordinator", ID: "coordinator"}, Evidence{Reason: why, Proof: d.Last, Values: values}, remoteRead, "daemon", "status")
}

func (v *evaluator) reserve() {
	w := v.r.warm
	if w == nil || *w.Ready >= *w.Target {
		return
	}
	sev := Warning
	if *w.Ready+w.Starting >= *w.Target {
		sev = Info // already on its way
	} else if *w.Ready == 0 {
		sev = Critical
	}
	v.add("warm_below_target", sev, "warm", Subject{Kind: "reserve", ID: "warm"}, Evidence{Codes: codes(w.Blockers),
		Values: map[string]int{"ready": *w.Ready, "target": *w.Target, "starting": w.Starting, "working": w.Working, "unproven": w.Unproven, "occupied": w.Occupied, "max": w.Max}}, localRead, "warm", "status")
}

func (v *evaluator) requests() {
	for _, it := range v.r.transport {
		t := it.Record
		s := Subject{Kind: "transport", ID: t.ID}
		if idRE.MatchString(t.Destination.Name) {
			s.Name, s.Generation = t.Destination.Name, t.Destination.Generation
		}
		e := Evidence{Reason: it.Reason, Stage: t.State, Proof: t.Claimed}
		if n := len(t.Receipts); n > 0 {
			e.Proof = t.Receipts[n-1].At
		}
		show := []string{"transport", "status", "--request-id", t.ID}
		cancelling := t.Cancel == "pending" || t.Cancel == "requested"
		if (it.Status == "uncertain" || it.Status == "blocked") && it.Reason != "cancel_pending" {
			v.add("transport_uncertain", Critical, "transport", s, e, localRead, show...)
		} else if it.Status == "ok" && t.Remote == "submitted" && !cancelling {
			if late, _ := v.old(e.Proof, v.o.queue); late {
				v.add("transport_stalled", Warning, "transport", s, e, localRead, show...)
			}
		}
		if cancelling {
			sev := Critical
			if t.Cancel == "requested" {
				sev = Warning // the queue has it, the destination did not answer
			}
			e.Reason = "cancel_" + t.Cancel
			v.add("transport_revocation_pending", sev, "transport", s, e, localRead, show...)
		}
	}
}

func (v *evaluator) pools() {
	for _, name := range slices.Sorted(maps.Keys(v.r.pools)) {
		p, source := v.r.pools[name], "pool:"+name
		show := []string{"pool", "status", name}
		var why []string
		for _, m := range p.Members {
			why = append(why, m.Blockers...)
			if len(m.Blockers) == 0 || !idRE.MatchString(m.Name) {
				continue
			}
			s, e := Subject{Kind: "pool_member", ID: name + ":" + m.Name, Name: m.Name}, Evidence{Reason: m.Blockers[0]}
			switch m.Blockers[0] {
			case "stale_observation":
				v.add("pool_proof_stale", Warning, source, s, e, remoteRead, show...)
			case "identity_mismatch":
				v.add("pool_member_unavailable", Critical, source, s, e, remoteRead, show...)
			case "unconfirmed", "unknown_machine":
				v.add("pool_member_unavailable", Warning, source, s, e, remoteRead, show...)
			}
		}
		if p.Target == "" && len(p.Members) > 0 {
			v.add("pool_full", Warning, source, Subject{Kind: "pool", ID: name}, Evidence{Codes: codes(why), Values: map[string]int{"members": len(p.Members)}}, remoteRead, show...)
		}
	}
}

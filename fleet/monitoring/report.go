package monitoring

import (
	"fmt"
	"io"
	"maps"
	"slices"
	"strings"
	"time"
)

// Report is the versioned payload. A null number was not read. It is never
// replaced by zero.
type Report struct {
	Schema   string  `json:"schema"`
	Complete bool    `json:"complete"`
	Tracked  bool    `json:"tracked"`
	Summary  Summary `json:"summary"`
	Cost     Cost    `json:"cost"`
	Quota    Quota   `json:"quota"`
	Capacity struct {
		Providers []ProviderCapacity `json:"providers"`
		Reserve   *ReserveCapacity   `json:"reserve"`
	} `json:"capacity"`
	Work        Work        `json:"work"`
	Coordinator Coordinator `json:"coordinator"`
	Sources     []*Source   `json:"sources"`
	Alerts      []Alert     `json:"alerts"`
	Resolved    []Alert     `json:"resolved"`
}

type Summary struct {
	Critical   int `json:"critical"`
	Warning    int `json:"warning"`
	Info       int `json:"info"`
	Unverified int `json:"unverified"`
	Resolved   int `json:"resolved"`
	Notify     int `json:"notify"`
}

// Cost keeps four facts apart: the declared unit cost, the amount held by the
// Fleet, what is left of the budget and the real spend, which nobody reads.
type Cost struct {
	State     string         `json:"state"` // known, partial, unknown, not_configured, unavailable
	Budget    *int           `json:"budgetCents"`
	Reserved  *int           `json:"reservedCents"`
	Basis     string         `json:"reservedBasis"` // complete, lower_bound, unavailable
	Available *int           `json:"availableCents"`
	Actual    string         `json:"actualSpend"`
	Providers []ProviderCost `json:"providers"`
}
type ProviderCost struct {
	Provider string `json:"provider"`
	State    string `json:"state"` // known, unknown
	Cost     *int   `json:"costCents"`
}
type Quota struct {
	State  string `json:"state"`
	Reason string `json:"reason"`
}
type ProviderCapacity struct {
	Provider           string   `json:"provider"`
	Used               int      `json:"used"`
	Limit              int      `json:"limit"`
	Uncertain          int      `json:"uncertain"`
	Cleanup            int      `json:"cleanupPending"`
	CleanupActive      *int     `json:"cleanupActive"`
	ArchivedUnverified *int     `json:"archivedUnverified"`
	Obstacles          []string `json:"obstacles"`
}
type ReserveCapacity struct {
	Ready    int `json:"ready"`
	Target   int `json:"target"`
	Occupied int `json:"occupied"`
	Max      int `json:"max"`
}

// Work counts are null when their source was not read.
type Work struct {
	Queued             *int `json:"queued"`
	Running            *int `json:"running"`
	Blocked            *int `json:"blocked"`
	Uncertain          *int `json:"uncertain"`
	JobsRunning        *int `json:"jobsRunning"`
	JobsUncertain      *int `json:"jobsUncertain"`
	Releases           *int `json:"releasesPending"`
	CleanupActive      *int `json:"cleanupActive"`
	ArchivedUnverified *int `json:"archivedUnverified"`
	LinkRevocations    *int `json:"linkRevocationsPending"`
	RequestRevocations *int `json:"transportRevocationsPending"`
	CPARevocations     *int `json:"cpaRevocationsPending"`
}
type Coordinator struct {
	State string    `json:"state"` // active, inactive, unknown
	Last  time.Time `json:"lastTickAt,omitzero"`
}

func (s state) clone() state {
	return state{Version: s.Version, Sources: maps.Clone(s.Sources), Alerts: maps.Clone(s.Alerts)}
}

func report(r *readings, open, closed []Alert, tracked bool) *Report {
	d := &Report{Schema: Schema, Complete: true, Tracked: tracked, Quota: Quota{"unknown", "no_quota_reading"}, Sources: []*Source{}, Alerts: open, Resolved: closed}
	if open == nil {
		d.Alerts = []Alert{}
	}
	if closed == nil {
		d.Resolved = []Alert{}
	}
	for _, name := range r.order {
		s := r.sources[name]
		d.Complete = d.Complete && s.Status != sourceFailed
		d.Sources = append(d.Sources, s)
	}
	count := func(code string) *int {
		n := 0
		for _, a := range open {
			if a.Code == code && a.State == stateActive {
				n++
			}
		}
		return &n
	}
	for _, list := range [][]Alert{open, closed} {
		for i := range list {
			a := &list[i]
			if !tracked { // nothing to compare with, so nothing is new
				a.Change, a.Notify, a.Announced = "untracked", false, false
			}
			if a.Notify {
				d.Summary.Notify++
			}
			switch {
			case a.State == stateResolved:
				d.Summary.Resolved++
				continue
			case a.State == stateUnverified:
				d.Summary.Unverified++
			}
			switch a.Severity {
			case Critical:
				d.Summary.Critical++
			case Warning:
				d.Summary.Warning++
			default:
				d.Summary.Info++
			}
		}
	}
	d.money(r)
	if w := r.warm; w != nil {
		d.Capacity.Reserve = &ReserveCapacity{*w.Ready, *w.Target, w.Occupied, w.Max}
	}
	if st := r.status; st != nil {
		tally := func(status string) *int {
			n := 0
			for _, s := range st.Operations {
				if s == status {
					n++
				}
			}
			return &n
		}
		jobs := func(status string) *int {
			n := 0
			for _, j := range st.Jobs {
				if j.Status == status {
					n++
				}
			}
			return &n
		}
		w := &d.Work
		w.Queued, w.Running, w.Blocked, w.Uncertain = tally("queued"), tally("running"), tally("blocked"), tally("uncertain")
		w.JobsRunning, w.JobsUncertain = jobs("running"), jobs("uncertain")
		w.LinkRevocations = count("link_revocation_pending")
		if r.ok("status") && r.ok("operations") {
			w.Releases = count("release_pending")
			archived := 0
			for _, a := range open {
				if a.Code == "release_pending" && a.State == stateActive && a.Severity == Info && a.Evidence.Reason == "archived_unverified" {
					archived++
				}
			}
			active := *w.Releases - archived
			w.CleanupActive, w.ArchivedUnverified = &active, &archived
		}
	}
	if r.ok("transport") {
		d.Work.RequestRevocations = count("transport_revocation_pending")
	}
	if r.ok("mesh") {
		d.Work.CPARevocations = count("cpa_revocation_pending")
	}
	d.Coordinator.State = "unknown"
	if r.daemon != nil {
		d.Coordinator = Coordinator{"inactive", r.daemon.Last}
		if *r.daemon.Active {
			d.Coordinator.State = "active"
		}
	}
	return d
}

func (d *Report) money(r *readings) {
	c := &d.Cost
	c.State, c.Basis, c.Actual, c.Providers = "unavailable", "unavailable", "unknown", []ProviderCost{}
	d.Capacity.Providers = []ProviderCapacity{}
	if r.cloud == nil {
		if r.status != nil { // the machines still say how much they hold
			n := 0
			for _, m := range r.status.Machines {
				n += m.Cost
			}
			c.Reserved, c.Basis = &n, "lower_bound"
		}
		return
	}
	known, unknown := 0, 0
	c.Budget, c.Reserved, c.Basis = r.cloud.Budget, r.cloud.Reserved, "complete"
	free := *c.Budget - *c.Reserved
	c.Available = &free
	for _, p := range r.cloud.Providers {
		if p.Mode == "unconfigured" {
			continue
		}
		v := ProviderCost{code(p.Provider), "known", p.Cost}
		if p.Cost == nil {
			v.State = "unknown"
			unknown++
			if p.Used > 0 {
				c.Basis = "lower_bound"
			}
		} else {
			known++
		}
		c.Providers = append(c.Providers, v)
		d.Capacity.Providers = append(d.Capacity.Providers, ProviderCapacity{
			Provider: v.Provider, Used: p.Used, Limit: p.Limit, Uncertain: p.Uncertain,
			Cleanup: p.Cleanup, CleanupActive: p.CleanupActive, ArchivedUnverified: p.ArchivedUnverified,
			Obstacles: codes(p.Obstacles),
		})
	}
	switch {
	case known+unknown == 0:
		c.State = "not_configured"
	case unknown == 0:
		c.State = "known"
	case known == 0:
		c.State = "unknown"
	default:
		c.State = "partial"
	}
}

func cents(n *int) string {
	if n == nil {
		return "desconhecido"
	}
	return fmt.Sprintf("%d cêntimos", *n)
}

func (d *Report) render(w io.Writer, r Result) {
	if r.Source == "simulation" {
		fmt.Fprintln(w, "Simulação · estado isolado")
	}
	title := map[string]string{"ok": "Sem alertas", "alert": "Há alertas", "incomplete": "Leitura incompleta", "error": "Estado por guardar"}[r.Status]
	fmt.Fprintf(w, "%s · críticos %d · avisos %d · informação %d · por confirmar %d\n", title, d.Summary.Critical, d.Summary.Warning, d.Summary.Info, d.Summary.Unverified)
	reserved := cents(d.Cost.Reserved)
	if d.Cost.Basis == "lower_bound" {
		reserved += " no mínimo"
	}
	fmt.Fprintf(w, "Orçamento %s · reserva %s · despesa real desconhecida · quota desconhecida\n", cents(d.Cost.Budget), reserved)
	if d.Work.CleanupActive != nil && d.Work.ArchivedUnverified != nil {
		fmt.Fprintf(w, "Limpezas ativas %d · arquivos sem confirmação %d\n", *d.Work.CleanupActive, *d.Work.ArchivedUnverified)
	}
	for _, s := range d.Sources {
		if s.Status == sourceFailed {
			fmt.Fprintf(w, "Fonte %s sem leitura · %s\n", s.Name, s.Reason)
		}
	}
	for _, a := range slices.Concat(d.Alerts, d.Resolved) {
		label := map[Severity]string{Critical: "CRÍTICO", Warning: "AVISO", Info: "INFO"}[a.Severity]
		if a.State == stateResolved {
			label = "FECHADO"
		} else if a.State == stateUnverified {
			label += " (por confirmar)"
		}
		mark := ""
		if a.Notify {
			mark = " · novo"
			if a.State == stateResolved {
				mark = ""
			}
		}
		fmt.Fprintf(w, "\n%s · %s · %s%s\n%s\n", label, a.Code, a.Subject.ID, mark, a.Message)
		if a.State != stateResolved {
			fmt.Fprintf(w, "  %s\n  %s\n", strings.Join(a.Action.Argv, " "), a.Action.Avoid)
		}
	}
}

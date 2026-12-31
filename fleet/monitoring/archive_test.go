package monitoring

import (
	"bytes"
	"slices"
	"strings"
	"testing"
	"time"
)

func archivedReadings() *readings {
	m := machine{Generation: 1, Phase: "cleanup_pending", Managed: true, Reason: "archived",
		Provider: "openai", Cost: 17, ReleaseState: "archived_unverified", ReleaseBlocker: "release_proof_missing"}
	op := operation{ID: "retire", Name: "box", Generation: 1, Action: "destroy",
		Status: "blocked", Stage: "cleanup_pending", Reason: "archived"}
	r := &readings{sources: map[string]*Source{}, operations: map[string]operation{"retire": op},
		status: &statusData{Machines: map[string]machine{"box": m}, Jobs: map[string]job{},
			Operations: map[string]string{"retire": "blocked"}, Mesh: &mesh{}}}
	r.source("operations").Status = sourceOK
	r.source("status").Status = sourceOK
	return r
}

func archiveReport(st state, r *readings, now time.Time) *Report {
	v := evaluator{r: r, now: now}
	v.work()
	v.machines()
	open, closed := st.merge(now, v.alerts, r)
	return report(r, open, closed, true)
}

func TestArchiveDoesNotResolveOrRenotify(t *testing.T) {
	st, r, now := newState(), archivedReadings(), time.Now()
	m := r.status.Machines["box"]
	// Older readers did not supply the derived release fields.
	old := m
	old.ReleaseState, old.ReleaseBlocker = "", ""
	r.status.Machines["box"] = old
	report := archiveReport(st, r, now)
	if len(report.Alerts) != 1 || !report.Alerts[0].Notify || report.Alerts[0].Severity != Warning {
		t.Fatal(report)
	}
	id := report.Alerts[0].ID
	r.status.Machines["box"] = m
	for _, change := range []string{"deescalated", "unchanged"} {
		now = now.Add(time.Minute)
		d := archiveReport(st, r, now)
		if len(d.Alerts) != 1 || len(d.Resolved) != 0 || *d.Work.ArchivedUnverified != 1 ||
			*d.Work.CleanupActive != 0 || *d.Work.Releases != 1 || d.Summary.Notify != 0 {
			t.Fatal(d)
		}
		a := d.Alerts[0]
		var output bytes.Buffer
		d.render(&output, Result{Status: "ok"})
		if !strings.Contains(output.String(), "Limpezas ativas 0 · arquivos sem confirmação 1") ||
			!strings.Contains(output.String(), "A reserva mantém-se.") {
			t.Fatal(output.String())
		}
		if a.ID != id || a.Change != change || a.Code != "release_pending" || a.Severity != Info ||
			a.Evidence.Reason != "archived_unverified" || a.Evidence.Values["heldCents"] != 17 ||
			!slices.Equal(a.Evidence.Codes, []string{"release_proof_missing"}) ||
			!slices.Equal(a.Action.Argv, []string{"fleet", "operation", "releases", "--json"}) {
			t.Fatal(a)
		}
	}
	m.ReleaseBlocker, m.ReleaseState = "check_not_due", "cleanup_pending"
	r.status.Machines["box"] = m
	next := archiveReport(st, r, now.Add(time.Minute))
	if len(next.Alerts) != 1 || next.Alerts[0].ID != id || !next.Alerts[0].Notify ||
		next.Alerts[0].Change != "escalated" || *next.Work.CleanupActive != 1 || *next.Work.ArchivedUnverified != 0 {
		t.Fatal(next)
	}
}

func TestArchiveRequiresMatchingObservedFacts(t *testing.T) {
	for name, change := range map[string]func(*machine, *operation){
		"unknown blocker":   func(m *machine, _ *operation) { m.ReleaseBlocker = "unknown" },
		"live":              func(m *machine, _ *operation) { m.Phase = "ready" },
		"external":          func(m *machine, _ *operation) { m.Managed = false },
		"different":         func(m *machine, _ *operation) { m.Generation++ },
		"manual":            func(m *machine, _ *operation) { m.Reason = "archive_manual" },
		"pending":           func(_ *machine, o *operation) { o.Status = "uncertain" },
		"other action":      func(_ *machine, o *operation) { o.Action = "remove" },
		"missing reason":    func(_ *machine, o *operation) { o.Reason = "" },
		"misleading reason": func(_ *machine, o *operation) { o.Reason = "archived_unverified" },
		"other provider":    func(m *machine, _ *operation) { m.Provider = "other" },
	} {
		t.Run(name, func(t *testing.T) {
			r := archivedReadings()
			m, op := r.status.Machines["box"], r.operations["retire"]
			change(&m, &op)
			r.status.Machines["box"], r.operations["retire"] = m, op
			d := archiveReport(newState(), r, time.Now())
			if *d.Work.ArchivedUnverified != 0 || *d.Work.CleanupActive == 0 || d.Summary.Notify == 0 {
				t.Fatal(d)
			}
		})
	}
}

func TestArchiveCountsRequireCompleteSources(t *testing.T) {
	r := archivedReadings()
	r.source("operations").Status = sourceFailed
	r.operations = nil
	d := archiveReport(newState(), r, time.Now())
	if d.Complete || d.Work.Releases != nil || d.Work.CleanupActive != nil || d.Work.ArchivedUnverified != nil ||
		len(d.Alerts) != 1 || d.Alerts[0].Severity == Info {
		t.Fatal(d)
	}
}

func TestArchiveInconsistentOrPartialSourceKeepsWarning(t *testing.T) {
	for _, k := range []string{"status", "operations", "changed"} {
		t.Run(k, func(t *testing.T) {
			r := archivedReadings()
			if k == "changed" {
				r.status.Operations["retire"] = "uncertain"
			} else {
				r.source(k).Status = sourceFailed
			}
			d := archiveReport(newState(), r, time.Now())
			if len(d.Alerts) != 1 || d.Alerts[0].Severity != Warning || !d.Alerts[0].Notify {
				t.Fatal(d)
			}
			if k != "changed" && (d.Complete || d.Work.Releases != nil || d.Work.CleanupActive != nil || d.Work.ArchivedUnverified != nil) {
				t.Fatal(d)
			}
		})
	}
}

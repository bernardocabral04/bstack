package control

import (
	"errors"
	"strconv"
	"testing"
	"time"
)

func TestDaemonProbeMonthAtFive(t *testing.T) {
	s := &State{Machines: map[string]*Machine{}, Operations: map[string]*Operation{}}
	for i := range 5 {
		name := "vm-" + strconv.Itoa(i)
		s.Machines[name] = &Machine{Endpoint: Endpoint{Name: name, Generation: 1}}
	}
	now := time.Unix(1600000000, 0)
	for slot := range 30 * 24 * 12 {
		s.pruneProbes(now)
		for name, m := range s.Machines {
			m.Observed = now
			id := name + "-" + strconv.Itoa(slot)
			o := &Operation{AutomaticProbe: true, Created: now, Status: "completed"}
			o.ID, o.Name, o.Generation, o.Action, o.Steps = id, name, 1, "health", []string{"observe"}
			s.Operations[id] = o
		}
		if len(s.Operations) > 5*12 {
			t.Fatalf("slot %d: %d observations", slot, len(s.Operations))
		}
		now = now.Add(5 * time.Minute)
	}
}

func TestDaemonProbeRetentionAndCheckpoint(t *testing.T) {
	e := lab(t)
	now := e.now()
	e.Now = func() time.Time { return now }
	submit(t, e, create("alpha"), "completed")
	manual := Request{ID: "probe-" + NewID(), Action: "health", Name: "alpha", Generation: 1}
	submit(t, e, manual, "completed")
	tick := func() *State {
		t.Helper()
		if err := e.Tick(ctx, "owner"); err != nil {
			t.Fatal(err)
		}
		return state(t, e)
	}
	now = now.Add(6 * time.Minute)
	first := tick()
	var probe *Operation
	for _, o := range first.Operations {
		if o.AutomaticProbe {
			probe = o
		}
	}
	if probe == nil || probe.Status != "completed" {
		t.Fatal(probe)
	}
	now = now.Add(6 * time.Minute)
	tick()
	now = now.Add(61 * time.Minute)
	after := tick()
	if after.Operations[probe.ID] != nil || after.Operations[manual.ID] == nil {
		t.Fatal("pruned the wrong observation")
	}
	if err := ckptSuccessor(first, after); err != nil {
		t.Fatal(err)
	}
	delete(after.Operations, manual.ID)
	if !errors.Is(ckptSuccessor(first, after), ErrConflict) {
		t.Fatal("lost a user operation")
	}
}

func TestDaemonProbeKeepsEvidence(t *testing.T) {
	now := time.Now()
	m := &Machine{Endpoint: Endpoint{Name: "alpha", Generation: 1}, Observed: now}
	s := &State{Machines: map[string]*Machine{"alpha": m}, Operations: map[string]*Operation{}}
	add := func(id, status, reason string) *Operation {
		o := &Operation{AutomaticProbe: true, Created: now.Add(-2 * time.Hour), Status: status, Reason: reason}
		o.ID, o.Name, o.Generation, o.Action, o.Steps = id, m.Name, 1, "health", []string{"observe"}
		s.Operations[id] = o
		return o
	}
	add("busy", "failed", "busy")
	add("done", "completed", "")
	add("unknown", "uncertain", "lost_reply")
	add("pending", "running", "").Pending = &Call{Action: "observe"}
	add("manual", "completed", "").AutomaticProbe = false
	add("recent", "completed", "").Created = now.Add(-time.Minute)
	s.pruneProbes(now)
	if len(s.Operations) != 5 || s.Operations["done"] != nil || (&Engine{}).warmTaint(s, m) != warmForeign {
		t.Fatal(s.Operations)
	}
	m.Generation++
	s.pruneProbes(now)
	if len(s.Operations) != 4 || s.Operations["busy"] != nil {
		t.Fatal("old generation")
	}
}

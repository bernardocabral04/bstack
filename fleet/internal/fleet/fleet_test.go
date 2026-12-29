package fleet

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func sample(t *testing.T) Snapshot {
	t.Helper()
	s, err := Replay("../../testdata/snapshot.json")
	if err != nil {
		t.Fatal(err)
	}
	return s
}

func TestRoute(t *testing.T) {
	for _, c := range []struct {
		task, origin               string
		urgent, macBusy, linuxBusy bool
		action, target             string
	}{
		{"normal", "macbook", false, true, true, "local", "macbook"},
		{"normal", "linux-box-1", true, true, true, "local", "linux-box-1"},
		{"ios", "linux-box-1", true, true, false, "wait", ""},
		{"desktop", "linux-box-1", false, false, true, "remote", "macbook"},
		{"desktop", "macbook", false, false, false, "local", "macbook"},
		{"tests", "macbook", false, false, false, "remote", "linux-box-1"},
		{"tests", "macbook", false, false, true, "wait", ""},
		{"build", "macbook", true, false, true, "local", "macbook"},
		{"audit", "macbook", true, true, true, "wait", ""},
		{"long", "linux-box-1", true, false, false, "local", "linux-box-1"},
		{"long", "linux-box-1", true, false, true, "wait", ""},
		{"scheduled", "macbook", true, false, true, "wait", ""},
	} {
		s := sample(t)
		s.Local = c.origin
		for name, busy := range map[string]bool{"macbook": c.macBusy, "linux-box-1": c.linuxBusy} {
			o := s.Observations[name]
			o.Blockers = []string{}
			if busy {
				o.Blockers = []string{"RAM", "disco", "carga", "slots"}
			}
			s.Observations[name] = o
		}
		p, ok := PlanRoute(c.task, s.Local, c.urgent)
		if !ok {
			t.Fatal(c)
		}
		d := s.Decide(p, s.Observations["macbook"].At)
		target := ""
		if d.Target != nil {
			target = *d.Target
		}
		if d.Action != c.action || target != c.target || (d.Action == "wait" && len(d.Reasons) == 0) {
			t.Errorf("%+v => %+v", c, d)
		}
	}
}

func TestRefuseUnverifiedDestination(t *testing.T) {
	s := sample(t)
	p, _ := PlanRoute("tests", s.Local, false)
	original := s.Observations[p.Preferred]
	original.Blockers = []string{}
	original.Jobs = 0
	for _, c := range []struct {
		code   string
		change func(*Observation)
	}{
		{"identity_mismatch", func(o *Observation) { o.Host = "other" }},
		{"identity_mismatch", func(o *Observation) { o.Environment = "other" }},
		{"identity_mismatch", func(o *Observation) { o.Matches = false }},
		{"identity_mismatch", func(o *Observation) { o.Machine = "macbook" }},
		{"stale_observation", func(o *Observation) { o.At = o.At.Add(-MaxAge - time.Second) }},
		{"stale_observation", func(o *Observation) { o.At = o.At.Add(time.Second) }},
		{"unconfirmed", func(o *Observation) { o.Blockers = nil }},
		{"unconfirmed", func(o *Observation) { *o = Observation{} }},
	} {
		o := original
		c.change(&o)
		s.Observations[p.Preferred] = o
		d := s.Decide(p, original.At)
		if d.Target != nil || d.Action != "wait" || len(d.Reasons) != 1 || d.Reasons[0].Code != c.code {
			t.Errorf("want %s, got %+v", c.code, d)
		}
	}
	delete(s.Machines, p.Preferred)
	if d := s.Decide(p, original.At); d.Action != "wait" || d.Reasons[0].Code != "unknown_machine" {
		t.Fatal(d)
	}
}

func TestIdentity(t *testing.T) {
	inv := sample(t).Inventory
	inv.Local = ""
	if err := inv.identify("dhcp", "mac-test", "wrong", nil); err != nil || inv.Local != "" {
		t.Fatal(err, inv.Local)
	}
	if err := inv.identify("dhcp", "mac-test", "env-mac", nil); err != nil || inv.Local != "macbook" {
		t.Fatal(err, inv.Local)
	}
	local := inv.Machines["macbook"]
	local.Use = "local"
	if err := inv.identify("mac-test", "", "env-mac", &local); err != nil || len(inv.Machines) != 2 || inv.Machines["macbook"].Use == "local" {
		t.Fatal("overrode shared record")
	}
	local.Host = "new"
	if err := inv.identify("new", "", "env-mac", &local); err == nil {
		t.Fatal("reused environment")
	}
	local.Environment = "env-new"
	if err := inv.identify("new", "", "env-new", &local); err != nil || inv.Local != "new" || len(inv.Machines) != 3 {
		t.Fatal(err, inv.Local)
	}
}

func TestLocalRegistration(t *testing.T) {
	home := t.TempDir()
	write := func(rel string, value any) {
		t.Helper()
		path := filepath.Join(home, rel)
		if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			t.Fatal(err)
		}
		b, err := json.Marshal(value)
		if err != nil {
			t.Fatal(err)
		}
		if err = os.WriteFile(path, b, 0600); err != nil {
			t.Fatal(err)
		}
	}
	inv := sample(t).Inventory
	write(".agents/fleet/machines.json", inv.Machines)
	write(".agents/fleet/devices.json", inv.Devices)
	write(".agents/.local/machine.json", inv.Machines["macbook"])
	write(".t3/userdata/environment-id", nil)
	path := filepath.Join(home, ".t3/userdata/environment-id")
	if err := os.WriteFile(path, []byte("env-mac\n"), 0600); err != nil {
		t.Fatal(err)
	}
	if got, err := loadInventory(home, "mac-test", ""); err != nil || got.Local != "macbook" {
		t.Fatal(err, got)
	}
	if _, err := loadInventory(home, "other", ""); err == nil {
		t.Fatal("foreign registration")
	}
	reg := filepath.Join(home, ".agents/.local/machine.json")
	if err := os.Rename(reg, reg+".bak"); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(reg+".bak", reg); err != nil {
		t.Fatal(err)
	}
	if _, err := loadInventory(home, "mac-test", ""); err == nil {
		t.Fatal("followed symlink")
	}
}

func TestMissingMetric(t *testing.T) {
	s := sample(t)
	raw, err := json.Marshal(s.Observations["macbook"])
	if err != nil {
		t.Fatal(err)
	}
	var fields map[string]any
	if err = json.Unmarshal(raw, &fields); err != nil {
		t.Fatal(err)
	}
	delete(fields, "heavy_jobs")
	raw, err = json.Marshal(fields)
	if err != nil {
		t.Fatal(err)
	}
	var obs Observation
	if err = json.Unmarshal(raw, &obs); err != nil {
		t.Fatal(err)
	}
	if code := s.Check("macbook", obs, obs.At); code != "unconfirmed" {
		t.Fatalf("missing job count: %s", code)
	}
}

func TestDuplicateAndConflictingInventory(t *testing.T) {
	for _, field := range []string{"host", "environment", "device"} {
		inv := sample(t).Inventory
		m := inv.Machines["linux-box-1"]
		switch field {
		case "host":
			m.Host = inv.Machines["macbook"].Host
		case "environment":
			m.Environment = inv.Machines["macbook"].Environment
		case "device":
			inv.Devices["macbook"] = inv.Devices["phone"]
		}
		inv.Machines["linux-box-1"] = m
		if err := inv.validate(); err == nil {
			t.Errorf("%s conflict ignored", field)
		}
	}
}

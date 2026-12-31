package monitoring

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

type rollbackLab struct {
	dir, live, before, first, id string
}

func rollbackFixture(t *testing.T) rollbackLab {
	t.Helper()
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	dir := filepath.Join(home, ".local", "state", "fleet", "monitor")
	l := rollbackLab{dir: dir, live: filepath.Join(dir, "live.json"),
		before: filepath.Join(dir, "live.rollback.before.json"), first: filepath.Join(dir, "live.rollback.first.json")}
	unlock, err := lockState(l.live, 0)
	if err != nil {
		t.Fatal(err)
	}
	unlock()
	st, r, now := newState(), archivedReadings(), time.Unix(1000, 0).UTC()
	op := r.operations["retire"]
	op.Created = now.Add(-time.Minute)
	r.operations["retire"] = op
	m := r.status.Machines["box"]
	legacy := m
	legacy.ReleaseState, legacy.ReleaseBlocker = "", ""
	r.status.Machines["box"] = legacy
	for phase, name := range []string{l.before, l.first, l.live} {
		report := archiveReport(st, r, now)
		l.id = report.Alerts[0].ID
		for _, k := range []string{"status", "operations"} {
			st.Sources[k] = sourceMemory{LastOK: now, Records: phase + 1}
		}
		if err := saveState(name, st); err != nil {
			t.Fatal(err)
		}
		r.status.Machines["box"] = m
		now = now.Add(time.Minute)
	}
	return l
}

func rollbackBytes(t *testing.T, path string) []byte {
	t.Helper()
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func rollbackCall(t *testing.T, want int, args ...string) (int, string) {
	t.Helper()
	var out, stderr bytes.Buffer
	code := Run(append([]string{"rollback", "--json"}, args...), &out, &stderr)
	var reply struct {
		Command string
		Status  string
		Data    struct {
			Restore    int
			PlanSHA256 string
		}
		Reasons []reason
	}
	if code != want || stderr.Len() != 0 || json.Unmarshal(out.Bytes(), &reply) != nil ||
		reply.Command != "monitor rollback" || (want != 0 && len(reply.Reasons) == 0) ||
		strings.Contains(out.String(), "box.1") || strings.Contains(out.String(), "retire") {
		t.Fatalf("rollback %v: got %d %q %q", args, code, out.String(), stderr.String())
	}
	return reply.Data.Restore, reply.Data.PlanSHA256
}

func TestRollbackOnlyAdaptsPreviouslyAnnouncedArchives(t *testing.T) {
	l := rollbackFixture(t)
	before, current := rollbackBytes(t, l.before), rollbackBytes(t, l.live)
	n, pin := rollbackCall(t, 0)
	if n != 1 || len(pin) != 64 || !bytes.Equal(rollbackBytes(t, l.live), current) {
		t.Fatal("bad plan")
	}
	rollbackCall(t, 3, "--apply", "--expect", strings.Repeat("0", 64))
	if !bytes.Equal(rollbackBytes(t, l.live), current) {
		t.Fatal("invalid request wrote state")
	}
	if n, _ := rollbackCall(t, 0, "--apply", "--expect", pin); n != 1 {
		t.Fatal("unexpected applied count")
	}
	st, err := loadState(l.live)
	a := st.Alerts[l.id]
	if err != nil || a.Severity != Warning || a.Notify || !a.Announced || a.Change != "unchanged" ||
		a.LastSeen.Unix() != 1120 || a.Changed.Unix() != 1060 || st.Sources["status"].Records != 3 ||
		a.Evidence.Reason != "archived" || len(a.Evidence.Codes) != 0 || !bytes.Equal(rollbackBytes(t, l.before), before) {
		t.Fatal(err, a)
	}
	rollbackCall(t, 3, "--apply", "--expect", pin)
}

func TestRollbackCapturesExclusiveCopies(t *testing.T) {
	l := rollbackFixture(t)
	base, first := rollbackBytes(t, l.before), rollbackBytes(t, l.first)
	for _, file := range []string{l.before, l.first} {
		if err := os.Remove(file); err != nil {
			t.Fatal(err)
		}
	}
	rollbackCall(t, 4, "--capture", "before") // the current state already contains information alerts
	rollbackCall(t, 4, "--capture", "first")
	for _, step := range []struct {
		tag, dest string
		raw       []byte
	}{{"before", l.before, base}, {"first", l.first, first}} {
		if err := os.WriteFile(l.live, step.raw, 0600); err != nil {
			t.Fatal(err)
		}
		rollbackCall(t, 0, "--capture", step.tag)
		rollbackCall(t, 3, "--capture", step.tag)
		fi, err := os.Lstat(step.dest)
		if err != nil || fi.Mode().Perm() != 0600 || !bytes.Equal(rollbackBytes(t, step.dest), step.raw) ||
			!bytes.Equal(rollbackBytes(t, l.live), step.raw) {
			t.Fatal("snapshot not preserved", err)
		}
	}
	if n, _ := rollbackCall(t, 0); n != 1 {
		t.Fatal("rollback immediately after the first poll", n)
	}
}

func TestRollbackRefusesConcurrentReadersAndStalePlans(t *testing.T) {
	l := rollbackFixture(t)
	raw := rollbackBytes(t, l.live)
	_, pin := rollbackCall(t, 0)
	unlock, err := lockState(l.live, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer unlock()
	rollbackCall(t, 3)
	rollbackCall(t, 3, "--apply", "--expect", pin)
	unlock()
	if !bytes.Equal(raw, rollbackBytes(t, l.live)) {
		t.Fatal("concurrent write")
	}
	st, _ := loadState(l.live)
	st.Sources["warm"] = sourceMemory{Failures: 1}
	if err := saveState(l.live, st); err != nil {
		t.Fatal(err)
	}
	changed := rollbackBytes(t, l.live)
	rollbackCall(t, 3, "--apply", "--expect", pin)
	if !bytes.Equal(changed, rollbackBytes(t, l.live)) {
		t.Fatal("overwrote a later poll")
	}
}

func TestRollbackRefusesReplacedInputEvenWithTheSameBytes(t *testing.T) {
	l := rollbackFixture(t)
	for _, path := range []string{l.live, l.before, l.first, l.live + ".lock"} {
		_, pin := rollbackCall(t, 0)
		content := rollbackBytes(t, path)
		if err := os.WriteFile(path+".next", content, 0600); err != nil {
			t.Fatal(err)
		}
		if err := os.Rename(path+".next", path); err != nil {
			t.Fatal(err)
		}
		rollbackCall(t, 3, "--apply", "--expect", pin)
	}
}

func TestRollbackRechecksAllFilesUnderLock(t *testing.T) {
	l := rollbackFixture(t)
	files, unlock, err := openRollback("")
	if err != nil {
		t.Fatal(err)
	}
	defer unlock()
	original := rollbackBytes(t, l.live)
	if err := os.WriteFile(l.first, []byte("{}"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := files.commit("", files.before.raw); err != errChanged || !bytes.Equal(rollbackBytes(t, l.live), original) {
		t.Fatal("unexpected substitution", err)
	}
}

func TestRollbackDoesNotHideNewEpisodesOrUnannouncedAlerts(t *testing.T) {
	for _, change := range []string{"resolved", "reopened", "unverified", "critical", "unannounced", "new"} {
		t.Run(change, func(t *testing.T) {
			l := rollbackFixture(t)
			for _, name := range []string{l.before, l.first, l.live} {
				st, err := loadState(name)
				if err != nil {
					t.Fatal(err)
				}
				a := st.Alerts[l.id]
				if change == "unannounced" {
					a.Announced = false
				}
				if name == l.live {
					switch change {
					case "resolved":
						a.State, a.Resolution, a.Change = stateResolved, "condition_cleared", "resolved"
					case "unverified":
						a.State, a.Unverified = stateUnverified, "source_unavailable"
					case "reopened":
						a.Occurrences++
						a.FirstSeen, a.Changed, a.Change, a.Announced = a.LastSeen, a.LastSeen, "reopened", false
					case "critical":
						a.Severity, a.Change = Critical, "escalated"
					}
				}
				st.Alerts[l.id] = a
				if change == "new" && name != l.live {
					delete(st.Alerts, l.id)
				}
				if err := saveState(name, st); err != nil {
					t.Fatal(err)
				}
			}
			raw := rollbackBytes(t, l.live)
			n, pin := rollbackCall(t, 0)
			if n != 0 {
				t.Fatal("masked a legitimate future notification", n)
			}
			rollbackCall(t, 3, "--apply", "--expect", pin)
			if !bytes.Equal(rollbackBytes(t, l.live), raw) {
				t.Fatal("unreviewed episode changed")
			}
		})
	}
}

func TestRollbackRefusesChangedArchiveFacts(t *testing.T) {
	for name, amend := range map[string]func(*Alert){
		"price":       func(a *Alert) { a.Evidence.Values["heldCents"]++ },
		"operation":   func(a *Alert) { a.Evidence.Operation = "new" },
		"cause":       func(a *Alert) { a.Evidence.Codes = []string{"identity_incomplete"} },
		"evidence":    func(a *Alert) { a.Evidence.Proof = a.Evidence.Proof.Add(time.Minute) },
		"subject":     func(a *Alert) { a.Subject.Generation++ },
		"action":      func(a *Alert) { a.Action.Argv[1] = "changed" },
		"first seen":  func(a *Alert) { a.FirstSeen = a.FirstSeen.Add(time.Second) },
		"first poll":  func(a *Alert) { a.Changed = a.Changed.Add(time.Second) },
		"last poll":   func(a *Alert) { a.LastSeen = a.LastSeen.Add(-time.Hour) },
		"lost notice": func(a *Alert) { a.Announced = false },
	} {
		t.Run(name, func(t *testing.T) {
			l := rollbackFixture(t)
			st, err := loadState(l.live)
			if err != nil {
				t.Fatal(err)
			}
			a := st.Alerts[l.id]
			amend(&a)
			st.Alerts[l.id] = a
			if err := saveState(l.live, st); err != nil {
				t.Fatal(err)
			}
			raw := rollbackBytes(t, l.live)
			rollbackCall(t, 3)
			if !bytes.Equal(rollbackBytes(t, l.live), raw) {
				t.Fatal("conflict overwrote state")
			}
		})
	}
}

func TestRollbackRefusesRedirectedOrCorruptFiles(t *testing.T) {
	for name, replace := range map[string]func(rollbackLab) error{
		"public":    func(l rollbackLab) error { return os.Chmod(l.live, 0644) },
		"snapshot":  func(l rollbackLab) error { return os.Chmod(l.before, 0640) },
		"directory": func(l rollbackLab) error { return os.Chmod(l.dir, 0755) },
		"hard link": func(l rollbackLab) error { return os.Link(l.live, l.live+".alias") },
		"lock link": func(l rollbackLab) error { return os.Link(l.live+".lock", l.live+".alias") },
		"symlink": func(l rollbackLab) error {
			if err := os.Remove(l.before); err != nil {
				return err
			}
			return os.Symlink(l.live, l.before)
		},
		"ancestor": func(l rollbackLab) error {
			path := filepath.Dir(l.dir)
			if err := os.Rename(path, path+".moved"); err != nil {
				return err
			}
			return os.Symlink(path+".moved", path)
		},
		"wrong schema": func(l rollbackLab) error {
			return os.WriteFile(l.before, []byte(`{"version":2,"sources":{},"alerts":{}}`), 0600)
		},
		"duplicate key": func(l rollbackLab) error {
			return os.WriteFile(l.first, []byte(`{"version":1,"version":1,"sources":{},"alerts":{}}`), 0600)
		},
		"trailing value": func(l rollbackLab) error {
			return os.WriteFile(l.first, []byte(`{"version":1,"sources":{},"alerts":{}}{}`), 0600)
		},
	} {
		t.Run(name, func(t *testing.T) {
			l := rollbackFixture(t)
			raw := rollbackBytes(t, l.live)
			if err := replace(l); err != nil {
				t.Fatal(err)
			}
			rollbackCall(t, 4)
			if !bytes.Equal(rollbackBytes(t, l.live), raw) {
				t.Fatal("invalid input changed live state")
			}
		})
	}
}

func TestRollbackRefusesArgumentsOutsideTheProtocol(t *testing.T) {
	l := rollbackFixture(t)
	for _, args := range [][]string{
		{"--state", l.live}, {"--fleet", "/bin/true"}, {"--simulate"}, {"--no-state"}, {"--home", l.dir},
		{"--capture", "../before"}, {"--capture", "before", "--apply"}, {"--capture"}, {"--json"},
		{"--apply"}, {"--expect", strings.Repeat("0", 64)}, {"--apply", "--expect", "unknown"},
	} {
		rollbackCall(t, 2, args...)
	}
}

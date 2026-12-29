package control

import (
	"slices"
	"strings"
	"testing"
	"time"
)

func TestMigrationCheckpointQuarantine(t *testing.T) {
	e, q := migrationLab(t)
	if held, err := e.reserveMigration(q); err != nil || held.State != "held" {
		t.Fatal(held, err)
	}
	if !slices.Contains(ckptAttention(state(t, e)), "migration_held:"+q.ID+":second") {
		t.Fatal("missing reservation warning")
	}
	if err := e.update(func(s *State) error {
		s.Machines["second"].Phase = "quarantined"
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	reply, err := e.reserveMigration(migrationRequest{Version: 1, ID: q.ID, Job: q.Job, Generation: q.Generation, Op: "commit"})
	if err != nil || reply.State != "released" || reply.Reason != "approval_withdrawn" {
		t.Fatal(reply, err)
	}
}

func migrationLab(t *testing.T) (*Engine, migrationRequest) {
	t.Helper()
	e := lab(t)
	submit(t, e, create("second"), "completed")
	m := state(t, e).Machines["second"]
	w := &e.Policy.Workloads
	w.MigrationTargets = map[string]string{"second": hash("machine-key")}
	w.Targets = map[string]WorkTarget{"second": {Generation: m.Generation, Environment: m.EnvironmentID, Boot: m.BootID, External: m.ExternalID, Modes: []string{"thread"}}}
	return e, migrationRequest{Version: 1, ID: hash("request"), Job: "project:1", Generation: 2, Op: "acquire", Profile: m.Profile.Name, Attempt: 1, Limits: &migrationLimits{Machines: 1, Seconds: 600}}
}

func TestMigrationExclusive(t *testing.T) {
	e, q := migrationLab(t)
	type answer struct {
		l   MigrationLease
		err error
	}
	results := make(chan answer, 2)
	for _, job := range []string{"project:1", "project:2"} {
		go func(r migrationRequest) {
			r.Job = job
			r.ID = hash(job)
			l, err := e.reserveMigration(r)
			results <- answer{l, err}
		}(q)
	}
	a, b := <-results, <-results
	if b.l.active() {
		a, b = b, a
	}
	if a.err != nil || b.err != nil || a.l.State != "held" || b.l.State != "refused" {
		t.Fatal(a, b)
	}
	if _, err := e.RunJob(ctx, "compute", q.Profile, "second", "unrelated", []string{"git", "status"}); err != ErrBusy {
		t.Fatal(err)
	}
	if got := state(t, e); got.Version != 9 || !got.busy("second") {
		t.Fatal(got)
	}
}

func TestMigrationLifetime(t *testing.T) {
	e, q := migrationLab(t)
	held, err := e.reserveMigration(q)
	if err != nil || held.State != "held" {
		t.Fatal(held, err)
	}
	if again, err := e.reserveMigration(q); err != nil || again != held {
		t.Fatal(again, err)
	}
	q.Attempt++
	if _, err := e.reserveMigration(q); err != ErrConflict {
		t.Fatal(err)
	}
	op := migrationRequest{Version: 1, Op: "commit", ID: q.ID, Job: q.Job, Generation: q.Generation}
	for range 2 {
		if got, err := e.reserveMigration(op); err != nil || got.State != "committed" {
			t.Fatal(got, err)
		}
	}
	now := e.now()
	e.Now = func() time.Time { return now.Add(24 * time.Hour) }
	op.Op = "release"
	if got, err := e.reserveMigration(op); err != nil || got.State != "committed" {
		t.Fatal(got, err)
	}
	op.Op, op.Confirm = "finish", hash("wrong")
	if _, err := e.reserveMigration(op); err != ErrConflict {
		t.Fatal(err)
	}
	op.Confirm = held.Machine.Identity
	if got, err := e.reserveMigration(op); err != nil || got.State != "released" || state(t, e).busy("second") {
		t.Fatal(got, err)
	}
}

func TestMigrationRefusal(t *testing.T) {
	for _, test := range []string{"expiry", "withdrawn", "identity", "exclude", "bad-limit", "no-thread", "busy"} {
		t.Run(test, func(t *testing.T) {
			e, q := migrationLab(t)
			w := &e.Policy.Workloads
			switch test {
			case "identity":
				v := w.Targets["second"]
				v.Boot = "changed"
				w.Targets["second"] = v
			case "exclude":
				q.Exclude = []string{"second"}
			case "bad-limit":
				q.Limits.Seconds = 0
			case "no-thread":
				v := w.Targets["second"]
				v.Modes = []string{"compute"}
				w.Targets["second"] = v
				if w.valid() {
					t.Fatal("no thread grant")
				}
			case "busy":
				if _, err := e.RunJob(ctx, "compute", q.Profile, "second", "first", []string{"git", "status"}); err != nil {
					t.Fatal(err)
				}
			}
			got, err := e.reserveMigration(q)
			if test == "bad-limit" {
				if err != ErrInput {
					t.Fatal(err)
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			if test == "expiry" || test == "withdrawn" {
				if got.State != "held" {
					t.Fatal(got)
				}
				now := e.now()
				if test == "expiry" {
					e.Now = func() time.Time { return now.Add(600 * time.Second) }
				} else {
					w.MigrationTargets = nil
				}
				got, err = e.reserveMigration(migrationRequest{Version: 1, Op: "commit", ID: q.ID, Job: q.Job, Generation: q.Generation})
				if err != nil || got.State != "released" {
					t.Fatal(got, err)
				}
			} else if got.State != "refused" {
				t.Fatal(got)
			}
		})
	}
	if ReserveMigration(strings.NewReader(`{"version":1,"version":1}`), nil) != ErrInput {
		t.Fatal("duplicate key")
	}
}

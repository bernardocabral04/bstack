package control

import (
	"encoding/json"
	"strings"
	"testing"
	"time"
)

func projectQueueLab(t *testing.T) (*Engine, []string, []*Machine) {
	t.Helper()
	e, _ := warmLab(t)
	fill(t, e)
	s := state(t, e)
	candidates := e.WarmCandidates(s)
	first, second := s.Machines[candidates[0]], s.Machines[candidates[1]]
	args := []string{projectTask, "fleet", "sha256:" + hash("frozen-project"), "go", "test", "./private-package"}
	e.Policy.CloudPool = &CloudPool{Profile: "pilot", UseWarmProjects: true, Commands: [][]string{args}}
	e.Policy.Workloads.Compute.Supports = []string{projectTask, "receipt-v1"}
	e.Policy.Workloads.Targets = map[string]WorkTarget{second.Name: projectQueueGrant(second)}
	return e, args, []*Machine{first, second}
}

func projectQueueGrant(m *Machine) WorkTarget {
	return WorkTarget{m.Generation, m.EnvironmentID, m.ExternalID, m.BootID, []string{"compute"}}
}

func queueProject(t *testing.T, e *Engine, args []string) *State {
	t.Helper()
	r, err := e.EnqueueWarm(ctx, "build", args, false, time.Time{})
	if err != nil || r.(JobReply).Status != "queued" {
		t.Fatal(r, err)
	}
	s := state(t, e)
	raw, _ := json.Marshal(s.warmHead())
	if s.Version != 16 || len(s.warmHead().Queue.ProjectGrants) != 1 ||
		strings.Contains(string(raw), args[2]) || strings.Contains(string(raw), args[5]) {
		t.Fatal(string(raw))
	}
	return s
}

func TestWarmProjectQueueGeneration(t *testing.T) {
	e, args, slots := projectQueueLab(t)
	r, err := e.EnqueueWarm(ctx, "build", args, true, time.Time{})
	if err != nil || r.(Plan).Action != "enqueue" || len(state(t, e).Jobs) != 0 {
		t.Fatal(r, err)
	}
	s := queueProject(t, e, args)
	// The first candidate now has an explicit grant, but was excluded at enrollment.
	e.Policy.Workloads.Targets[slots[0].Name] = projectQueueGrant(slots[0])
	if err = e.update(func(s *State) error {
		s.Machines[slots[1].Name].Observed = e.now().Add(-6 * time.Minute)
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if err = e.dispatchWarmQueue(ctx, s.warmHead()); err != nil || state(t, e).warmHead().ID != "build" {
		t.Fatal("joined a later grant", err)
	}
	if err = e.update(func(s *State) error {
		s.Machines[slots[1].Name].Observed = e.now()
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	for range 2 {
		if err = e.dispatchWarmQueue(ctx, s.warmHead()); err != nil {
			t.Fatal(err)
		}
	}
	final := state(t, e)
	job := final.Jobs["build"]
	if job.Name != slots[1].Name || job.Status != "running" || job.ReceiptID == "" || job.ProjectSource != args[2][7:] ||
		final.Version != 11 || ckptSuccessor(s, final) != nil || job.Queue != nil {
		t.Fatal(job)
	}
	if replay, err := e.EnqueueWarm(ctx, "build", args, false, time.Time{}); err != nil || replay.(JobReply) != job.JobReply {
		t.Fatal("replayed admission", replay, err)
	}
	if _, err := e.CancelWarm(job.ID); err != ErrConflict {
		t.Fatal(err)
	}
	for _, change := range []func(*Job){
		func(j *Job) { j.Intent = hash("another-command") },
		func(j *Job) { j.ProjectSource = hash("other-project") },
		func(j *Job) { j.Boot = "other" },
		func(j *Job) { j.Generation++ },
		func(j *Job) { j.ReceiptID = "" },
	} {
		altered := job
		change(&altered)
		final.Jobs[job.ID] = altered
		if ckptSuccessor(s, final) == nil {
			t.Fatal("checkpoint accepted substituted dispatch")
		}
	}
}

func TestWarmProjectQueueWithdraw(t *testing.T) {
	for _, test := range []string{"command", "revision", "change-target", "boot", "generation", "reboot-and-regrant", "authority", "driver", "cancel", "drain", "profile", "checkpoint"} {
		t.Run(test, func(t *testing.T) {
			e, args, slots := projectQueueLab(t)
			s := queueProject(t, e, args)
			w := &e.Policy.Workloads
			target := slots[1]
			grant := w.Targets[target.Name]
			switch test {
			case "command":
				args[5] = "./other"
			case "revision":
				args[2] = "sha256:" + hash("changed")
			case "change-target":
				w.Targets = map[string]WorkTarget{slots[0].Name: projectQueueGrant(slots[0])}
			case "boot":
				grant.Boot = "new"
				w.Targets[target.Name] = grant
			case "generation":
				grant.Generation++
				w.Targets[target.Name] = grant
			case "reboot-and-regrant":
				if err := e.update(func(s *State) error {
					m := s.Machines[target.Name]
					m.BootID = "rebooted"
					w.Targets[m.Name] = projectQueueGrant(m)
					return nil
				}); err != nil {
					t.Fatal(err)
				}
			case "authority":
				w.Authority = &Authority{}
			case "driver":
				w.Compute.Supports = []string{"receipt-v1"}
			case "cancel":
				if _, err := e.CancelWarm("build"); err != nil {
					t.Fatal(err)
				}
			case "drain":
				e.Policy.Warm.Drain = true
			case "profile":
				e.Policy.CloudPool = nil
			case "checkpoint":
				e.ckptSanitize(s, e.now())
				if s.Jobs["build"].Reason != ckptReason || !s.validJobs() {
					t.Fatal(s.Jobs)
				}
				return
			}
			if err := e.dispatchWarmQueue(ctx, s.warmHead()); err != nil {
				t.Fatal(err)
			}
			next := state(t, e)
			j := next.Jobs["build"]
			if j.Status != "blocked" || j.Queue != nil || j.ReceiptID != "" || j.Name != "" ||
				test != "cancel" && j.Reason != "dispatch_withdrawn" || ckptSuccessor(s, next) != nil {
				t.Fatal(j)
			}
		})
	}
}

func TestWarmProjectQueueRequiresGrant(t *testing.T) {
	e, args, slots := projectQueueLab(t)
	deny := func(command []string) {
		t.Helper()
		if _, err := e.EnqueueWarm(ctx, "build", command, false, time.Time{}); err != ErrPolicy || len(state(t, e).Jobs) > 0 {
			t.Fatal("unexpected admission", err)
		}
	}
	deny([]string{firstTask})
	deny(append(args, "extra"))
	deny([]string{projectTask, "fleet", "sha256:" + hash("other"), "go", "test", "./private-package"})
	e.Policy.Workloads.Targets = nil
	deny(args)
	g := projectQueueGrant(slots[0])
	g.Modes = []string{"thread"}
	e.Policy.Workloads.Targets = map[string]WorkTarget{slots[0].Name: g}
	deny(args)
}

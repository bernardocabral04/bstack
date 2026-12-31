package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"os/signal"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"fleet/internal/control"
	"fleet/internal/fleet"
	"fleet/internal/profile"
	"fleet/internal/store"
)

type flags struct {
	pos, argv []string
	values    map[string]string
}

func splitCommand(args []string) ([]string, []string, bool) {
	if i := slices.Index(args, "--"); i >= 0 {
		return args[:i], args[i+1:], true
	}
	return args, nil, false
}

func flagsFor(args []string) (flags, error) {
	args, argv, split := splitCommand(args)
	f := flags{values: map[string]string{}, argv: argv}
	if split && (len(args) == 0 || len(argv) == 0 || (args[0] != "run" && args[0] != "thread")) {
		return f, control.ErrInput
	}
	for len(args) > 0 {
		k := args[0]
		args = args[1:]
		if !strings.HasPrefix(k, "-") {
			f.pos = append(f.pos, k)
			continue
		}
		if _, ok := f.values[k]; ok {
			return f, control.ErrInput
		}
		switch k {
		case "--pool", "--wait", "--provision", "--on", "--external-id", "--name", "--request-id", "--file", "--profile", "--generation", "--fault", "--expect", "--diagnostic", "--sha256", "--confirm", "--loss-sha256", "--receipt":
			if len(args) == 0 || args[0] == "" || strings.HasPrefix(args[0], "-") {
				return f, control.ErrInput
			}
			f.values[k] = args[0]
			args = args[1:]
		case "--stdin", "--notify-ready", "--json", "--simulate", "--dry-run", "--once", "--managed", "--enqueue", "--reuse-only", "--included-only", "--verify-only":
			f.values[k] = "true"
		default:
			return f, control.ErrInput
		}
	}
	if len(f.pos) == 0 {
		return f, control.ErrInput
	}
	return f, nil
}
func (f flags) allows(keys ...string) bool {
	for key := range f.values {
		if key != "--simulate" && key != "--json" && !slices.Contains(keys, key) {
			return false
		}
	}
	return true
}
func (f flags) mutation() (control.Request, error) {
	v, a := f.values, f.pos
	r := control.Request{Action: a[0], ID: v["--request-id"], Name: v["--name"], File: v["--file"], Profile: v["--profile"], Fault: v["--fault"]}
	if r.ID == "" {
		r.ID = control.NewID()
	}
	allowed := []string{"--request-id", "--dry-run", "--enqueue", "--fault"}
	if v["--enqueue"] != "" && v["--dry-run"] != "" {
		return r, control.ErrInput
	}
	switch a[0] {
	case "create", "add":
		allowed = append(allowed, "--name", "--file", "--profile")
		if len(a) < 2 || len(a) > 3 || len(a) == 3 && (a[0] != "add" || a[1] != "ssh") {
			return r, control.ErrInput
		}
		r.Provider = a[1]
		if len(a) == 3 {
			r.Target = a[2]
		}
		if r.Name == "" && r.Action == "create" {
			r.Name = control.DefaultName(r.Provider, r.ID)
		}
		if r.Name == "" && r.Provider == "local" {
			r.Name = "local"
		}
	case "apply", "verify", "recover", "wake", "drain", "destroy", "remove", "health":
		if len(a) != 2 {
			return r, control.ErrInput
		}
		r.Name = a[1]
		if r.Action == "apply" {
			allowed = append(allowed, "--profile", "--file")
		}
		allowed = append(allowed, "--generation")
		if raw, ok := v["--generation"]; ok {
			g, err := strconv.Atoi(raw)
			if err != nil || g < 1 {
				return r, control.ErrInput
			}
			r.Generation = g
		}
	case "mesh":
		if len(a) != 2 || a[1] != "reconcile" && a[1] != "verify" {
			return r, control.ErrInput
		}
		r.Action = "mesh-" + a[1]
		r.Name = "mesh"
	default:
		return r, control.ErrInput
	}
	if !f.allows(allowed...) {
		return r, control.ErrInput
	}
	return r, nil
}

func execute(ctx context.Context, f flags, r *result, progress io.Writer) (any, error) {
	a, v := f.pos, f.values
	r.Command = a[0]
	if a[0] == "adapter" {
		if len(a) != 3 || a[1] != "digest" || !f.allows() {
			return nil, control.ErrInput
		}
		r.Command = "adapter digest"
		return control.AdapterDigest(a[2])
	}
	if a[0] == "profile" {
		if len(a) != 3 || a[1] != "show" || !f.allows("--file") {
			return nil, control.ErrInput
		}
		r.Command = "profile show"
		r.Source = "profile"
		return profile.Load(v["--file"], a[2])
	}
	sim := v["--simulate"] != ""
	if lab, ok := v["--diagnostic"]; ok && a[0] == "daemon" {
		if !control.DiagnosticRelease(lab) || sim || len(a) != 2 || !slices.Contains([]string{"start", "watch", "status"}, a[1]) ||
			!f.allows("--diagnostic", "--once") || a[1] == "status" && v["--once"] != "" {
			return nil, control.ErrInput
		}
		home, err := os.UserHomeDir()
		if err != nil {
			return nil, err
		}
		r.Command, r.Source = "daemon "+a[1], "diagnostic"
		e, err := control.DiagnosticHome(home, provisionPython(), lab)
		if errors.Is(err, control.ErrMissing) {
			return nil, control.ErrPolicy
		}
		if err != nil {
			return nil, err
		}
		if a[1] == "status" {
			return e.DiagnosticStatus(ctx)
		}
		return "Ciclo do gestor de diagnóstico concluído.", e.DiagnosticDaemon(ctx, v["--once"] != "", a[1] == "watch")
	}
	e, err := control.Home(sim)
	if err != nil {
		return nil, err
	}
	if m := e.Policy.Manager; m != nil && m.Path != "" && a[0] != "daemon" {
		return nil, control.ErrPolicy
	}
	if sim {
		r.Source = "simulation"
	}
	operationResult := func(data any, err error) (any, error) {
		if op, ok := data.(*control.Operation); ok && op != nil && err == nil {
			r.RefusalDetail = e.ArdiaRefusal(op)
			if op.Status == "uncertain" || op.Status == "running" {
				r.Next = operationNext(op, e.ResumeTurnWait(op))
			}
		}
		return data, err
	}
	switch a[0] {
	case "warm":
		if len(a) != 2 || (a[1] != "status" && a[1] != "reconcile") || !f.allows() || len(f.argv) != 0 {
			return nil, control.ErrInput
		}
		r.Command = "warm " + a[1]
		if sim {
			e.Policy.Warm = demoWarm()
		}
		if e.Policy.Warm == nil {
			return nil, control.ErrPolicy
		}
		return e.Warm(ctx, a[1] == "reconcile")
	case "run", "thread":
		if v["--pool"] != "" {
			if len(a) != 1 || a[0] != "run" || v["--pool"] != "cloud" || !f.allows("--pool", "--request-id", "--wait", "--dry-run", "--enqueue", "--reuse-only") ||
				v["--enqueue"] != "" && v["--reuse-only"] != "" || len(f.argv) == 0 {
				return nil, control.ErrInput
			}
			r.Command = "run --pool cloud"
			if sim && len(f.argv) == 1 && f.argv[0] == "git-roundtrip-v1" {
				e.Policy.Warm = demoWarm()
				e.Policy.CloudPool = &control.CloudPool{Profile: "default", Provision: "anthropic", UseWarm: true, Commands: [][]string{f.argv}}
			}
			dry := v["--dry-run"] != ""
			id := v["--request-id"]
			if id == "" && v["--enqueue"] != "" {
				return nil, control.ErrInput
			}
			if id == "" {
				if !dry && !sim && (!interactive() || v["--json"] != "") && e.Policy.CloudPool != nil {
					return nil, control.ErrInput
				}
				id = control.NewID()
				if !dry && v["--json"] == "" && (sim || e.Policy.CloudPool != nil) {
					fmt.Fprintln(progress, "Pedido", id)
				}
			}
			seconds := 300
			if wait := v["--wait"]; wait != "" {
				seconds, err = strconv.Atoi(wait)
				if err != nil || seconds < 1 || seconds > 86400 {
					return nil, control.ErrInput
				}
			}
			until := time.Now().Add(time.Duration(seconds) * time.Second)
			run := e.CloudRun
			if v["--reuse-only"] != "" {
				run = e.ReuseCloud
			} else if v["--enqueue"] != "" {
				run = e.EnqueueWarm
				if v["--wait"] == "" {
					until = time.Time{}
				}
			}
			reply, err := run(ctx, id, f.argv, dry, until)
			if dry && err == nil {
				r.Status = "planned"
			}
			return operationResult(reply, err)
		}
		if len(a) != 1 || !f.allows("--on", "--name", "--request-id", "--stdin", "--provision", "--file", "--wait") || v["--file"] != "" && v["--provision"] == "" || v["--on"] == "" || v["--request-id"] == "" {
			return nil, control.ErrInput
		}
		var until time.Time
		if val := v["--wait"]; val != "" {
			seconds, err := strconv.Atoi(val)
			if err != nil || seconds < 1 || seconds > 86400 {
				return nil, control.ErrInput
			}
			until = time.Now().Add(time.Duration(seconds) * time.Second)
		}
		mode := "compute"
		if a[0] == "thread" {
			mode = "thread"
		}
		if v["--stdin"] != "" {
			if mode != "thread" || f.argv != nil {
				return nil, control.ErrInput
			}
			body, err := io.ReadAll(io.LimitReader(os.Stdin, 65537))
			if err != nil || len(body) > 65536 {
				return nil, control.ErrInput
			}
			f.argv = []string{string(body)}
		}
		var result any
		if provider := v["--provision"]; provider != "" {
			result, err = e.ProvisionJobUntil(ctx, mode, v["--on"], v["--name"], v["--request-id"], provider, v["--file"], f.argv, until)
		} else {
			result, err = e.RunJob(ctx, mode, v["--on"], v["--name"], v["--request-id"], f.argv)
		}
		if job, ok := result.(control.JobReply); ok && err == nil && !until.IsZero() {
			return e.WaitJob(ctx, job, until)
		}
		return result, err
	case "job":
		if len(a) == 3 && a[1] == "revoke-project" {
			if !f.allows("--receipt") || v["--receipt"] == "" {
				return nil, control.ErrInput
			}
			r.Command += " " + a[1]
			return e.RevokeProject(ctx, a[2], v["--receipt"])
		}
		if len(a) != 3 || !f.allows("--loss-sha256") || v["--loss-sha256"] != "" && a[1] != "discard" {
			return nil, control.ErrInput
		}
		r.Command += " " + a[1]
		if loss := v["--loss-sha256"]; loss != "" {
			return e.DiscardLostProject(ctx, a[2], loss)
		}
		if a[1] == "cancel-queued" {
			return e.CancelWarm(a[2])
		}
		if a[1] == "cancel-turn" {
			return e.CancelTurn(ctx, a[2])
		}
		return e.QueryJob(ctx, a[1], a[2])
	case "inference":
		if len(a) != 3 || !f.allows("--generation") || v["--json"] == "" {
			return nil, control.ErrInput
		}
		gen, err := strconv.Atoi(v["--generation"])
		if err != nil {
			return nil, control.ErrInput
		}
		r.Command += " " + a[1]
		return e.Infer(ctx, a[1], a[2], gen, os.Stdin)
	case "discover":
		if len(a) < 2 || len(a) > 3 || !f.allows("--name") || len(a) == 3 && a[1] != "ssh" {
			return nil, control.ErrInput
		}
		target := ""
		if len(a) == 3 {
			target = a[2]
		}
		return e.Discover(ctx, a[1], v["--name"], target)
	case "providers":
		if len(a) != 1 || !f.allows() {
			return nil, control.ErrInput
		}
		return e.Providers(), nil
	case "list", "status", "inspect", "doctor":
		if a[0] == "doctor" && len(a) == 2 && a[1] == "cloud" {
			if !f.allows("--file", "--profile") {
				return nil, control.ErrInput
			}
			r.Command = "doctor cloud"
			r.Capacity = &capacityEvidence{Basis: "local_policy"}
			if e.Simulated {
				r.Capacity.Basis = "simulation"
			}
			return e.CloudDoctor(v["--file"], v["--profile"])
		}
		if !f.allows("--managed") || len(a) != 1 && a[0] != "inspect" || a[0] == "inspect" && len(a) != 2 {
			return nil, control.ErrInput
		}
		s, err := e.Read()
		if err != nil {
			return nil, err
		}
		if a[0] == "inspect" {
			m := s.Machines[a[1]]
			if m == nil {
				return nil, control.ErrMissing
			}
			return e.MachineView(s, m), nil
		}
		if a[0] == "list" {
			return e.MachineViews(s), nil
		}
		if a[0] == "doctor" {
			return map[string]any{"providers": e.Providers(), "state": "ok", "policyVersion": e.Policy.Version, "mesh": e.Mesh(s)}, nil
		}
		pending := map[string]string{}
		for id, o := range s.Operations {
			if o.Status != "completed" && o.Status != "cancelled" {
				pending[id] = o.Status
			}
		}
		jobs := map[string]any{}
		for id, j := range s.Jobs {
			jobs[id] = map[string]any{"name": j.Name, "generation": j.Generation, "mode": j.Mode, "status": j.Status, "updatedAt": j.Updated}
		}
		answer := map[string]any{"machines": e.MachineViews(s), "jobs": jobs, "operations": pending, "mesh": e.Mesh(s)}
		moves := map[string]any{}
		for id, lease := range s.Migrations {
			if lease.State == "held" || lease.State == "committed" {
				moves[id] = map[string]any{"name": lease.Machine.Name, "state": lease.State, "expiresAt": lease.Expires}
			}
		}
		if len(moves) > 0 {
			answer["migrations"] = moves
		}
		return answer, nil
	case "checkpoint":
		if len(a) != 2 || !f.allows("--file") || v["--file"] == "" {
			return nil, control.ErrInput
		}
		r.Command += " " + a[1]
		return e.Checkpoint(a[1], v["--file"])
	case "replica":
		if len(a) != 2 || !f.allows() || sim {
			return nil, control.ErrInput
		}
		return e.ReplicaCommand(a[1])
	case "daemon":
		if sim && len(a) == 2 && a[1] == "start" {
			s, err := e.Read()
			if err != nil {
				return nil, err
			}
			for _, j := range s.Jobs {
				if j.Queue != nil {
					e.Policy.Warm = demoWarm()
					e.Policy.CloudPool = &control.CloudPool{Profile: "default", Provision: "anthropic", UseWarm: true, Commands: [][]string{{"git-roundtrip-v1"}}}
					break
				}
			}
		}
		if len(a) != 2 {
			return nil, control.ErrInput
		}
		switch a[1] {
		case "status":
			if !f.allows() {
				return nil, control.ErrInput
			}
			return e.DaemonStatus(ctx)
		case "start", "watch":
			if a[1] == "watch" && v["--notify-ready"] != "" && f.allows("--once", "--notify-ready") {
				return "Ciclo da reserva concluído.", e.WatchReady(ctx, v["--once"] != "", func() error {
					_, err := fmt.Fprintln(progress, "fleet-watch-ready")
					return err
				})
			}
			if !f.allows("--once") {
				return nil, control.ErrInput
			}
			if a[1] == "watch" {
				return "Ciclo da reserva concluído.", e.WatchManager(ctx, v["--once"] != "")
			}
			return "Ciclo do coordenador concluído.", e.Daemon(ctx, v["--once"] != "")
		default:
			return nil, control.ErrInput
		}
	case "operation":
		if len(a) == 2 && a[1] == "releases" && f.allows() {
			r.Command = "operation releases"
			return e.Releases()
		}
		if len(a) == 2 && a[1] == "release-audit" && v["--json"] != "" && f.allows() {
			r.Command = "operation release-audit"
			return e.ReleaseAudit()
		}
		if len(a) == 2 && a[1] == "record-evidence" && v["--stdin"] != "" && f.allows("--stdin", "--confirm") {
			r.Command = "operation record-evidence"
			return e.RecordEvidence(os.Stdin, v["--confirm"])
		}
		if len(a) == 2 && a[1] == "reconcile-release" && f.allows("--confirm") {
			r.Command = "operation reconcile-release"
			return e.ReconcileRelease(ctx, v["--confirm"])
		}
		if len(a) == 3 && a[1] == "confirm-release" && f.allows("--external-id", "--generation") {
			generation, err := strconv.Atoi(v["--generation"])
			if err != nil {
				return nil, control.ErrInput
			}
			r.Command = "operation confirm-release"
			return e.ConfirmRelease(a[2], v["--external-id"], generation)
		}
		if !f.allows() || len(a) != 3 {
			return nil, control.ErrInput
		}
		r.Command += " " + a[1]
		switch a[1] {
		case "get":
			return operationResult(e.Get(a[2]))
		case "resume":
			return operationResult(e.Resume(ctx, a[2]))
		case "cancel":
			return e.Cancel(a[2])
		}
		return nil, control.ErrInput
	case "mesh":
		if len(a) == 2 && a[1] == "ready" && f.allows("--expect") {
			r.Command = "mesh ready"
			expected := 0
			if raw := v["--expect"]; raw != "" {
				expected, err = strconv.Atoi(raw)
				if err != nil || expected < 2 {
					return nil, control.ErrInput
				}
			}
			return e.MeshReady(ctx, expected)
		}
		if len(a) == 2 && a[1] == "status" && f.allows() {
			s, err := e.Read()
			if err != nil {
				return nil, err
			}
			return e.Mesh(s), nil
		}
	}
	req, err := f.mutation()
	if err != nil {
		return nil, err
	}
	if v["--dry-run"] != "" {
		r.Status = "planned"
		return e.ProvisionPreview(req)
	}
	if v["--request-id"] == "" {
		if !sim && (!interactive() || v["--json"] != "") {
			return nil, control.ErrInput
		}
		if v["--json"] == "" {
			fmt.Fprintln(progress, "Pedido", req.ID)
		}
	}
	return e.Submit(ctx, req, v["--enqueue"] != "")
}

func interactive() bool {
	fi, err := os.Stdin.Stat()
	return err == nil && fi.Mode()&os.ModeCharDevice != 0
}
func operationNext(op *control.Operation, inspectWait bool) string {
	switch {
	case op.Stage == "cleanup_pending", op.Reason == "dispatch_withdrawn", op.Reason == "observation_expired":
		return "inspect " + op.Name + " --managed"
	case op.NeedsReconciliation():
		return "operation get " + op.ID
	case inspectWait:
		return "operation resume " + op.ID
	case op.Status == "running", op.Status == "queued":
		return "operation get " + op.ID
	case op.Status == "uncertain":
		p := op.Pending
		if p == nil || p.Action != "create" && p.Action != "adopt" && !op.ResumeRevisionCheck() {
			return "operation get " + op.ID
		}
	}
	return "operation resume " + op.ID
}

func controlRun(args []string, out, errOut io.Writer) int {
	r := result{Version: 1, Source: "fleet", Status: "ok", At: time.Now().UTC(), Reasons: []fleet.Reason{}}
	f, err := flagsFor(args)
	if err == nil {
		ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
		defer stop()
		r.Data, err = execute(ctx, f, &r, errOut)
	}
	code := 0
	if err != nil {
		if r.Command != "checkpoint release" || !errors.Is(err, control.ErrBusy) {
			r.Data = nil
		}
		switch {
		case errors.Is(err, control.ErrInput), errors.Is(err, profile.ErrInvalid):
			code = r.fail("invalid_arguments", "", 2)
		case errors.Is(err, control.ErrMissing):
			code = r.fail("not_found", "", 2)
		case errors.Is(err, control.ErrIdentity):
			code = r.fail("identity_incomplete", "", 3)
		case errors.Is(err, control.ErrEarlyRelease):
			code = r.fail("release_before_retirement", "", 3)
		case errors.Is(err, control.ErrConflict):
			code = r.fail("request_conflict", "", 2)
		case errors.Is(err, control.ErrTransportBlocked):
			code = r.fail("transport_recovery_blocked", "", 3)
		case errors.Is(err, control.ErrTransportUncertain):
			code = r.fail("transport_recovery_uncertain", "", 5)
		case errors.Is(err, control.ErrPolicy):
			code = r.fail("invalid_policy", "", 3)
		case errors.Is(err, control.ErrBusy), errors.Is(err, store.ErrBusy):
			code = r.fail("busy", "", 3)
		case errors.Is(err, store.ErrUncertain):
			code = r.fail("uncertain", "", 5)
		default:
			code = r.fail("coordinator_failure", "", 4)
		}
	} else if review, ok := r.Data.(control.EvidenceReview); ok && review.RecordedAt == nil {
		r.Status = "planned"
	} else if report, ok := r.Data.(control.ReleaseReport); ok && report.Pending > 0 {
		r.Status, code = "cleanup_pending", 5
	} else if audit, ok := r.Data.(control.ReleaseAudit); ok && !audit.Complete {
		r.Status, code = "unconfirmed", 5
		for _, reason := range audit.Reasons {
			r.Reasons = append(r.Reasons, fleet.Reason{Code: reason})
		}
	} else if item, ok := r.Data.(control.ReleaseCase); ok && !item.Released {
		r.Status, r.Next, code = "cleanup_pending", "operation releases", 5
		r.Reasons = append(r.Reasons, fleet.Reason{Code: item.Blocker})
	} else if warm, ok := r.Data.(control.WarmReport); ok && (warm.Ready < warm.Target || len(warm.Blockers) != 0) {
		code = 3
		r.Status = "blocked"
		for _, reason := range warm.Blockers {
			r.Reasons = append(r.Reasons, fleet.Reason{Code: reason})
		}
		if warm.Ready < warm.Target {
			r.Reasons = append(r.Reasons, fleet.Reason{Code: "capacity_below_target"})
		}
	} else if mesh, ok := r.Data.(control.MeshReadiness); ok && !mesh.Ready {
		code = 3
		r.Status = "blocked"
		for _, reason := range mesh.Reasons {
			r.Reasons = append(r.Reasons, fleet.Reason{Code: reason})
		}
	} else if report, ok := r.Data.(control.CloudReport); ok {
		r.Status = "planned"
		if report.Selected == "" {
			code = 3
			r.Status = "blocked"
			r.Reasons = append(r.Reasons, fleet.Reason{Code: "no_eligible_provider"})
		}
	} else if plan, ok := r.Data.(control.Plan); ok && r.Command == "run --pool cloud" && len(plan.Obstacles) > 0 && r.Status != "planned" {
		code = 3
		r.Status = "blocked"
		for _, reason := range plan.Obstacles {
			r.Reasons = append(r.Reasons, fleet.Reason{Code: reason})
		}
	} else if cloud, ok := r.Data.(control.CloudResult); ok {
		r.Status = cloud.Job.Status
		code = map[string]int{"blocked": 3, "failed": 4, "uncertain": 5}[r.Status]
		if cloud.Job.Reason != "" {
			r.Reasons = append(r.Reasons, fleet.Reason{Code: cloud.Job.Reason})
		}
		if op := cloud.Cleanup; op != nil && op.Status != "completed" {
			if cloud.Job.Status != "failed" {
				r.Status = "cleanup_pending"
				code = 3
			}
			if op.Status == "uncertain" {
				code = 5
			}
			if op.Status == "failed" {
				code = 4
			}
			r.Next = "operation get " + op.ID
			if op.Reason != "" {
				r.Reasons = append(r.Reasons, fleet.Reason{Code: op.Reason})
			}
		}
	} else if job, ok := r.Data.(control.JobReply); ok {
		r.Status = job.Status
		code = map[string]int{"queued": 3, "running": 3, "blocked": 3, "failed": 4, "uncertain": 5}[job.Status]
		if result := job.Result; result != nil && (result.Status == "pending" || result.Status == "unavailable") {
			r.Status = "blocked"
			code = 3
			r.Reasons = append(r.Reasons, fleet.Reason{Code: "result_" + result.Status})
		}
		if job.Status == "queued" || job.Status == "running" || job.Status == "uncertain" {
			r.Next = "job status " + job.ID
		}
		if job.Reason == "workload_approval_required" {
			r.Next = "inspect " + job.Name + " --managed"
		}
		if job.Reason != "" {
			r.Reasons = append(r.Reasons, fleet.Reason{Code: job.Reason})
		}
	} else if reply, ok := r.Data.(control.InferenceReceipt); ok {
		r.Status = reply.Status
		if reply.Status == "uncertain" {
			code = 5
		} else if reply.Status == "blocked" {
			code = 3
		}
		if reply.Reason != "" {
			r.Reasons = append(r.Reasons, fleet.Reason{Code: reply.Reason})
		}
	} else if receipt, ok := r.Data.(control.Reply); ok {
		r.Status = receipt.Status
		if receipt.Status != "ok" {
			code = map[string]int{"blocked": 3, "failed": 4, "uncertain": 5}[receipt.Status]
			r.Reasons = append(r.Reasons, fleet.Reason{Code: receipt.Reason})
		}
	} else if op, ok := r.Data.(*control.Operation); ok {
		r.Status = op.Status
		switch op.Status {
		case "queued", "running", "blocked":
			code = 3
		case "failed":
			code = 4
		case "uncertain":
			code = 5
		}
		if (code == 3 || code == 5) && r.Next == "" {
			r.Next = operationNext(op, false)
		}
		if op.Reason != "" {
			r.Reasons = append(r.Reasons, fleet.Reason{Code: op.Reason})
		}
	}
	if opts, _, _ := splitCommand(args); slices.Contains(opts, "--json") {
		if json.NewEncoder(out).Encode(r) != nil {
			return 4
		}
		return code
	}
	if err != nil {
		fmt.Fprintln(errOut, describe(r.Reasons))
		if r.Data != nil {
			_ = json.NewEncoder(errOut).Encode(r.Data)
		}
		if code == 2 {
			fmt.Fprintln(errOut, usage)
		}
		return code
	}
	if r.Source == "simulation" {
		fmt.Fprintln(out, "Simulação · estado isolado")
	}
	switch d := r.Data.(type) {
	case control.EvidenceReview:
		fmt.Fprintf(out, "Comprovativo do operador · %s · %s\n", r.Status, d.Kind)
		_ = json.NewEncoder(out).Encode(d)
	case control.ReleaseReport:
		fmt.Fprintf(out, "Limpezas ativas %d · arquivos sem confirmação %d\n", d.CleanupActive, d.ArchivedUnverified)
		amount := func(cents *int, currency string) string {
			if cents == nil {
				return "faturação desconhecida"
			}
			return fmt.Sprintf("%d cêntimos %s", *cents, currency)
		}
		for _, c := range d.Cases {
			reason := c.Blocker
			if reason == "" {
				reason = "check_available"
			}
			fmt.Fprintf(out, "%s · %s · %s · %s · %s\n", c.Ref, c.Provider, c.State, reason, amount(c.Billed, c.Currency))
		}
		for _, c := range d.Settled {
			fmt.Fprintf(out, "%s · %s · %s · %s\n", c.RetirementRef, c.Provider, c.Reason, amount(c.Billed, c.Currency))
		}
	case control.ReleaseCase:
		reason := d.Blocker
		if d.Released {
			reason = "provider_confirmed_release"
		}
		fmt.Fprintf(out, "%s · %s · %s\n", d.Ref, d.Provider, reason)
	case control.CloudReport:
		fmt.Fprintf(out, "Perfil %s · política local · sem contacto com a cloud\n", d.Profile)
		fmt.Fprintf(out, "Orçamento %d · reservado %d (cêntimos)\n", d.Budget, d.Reserved)
		for _, c := range d.Providers {
			cost := "desconhecido"
			if c.Cost != nil {
				cost = strconv.Itoa(*c.Cost) + " cêntimos"
			}
			fmt.Fprintf(out, "%s · %s · %s · %d/%d · custo %s\n", c.Provider, c.Scope, c.Mode, c.Used, c.Limit, cost)
			if len(c.Obstacles) > 0 {
				fmt.Fprintln(out, "  Bloqueios ·", strings.Join(c.Obstacles, ", "))
			}
			if len(c.Warnings) > 0 {
				fmt.Fprintln(out, "  Avisos ·", strings.Join(c.Warnings, ", "))
			}
			if c.Uncertain+c.Cleanup > 0 {
				fmt.Fprintf(out, "  Operações incertas %d · limpezas ativas %d · arquivos sem confirmação %d · consultar fleet operation releases\n", c.Uncertain, c.CleanupActive, c.ArchivedUnverified)
			}
		}
		if d.Selected == "" {
			fmt.Fprintln(out, "Sem fornecedor elegível para create auto")
		} else {
			fmt.Fprintln(out, "Candidato para create auto ·", d.Selected)
		}
		if d.Selected != "" || d.Reuse.Slots > 0 {
			fmt.Fprintln(out, "A seleção e as vagas resultam dos registos locais. A capacidade no fornecedor continua por confirmar.")
		}
		fmt.Fprintf(out, "Reutilização · %s · %d máquinas prontas · %d vagas para comandos aprovados\n", d.Reuse.State, d.Reuse.Ready, d.Reuse.Slots)
		if d.Pool != nil {
			fmt.Fprintln(out, "Pool configurado · relação com o perfil pedido ·", d.Pool.Relation)
			for _, route := range d.Pool.Routes {
				fmt.Fprintf(out, "  %s · %s · %s · comandos %d\n", route.Task, route.Effect, route.Path, route.Commands)
				if len(route.Obstacles) > 0 {
					fmt.Fprintln(out, "    Bloqueios locais ·", strings.Join(route.Obstacles, ", "))
				}
				if len(route.Unconfirmed) > 0 {
					fmt.Fprintln(out, "    Por confirmar com o fornecedor ·", strings.Join(route.Unconfirmed, ", "))
				}
			}
			fmt.Fprintln(out, "Esta leitura local não autoriza envios.")
		}
	case *control.Operation:
		fmt.Fprintf(out, "%s · %s · %s · geração %d\n%s · %s · %s\n", d.ID, d.Action, d.Name, d.Generation, d.Status, d.Stage, d.Reason)
		if r.RefusalDetail != "" {
			fmt.Fprintln(out, "Recusa antes do envio ·", r.RefusalDetail)
		}
		for _, w := range d.Warnings {
			fmt.Fprintln(out, "Aviso ·", w)
		}
		if r.Next != "" {
			fmt.Fprint(out, "fleet ", r.Next)
			if r.Source == "simulation" {
				fmt.Fprint(out, " --simulate")
			}
			fmt.Fprintln(out)
		}
	case control.Plan:
		fmt.Fprintf(out, "Plano · %s %s · %s · geração %d\n%s\n", d.Action, d.Provider, d.Name, d.Generation, strings.Join(d.Steps, " → "))
		if d.Resolved.Name != "" {
			fmt.Fprintf(out, "Perfil %s · %s\n", d.Resolved.Name, d.Resolved.Digest)
		}
		if d.CostKnown {
			fmt.Fprintf(out, "Reserva prevista em cêntimos · %d\n", d.Cost)
		} else if d.Action == "add" || d.Action == "create" {
			fmt.Fprintln(out, "Custo desconhecido")
		}
		for _, key := range slices.Sorted(maps.Keys(d.Excluded)) {
			fmt.Fprintln(out, "Excluído", key, strings.Join(d.Excluded[key], ", "))
		}
		for _, why := range d.Obstacles {
			fmt.Fprintln(out, "Bloqueio ·", why)
		}
		if x := d.Reuse; x != nil {
			fmt.Fprintf(out, "Reutilização · candidatas %d · ocupadas %d · em retirada %d · prova desatualizada %d · sem autorização %d · executor cheio %d · outras %d\n",
				x.Candidates, x.Occupied, x.Cleanup, x.Stale, x.Unauthorized, x.ExecutorBusy, x.Other)
			fmt.Fprintln(out, "Recomendação ·", x.Recommendation)
		}
		for _, why := range d.Warnings {
			fmt.Fprintln(out, "Aviso ·", why)
		}
	case string:
		fmt.Fprintln(out, d)
	default:
		enc := json.NewEncoder(out)
		enc.SetIndent("", "  ")
		if enc.Encode(d) != nil {
			return 4
		}
	}
	return code
}

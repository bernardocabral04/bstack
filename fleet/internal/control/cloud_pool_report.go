package control

import (
	"context"
	"errors"
	"slices"
	"strings"
	"time"

	"fleet/internal/profile"
)

// CloudPoolReport explains where the configured pool would take each approved
// task now. It holds closed codes and counts, never a name, path, identifier,
// digest or argument. A route without local obstacles is still not permission
// to send: the provider has confirmed nothing.
type CloudPoolReport struct {
	// Relation compares the pool's profile with the one given to the doctor.
	Relation string       `json:"profileRelation"`
	Routes   []CloudRoute `json:"routes"`
}

// CloudRoute groups the approved commands that share a kind and an answer.
type CloudRoute struct {
	Task        string   `json:"task"`
	Effect      string   `json:"effect"`
	Path        string   `json:"path"`
	Commands    int      `json:"commands"`
	Obstacles   []string `json:"localObstacles"`
	Unconfirmed []string `json:"providerUnconfirmed"`
}

const (
	pathNone         = "none"
	pathReuse        = "reuse"
	pathVerification = "verification"
	pathTurn         = "openai_turn"
	pathDedicated    = "dedicated"
)

// poolReport asks for the plan that a dry run would give a new request, on the
// state the doctor already read. The random ID cannot match a recorded request
// and is discarded with the plan.
func (e *Engine) poolReport(s *State, requested profile.Profile) *CloudPoolReport {
	p := e.Policy.CloudPool
	if p == nil {
		return nil
	}
	r := &CloudPoolReport{Relation: "unconfirmed", Routes: []CloudRoute{}}
	for _, args := range p.commands() {
		v, err := e.cloudRun(context.Background(), NewID(), args, true, time.Time{}, false, s)
		plan, ok := v.(Plan)
		if err == nil && !ok {
			err = ErrState
		}
		if digest := plan.Resolved.Digest; digest != "" && digest != requested.Digest {
			r.Relation = "other_definition"
		} else if digest != "" && r.Relation == "unconfirmed" {
			r.Relation = "same"
		}
		route := cloudRoute(p, args, plan, err)
		i := slices.IndexFunc(r.Routes, func(x CloudRoute) bool {
			return x.Task == route.Task && x.Path == route.Path && slices.Equal(x.Obstacles, route.Obstacles)
		})
		if i < 0 {
			r.Routes = append(r.Routes, route)
		} else {
			r.Routes[i].Commands++
		}
	}
	if p.Profile != requested.Name {
		r.Relation = "other_name"
	}
	return r
}

func cloudRoute(p *CloudPool, args []string, plan Plan, err error) CloudRoute {
	r := CloudRoute{Path: plan.path(p), Commands: 1, Obstacles: []string{}}
	r.Task, r.Effect = p.kind(args)
	switch {
	case errors.Is(err, ErrBusy):
		// Without provisioning, the plan ends when nothing is ready.
		r.Obstacles = append(r.Obstacles, "ready_capacity_required")
	case errors.Is(err, ErrPolicy):
		r.Obstacles = append(r.Obstacles, ErrPolicy.Error())
	case errors.Is(err, ErrInput):
		r.Obstacles = append(r.Obstacles, ErrInput.Error())
	case err != nil:
		r.Obstacles = append(r.Obstacles, "plan_unavailable")
	}
	for _, code := range plan.Obstacles {
		r.Obstacles = append(r.Obstacles, publicObstacle(code))
	}
	// A pool request cannot queue a new creation behind this warning.
	if slices.Contains(plan.Warnings, "capacity_queue") {
		r.Obstacles = append(r.Obstacles, "capacity")
	}
	slices.Sort(r.Obstacles)
	r.Obstacles = slices.Compact(r.Obstacles)
	r.Unconfirmed = unconfirmedByProvider(r.Path, r.Task)
	return r
}

// path is the one the plan chose. A turn pool has no other.
func (p Plan) path(pool *CloudPool) string {
	switch {
	case pool.turn():
		return pathTurn
	case p.Action == "run" && p.Name != "":
		return pathReuse
	case p.Action == "verify":
		return pathVerification
	case p.Action == "create":
		return pathDedicated
	}
	return pathNone
}

// kind separates a Git proof, which runs nothing from a project, from work
// that executes one. It never returns an argument.
func (p *CloudPool) kind(args []string) (task, effect string) {
	if slices.Equal(args, []string{firstTask}) {
		return firstTask, "git_proof"
	}
	if p.RevisionCheck != nil && slices.Equal(args, p.RevisionCheck.command()) {
		return revisionTask, "git_proof"
	}
	if len(args) > 0 && args[0] == projectTask {
		return projectTask, "project_execution"
	}
	if _, _, dedicated := p.task(args); dedicated {
		return "bun-project", "project_execution"
	}
	return "command", "command_execution"
}

// publicObstacle drops what follows a capability's category, which can name a
// tool, an access pool or a transport.
func publicObstacle(code string) string {
	kind, detail, _ := strings.Cut(code, ":")
	switch kind {
	case "adapter_not_approved", "ardia_config_not_approved", "ardia_policy_changed", "ardia_policy_required",
		"ardia_pool_required", "ardia_profile_changed", "budget_exceeded", "bun_required", "capacity",
		"ardia_terminal_required", "compute_full", "dedicated_not_approved", "git_required",
		"ready_capacity_required", "revision_not_approved",
		"cost_unknown", "host_identity_required", "integration_proof_required", "integration_turn_scoped",
		"mesh_adapter_not_approved", "not_automatic", "os_incompatible", "platform_unsupported",
		"profile_not_approved", providerTurnUnconfirmed, "replacement_unavailable", "revision_not_pinned",
		"revision_profile_mismatch", "server_required", "server_turn_scoped", "unsupported_scope":
		return kind
	case "unsupported":
		detail, _, _ = strings.Cut(detail, ":")
		switch detail {
		case "tool", "agent", "t3", "desktop", "agentHome", "cpa", "transport", "recover", "replace", firstTask, revisionTask:
			return kind + ":" + detail
		}
		return kind
	}
	return "plan_unavailable"
}

// unconfirmedByProvider lists what no local reading can establish.
func unconfirmedByProvider(path, task string) []string {
	switch path {
	case pathReuse:
		return []string{"price", "quota", "session"}
	case pathVerification:
		return []string{"identity", "model", "price", "quota", "session"}
	case pathDedicated:
		return []string{"availability", "identity", "isolation", "model", "price", "quota", "release"}
	case pathTurn:
		out := []string{"availability", "identity", "isolation", "model", "price", "quota", "release", "session"}
		if task == revisionTask {
			out = append(out, "revision")
			slices.Sort(out)
		}
		return out
	}
	return []string{}
}

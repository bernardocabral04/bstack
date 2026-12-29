package transport

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"time"
)

// Fleet sends only these actions to a queue. There is no delete, purge,
// loss or fault action: operational code cannot erase a queue or inject a
// failure through the adapter. replicate only ever goes to a passive spare.
// fence and handover only ever go to an executing reserve, during an
// authorised succession.
var fleetActions = map[string]bool{"hello": true, "submit": true, "status": true, "cancel": true, "replicate": true,
	"fence": true, "handover": true}

// allowed pairs an action with a role: a spare never receives work or a
// cancellation, and only a spare receives a copy.
func allowed(action, role string) bool {
	if !fleetActions[action] {
		return false
	}
	if role == "spare" {
		return action == "hello" || action == "status" || action == "replicate"
	}
	if action == "fence" || action == "handover" {
		return role == "reserve"
	}
	return action != "replicate"
}

// Remote phases reported by a queue.
const (
	PhaseSubmitted  = "submitted"
	PhaseActive     = "active"
	PhaseCancelling = "cancelling"
	PhaseCancelled  = "cancelled"
	PhaseDone       = "done"
	PhaseFailed     = "failed"
	PhaseAbsent     = "absent"
)

var phases = map[string]bool{PhaseSubmitted: true, PhaseActive: true, PhaseCancelling: true, PhaseCancelled: true, PhaseDone: true, PhaseFailed: true, PhaseAbsent: true}

func terminal(p string) bool { return p == PhaseCancelled || p == PhaseDone || p == PhaseFailed }

// Request is one line on the adapter's stdin.
type Request struct {
	Version     int             `json:"version"`
	Action      string          `json:"action"`
	Role        string          `json:"role"`
	Destination Identity        `json:"destination"`
	Operation   string          `json:"operation,omitempty"`
	RequestID   string          `json:"requestId,omitempty"`
	Digest      string          `json:"digest,omitempty"`
	Payload     json.RawMessage `json:"payload,omitempty"`
	Result      string          `json:"result,omitempty"`
	Phase       string          `json:"phase,omitempty"`     // replicate only
	Successor   *Identity       `json:"successor,omitempty"` // fence only
	Succession  string          `json:"succession,omitempty"`
}

// Response is the adapter's single stdout line.
type Response struct {
	Version     int             `json:"version"`
	Status      string          `json:"status"`
	Reason      string          `json:"reason,omitempty"`
	Role        string          `json:"role,omitempty"`
	Destination *Identity       `json:"destination,omitempty"`
	Operation   string          `json:"operation,omitempty"`
	RequestID   string          `json:"requestId,omitempty"`
	Digest      string          `json:"digest,omitempty"`
	Phase       string          `json:"phase,omitempty"`
	Payload     json.RawMessage `json:"payload,omitempty"`
	Fence       *Fence          `json:"fence,omitempty"`
}

var errUnconfirmed = errors.New("adapter reply unconfirmed")

// call runs the adapter once. Any exit status, timeout, oversize or malformed
// reply is errUnconfirmed: the caller must treat the effect as unknown.
func call(a Adapter, req Request) (Response, error) {
	if !allowed(req.Action, req.Role) {
		return Response{}, ErrInput
	}
	req.Version = 1
	in, err := json.Marshal(req)
	if err != nil {
		return Response{}, ErrInput
	}
	wait := time.Duration(a.TimeoutSeconds) * time.Second
	if wait == 0 {
		wait = 20 * time.Second
	}
	ctx, cancel := context.WithTimeout(context.Background(), wait)
	defer cancel()
	cmd := exec.CommandContext(ctx, a.Argv[0], a.Argv[1:]...)
	home, _ := os.UserHomeDir()
	cmd.Env = []string{"PATH=/usr/bin:/bin", "LANG=C.UTF-8", "HOME=" + home}
	cmd.Stdin = bytes.NewReader(append(in, '\n'))
	cmd.Stderr = io.Discard
	cmd.WaitDelay = time.Second
	var out bytes.Buffer
	cmd.Stdout = &limited{w: &out, n: 1 << 20}
	if cmd.Run() != nil {
		return Response{}, errUnconfirmed
	}
	var r Response
	if strict(bytes.TrimSpace(out.Bytes()), &r) != nil || r.Version != 1 {
		return Response{}, errUnconfirmed
	}
	return r, nil
}

type limited struct {
	w io.Writer
	n int
}

func (l *limited) Write(p []byte) (int, error) {
	if len(p) > l.n {
		return 0, errUnconfirmed
	}
	l.n -= len(p)
	return l.w.Write(p)
}

// bound checks that a reply concerns exactly this role, destination and
// operation. Anything else is treated as unconfirmed.
func bound(r Response, role string, dst Identity, op string) bool {
	if r.Status != "ok" || r.Role != role || r.Destination == nil || *r.Destination != dst {
		return false
	}
	if op == "" {
		return r.Operation == ""
	}
	return r.Operation == op && phases[r.Phase]
}

package control

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"time"
)

// Authority is independent of the compute adapter. Both its identity and the
// random receipt are part of the durable admission, before any external call.
type Authority struct {
	Path string `json:"path"`
	SHA  string `json:"sha256"`
}

// ReceiptRecovery binds two local read endpoints to an exact source policy.
// None of its paths are ever considered for new admissions.
type ReceiptRecovery struct {
	SourceAuthority Authority `json:"sourceAuthority"`
	SourceAdapter   string    `json:"sourceAdapter"`
	Authority       Authority `json:"authority"`
	Reader          Authority `json:"reader"`
}

func (r ReceiptRecovery) valid() bool {
	for _, a := range []Authority{r.SourceAuthority, r.Authority, r.Reader} {
		if !filepath.IsAbs(a.Path) || !journalHash.MatchString(a.SHA) {
			return false
		}
	}
	return journalHash.MatchString(r.SourceAdapter)
}

func (a Authority) pinned() bool {
	return journalHash.MatchString(a.SHA) && pinned(Driver{Path: a.Path, SHA: a.SHA})
}

type authorityCall struct {
	Version int    `json:"version"`
	Action  string `json:"action"`
	Key     string `json:"key"`
	Binding string `json:"binding"`
	Nonce   string `json:"nonce"`
	Ticket  string `json:"ticket,omitempty"`
	Outcome string `json:"outcome,omitempty"`
}

// Only hashes and one-use challenges cross this boundary. In particular the
// authority never gets argv, output, credentials or provider identifiers.
func (a Authority) decision(ctx context.Context, j Job, action, ticket, outcome string) string {
	if !a.pinned() {
		return ""
	}
	q := authorityCall{Version: 1, Action: action, Key: hash(j.ID),
		Binding: hash([]any{j.JobIdentity, j.Intent, j.Adapter, j.Authority}), Nonce: NewID(), Ticket: ticket, Outcome: outcome}
	data, err := json.Marshal(q)
	if err != nil {
		return ""
	}
	call, cancel := context.WithTimeout(ctx, 25*time.Second)
	defer cancel()
	cmd := exec.CommandContext(call, a.Path)
	cmd.WaitDelay = time.Second
	cmd.Dir = filepath.Dir(a.Path)
	cmd.Env = []string{"HOME=" + os.Getenv("HOME"), "PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8"}
	cmd.Stdin = bytes.NewReader(append(data, '\n'))
	var buf jobBuffer
	cmd.Stdout = &buf
	var answer struct {
		Request  authorityCall `json:"request"`
		Decision string        `json:"decision"`
	}
	if cmd.Run() != nil || strict(buf.buf.Bytes(), &answer) != nil || answer.Request != q {
		return ""
	}
	return answer.Decision
}

func (e *Engine) arbitrate(ctx context.Context, j Job, action string, args []string) JobReply {
	unknown := JobReply{JobIdentity: j.JobIdentity, Status: "uncertain", Reason: "authority_unconfirmed"}
	w := e.Policy.Workloads
	gate := w.Authority
	recovery := w.Recovery
	if recovery != nil {
		if (action != "status" && action != "reconcile") || j.Mode != "compute" || j.ReceiptID == "" ||
			recovery.SourceAdapter != j.Adapter || hash(recovery.SourceAuthority) != j.Authority || !w.granted(j) {
			return unknown
		}
		// Promotion and a valid dispatch decision are independent. Never
		// spend or cancel tickets, fetch logs, or send argv on this route.
		s, err := e.Read()
		if err != nil || s.Mirror == nil || !s.Mirror.Promoted || s.Mirror.Transition != nil {
			return unknown
		}
		action = "status"
		gate = &recovery.Authority
	} else if gate == nil || hash(gate) != j.Authority {
		return unknown
	}
	if action == "submit" {
		// The ticket exists only in this process. No restart or second admission
		// can turn the same reservation into an additional dispatch.
		ticket := NewID()
		if gate.decision(ctx, j, "reserve", ticket, "") != "reserved" || gate.decision(ctx, j, "consume", ticket, "") != "dispatch" {
			return unknown
		}
	} else {
		op := "inspect"
		if action == "reconcile" {
			op = "reconcile"
			action = "status"
		}
		switch gate.decision(ctx, j, op, "", "") {
		case "cancelled":
			return JobReply{JobIdentity: j.JobIdentity, Status: "blocked", Reason: "not_dispatched"}
		case "reserved":
			unknown.Reason = "reservation_pending"
			return unknown
		case "spent", "complete":
		default:
			return unknown
		}
	}
	if e.livePolicy {
		current, err := Home(false)
		if err != nil || current.Path != e.Path || current.remoteManager() || !sameReplicaConfig(e, current) ||
			hash(current.Policy.Workloads.Recovery) != hash(recovery) ||
			recovery == nil && hash(current.Policy.Workloads.Authority) != j.Authority {
			return unknown
		}
		e = current
	}
	var r JobReply
	if recovery != nil {
		if !e.Policy.Workloads.granted(j) || !recovery.Reader.pinned() {
			return unknown
		}
		r = callJob(ctx, j, jobRequest{JobIdentity: j.JobIdentity, Action: "status"}, recovery.Reader.Path)
	} else {
		r = e.invokeJob(ctx, j, jobRequest{JobIdentity: j.JobIdentity, Action: action, Args: args})
	}
	if r.Status == "uncertain" || r.Status == "running" {
		return r
	}
	// A refusal after dispatch is not proof of non-execution. Only a terminal
	// result with the exact receipt and exit code may release this slot.
	if r.ExitCode == nil || (r.Status != "succeeded" && r.Status != "failed") || r.Status == "failed" && *r.ExitCode == 0 {
		return unknown
	}
	if gate.decision(ctx, j, "complete", "", hash([]any{r.Status, *r.ExitCode})) != "complete" {
		return unknown
	}
	return r
}

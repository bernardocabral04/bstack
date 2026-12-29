package control

import (
	"bytes"
	"context"
	"encoding/json"
	"os/exec"
	"path/filepath"
	"time"

	"fleet/internal/inference"
)

// Only hashes survive the final answer. These are receipts, not permissions.
type Effect struct {
	Tool   string `json:"tool"`
	ID     string `json:"requestId"`
	Call   string `json:"callSha256"`
	Args   string `json:"argumentsSha256"`
	Result string `json:"resultSha256,omitempty"`
}

type effectRequest struct {
	Version int               `json:"version"`
	Action  string            `json:"action"`
	ID      string            `json:"requestId"`
	Tool    string            `json:"tool"`
	Args    map[string]string `json:"arguments,omitempty"`
}
type effectResult struct {
	Version int    `json:"version"`
	ID      string `json:"requestId"`
	Status  string `json:"status"`
	Output  string `json:"output"`
}

func invokeEffect(ctx context.Context, t inference.Tool, req effectRequest) (string, bool) {
	if !pinned(Driver{Path: t.Path, SHA: t.SHA}) {
		return "", false
	}
	b, err := json.Marshal(req)
	if err != nil {
		return "", false
	}
	ctx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, t.Path)
	cmd.WaitDelay = time.Second
	cmd.Dir = filepath.Dir(t.Path)
	cmd.Stdin = bytes.NewReader(b)
	cmd.Env = []string{"PATH=/usr/bin:/bin", "LANG=C.UTF-8"}
	var w limited
	cmd.Stdout = &w
	var r effectResult
	if cmd.Run() != nil || ctx.Err() != nil || strict(w.buf.Bytes(), &r) != nil || r.Version != 1 || r.ID != req.ID || r.Status != "applied" || len(r.Output) == 0 || len(r.Output) > 8192 {
		return "", false
	}
	return r.Output, true
}

// Version 2 exists only while a tool-enabled turn is unfinished. The previous
// bytes are the compare-and-swap token, including across independent processes.
type checkpoint struct {
	Version                 int
	Binding, Context, Phase string
	Effects                 []Effect
	Items                   []json.RawMessage
	Call                    *inference.Call
}

func (p checkpoint) receipt() InferenceReceipt {
	r := unknown()
	r.Context = p.Context
	r.Effects = p.Effects
	switch p.Phase {
	case "applying":
		r.Reason = "effect_unconfirmed"
	case "ready":
		r.Reason = "continuation_pending"
	case "blocked":
		r.Status = "blocked"
		r.Reason = "tool_rejected"
	}
	return r
}

type toolTurn struct {
	shared                *sharedTurn
	engine                *Engine
	name                  string
	gen                   int
	q                     inferenceInput
	target, binding, path string
	tools                 []inference.Tool
	prior                 []byte
}

func (t *toolTurn) save(ctx context.Context, v any) error {
	next, err := json.Marshal(v)
	if err != nil {
		return err
	}
	err = t.update(ctx, func(current []byte) ([]byte, error) {
		if !bytes.Equal(current, t.prior) {
			return nil, ErrBusy
		}
		return next, nil
	})
	if err == nil {
		t.prior = next
	}
	return err
}

// Recheck host identity and the operator's current grant after each network wait.
func (t *toolTurn) authorized() bool {
	e := t.engine
	if e.livePolicy {
		live, err := Home(false)
		if err != nil || live.Path != e.Path {
			return false
		}
		e = live
	}
	s, err := e.Read()
	if err != nil {
		return false
	}
	target, err := e.inferenceTarget(s, t.name, t.gen, t.q)
	key := hash([]string{t.q.Environment, t.q.Thread, t.q.Run})
	if t.shared != nil && (hash(e.Policy.Journals[t.name]) != hash(t.shared.config) || hash(e.Policy.Inference[t.name].ForThread(t.q.Thread)) != hash(t.tools)) {
		return false
	}
	return err == nil && target == t.target && s.Inferences[key] == t.currentIntent()
}

func (t *toolTurn) run(ctx context.Context, client *inference.Client, p checkpoint) (InferenceReceipt, error) {
	if t.shared != nil && t.shared.config.FailoverSeconds > 0 && t.shared.config.Standby == nil {
		stop := t.shared.heartbeat(ctx)
		defer stop()
	}
	// Only the process committing a brand new intent may apply. Every future
	// process can only query that exact key, even if the first died before exec.
	apply := false
	for {
		switch p.Phase {
		case "applying":
			if p.Call == nil || len(p.Effects) == 0 || len(p.Effects) > inference.MaxCalls {
				return InferenceReceipt{}, ErrState
			}
			effect := &p.Effects[len(p.Effects)-1]
			tool, args, ok := p.Call.Resolve(t.tools)
			if !ok || *effect != t.effect(*p.Call, args) {
				return InferenceReceipt{}, ErrState
			}
			if !t.authorized() {
				return InferenceReceipt{}, ErrPolicy
			}
			if t.shared != nil && !t.shared.current(ctx) {
				return unknown(), nil
			}
			req := effectRequest{Version: 1, ID: effect.ID, Tool: tool.Name, Action: "lookup"}
			if apply {
				req.Action = "apply"
				req.Args = args
			}
			output, ok := invokeEffect(ctx, tool, req)
			if !ok {
				return p.receipt(), nil
			}
			effect.Result = textHash(output)
			item, _ := json.Marshal(map[string]string{"type": "function_call_output", "call_id": p.Call.ID, "output": output})
			p.Items = append(p.Items, item)
			p.Call = nil
			p.Phase = "ready"
			if err := t.save(ctx, p); err != nil {
				return unknown(), nil
			}
			apply = false
			continue
		case "ready":
			if !t.authorized() {
				return InferenceReceipt{}, ErrPolicy
			}
			// Claim the next paid POST before sending it. A lost reply stays uncertain.
			p.Phase = "posting"
			if err := t.save(ctx, p); err != nil {
				return unknown(), nil
			}
		case "first": // initial POST already claimed in the machine database
		default:
			return p.receipt(), nil
		}
		answer, err := client.Step(ctx, t.q.Messages, t.q.Thread, p.Items, len(p.Effects) < inference.MaxCalls)
		if err != nil {
			return p.receipt(), nil
		}
		if answer.Call == nil {
			r := InferenceReceipt{Status: "saved", Context: p.Context, Digest: textHash(answer.Text), Response: textHash(answer.ID), Model: answer.Model, Completed: t.engine.now(), Effects: p.Effects}
			if err := t.save(ctx, savedAnswer{Version: 1, Binding: t.binding, Text: answer.Text, Receipt: r}); err != nil {
				return unknown(), nil
			}
			return r, nil
		}
		call := *answer.Call
		tool, args, ok := call.Resolve(t.tools)
		effect := t.effect(call, args)
		for _, prev := range p.Effects {
			if prev.Call == effect.Call || prev.Tool == effect.Tool && prev.Args == effect.Args {
				ok = false
			}
		}
		if !ok || !pinned(Driver{Path: tool.Path, SHA: tool.SHA}) {
			p.Phase = "blocked"
			p.Items = nil
			if err := t.save(ctx, p); err != nil {
				return unknown(), nil
			}
			return p.receipt(), nil
		}
		p.Phase = "applying"
		p.Call = &call
		p.Items = append(p.Items, answer.Items...)
		p.Effects = append(p.Effects, effect)
		if err := t.save(ctx, p); err != nil {
			return unknown(), nil
		}
		apply = true
	}
}

func (t *toolTurn) effect(call inference.Call, args map[string]string) Effect {
	return Effect{Tool: call.Name, ID: hash([]any{t.binding, call.ID, call.Name, args}), Call: textHash(call.ID), Args: hash(args)}
}

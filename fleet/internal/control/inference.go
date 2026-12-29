package control

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"fleet/internal/inference"
	"fleet/internal/store"
)

var t3ID = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9.:%_-]{0,511}$`)

type inferenceInput struct {
	Environment string              `json:"environmentId"`
	Thread      string              `json:"threadId"`
	Run         string              `json:"runId"`
	Messages    []inference.Message `json:"messages"`
	Persisted   *string             `json:"persisted"`
}

type InferenceReceipt struct {
	Effects   []Effect  `json:"effects,omitempty"`
	Status    string    `json:"status"`
	Reason    string    `json:"reason,omitempty"`
	Context   string    `json:"contextSha256,omitempty"`
	Digest    string    `json:"answerSha256,omitempty"`
	Response  string    `json:"responseSha256,omitempty"`
	Model     string    `json:"model,omitempty"`
	Completed time.Time `json:"completedAt,omitzero"`
	Suffix    *string   `json:"suffix,omitempty"`
}

type savedAnswer struct {
	Version       int
	Binding, Text string
	Receipt       InferenceReceipt
	IssuedFrom    *int
	Confirmed     bool
}

func textHash(s string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(s))) }

func parseInference(action string, input io.Reader) (inferenceInput, error) {
	var q inferenceInput
	b, err := io.ReadAll(io.LimitReader(input, 4<<20+1))
	if err != nil || len(b) > 4<<20 || strict(b, &q) != nil ||
		!idRE.MatchString(q.Environment) || !t3ID.MatchString(q.Thread) || !t3ID.MatchString(q.Run) {
		return q, ErrInput
	}
	switch action {
	case "start", "reconcile", "takeover", "watch":
		if q.Persisted != nil {
			return q, ErrInput
		}
	case "resume", "confirm":
		if q.Persisted == nil || len(*q.Persisted) > inference.MaxText {
			return q, ErrInput
		}
	case "status":
		if q.Persisted != nil || q.Messages != nil {
			return q, ErrInput
		}
		return q, nil
	default:
		return q, ErrInput
	}
	if len(q.Messages)%2 == 0 || len(q.Messages) > 255 {
		return q, ErrInput
	}
	size := 0
	for i, m := range q.Messages {
		size += len(m.Text)
		if m.Role != []string{"user", "assistant"}[i%2] || m.Text == "" || size > inference.MaxText {
			return q, ErrInput
		}
	}
	return q, nil
}

func (e *Engine) inferenceTarget(s *State, name string, generation int, q inferenceInput) (string, error) {
	m := s.Machines[name]
	j, shared := e.Policy.Journals[name]
	if shared {
		if !j.valid() || e.Simulated || len(e.Policy.Inference[name].ForThread(q.Thread)) == 0 {
			return "", ErrPolicy
		}
		replica := j.Standby
		if replica == nil {
			replica = j.Primary
		}
		if replica != nil {
			if m != nil || s.Generations[name] != 0 || replica.Name != name || replica.Digest == "" || e.Policy.Profiles[replica.Profile] != replica.Digest {
				return "", ErrPolicy
			}
			m = &Machine{Endpoint: replica.Endpoint, Phase: "ready"}
			m.Profile.Name, m.Profile.Digest = replica.Profile, replica.Digest
		}
	}
	if m == nil {
		return "", ErrMissing
	}
	if m.Generation != generation || m.EnvironmentID != q.Environment || m.ExternalID == "" {
		return "", ErrConflict
	}
	if m.Phase != "ready" && m.Phase != "task_verified" {
		return "", ErrBusy
	}
	c := e.Policy.Inference[name]
	if !e.Simulated && (c.Environment != q.Environment || c.Generation != generation || !c.Valid() || !nameRE.MatchString(c.Pool) ||
		m.Profile.CPA != "" && c.Pool != m.Profile.CPA || m.Profile.Digest == "" || e.Policy.Profiles[m.Profile.Name] != m.Profile.Digest) {
		return "", ErrPolicy
	}
	parts := []any{m.Endpoint, m.Profile.Digest, c.Pool, c.Address, c.Model}
	if tools := c.ForThread(q.Thread); len(tools) > 0 {
		if shared {
			// Locations are host-local. Bind the executable contents and grant on both sides.
			for i := range tools {
				tools[i].Path = ""
			}
			parts = append(parts, "journal-v1", j.ID)
			if j.FailoverSeconds != 0 {
				parts = append(parts, "watch-v1", j.FailoverSeconds)
			}
		}
		parts = append(parts, tools)
	}
	return hash(parts), nil
}

func unknown() InferenceReceipt {
	return InferenceReceipt{Status: "uncertain", Reason: "inference_unconfirmed"}
}

// The original T3 run ID is the idempotency key. A restart continuation must
// never acquire a second claim by changing the model, context or generation.
func (e *Engine) Infer(ctx context.Context, action, name string, generation int, input io.Reader) (InferenceReceipt, error) {
	var out InferenceReceipt
	if !nameRE.MatchString(name) || generation < 1 {
		return out, ErrInput
	}
	q, err := parseInference(action, input)
	if err != nil {
		return out, err
	}
	key := hash([]string{q.Environment, q.Thread, q.Run})
	path := filepath.Join(filepath.Dir(e.Path), "inference", key+".sqlite")
	state, err := e.Read()
	if err != nil {
		return out, err
	}
	target, err := e.inferenceTarget(state, name, generation, q)
	if err != nil {
		return out, err
	}
	binding := hash([]string{key, target})
	history := hash(q.Messages)
	intent := hash([]string{binding, history})
	previous, exists := state.Inferences[key]
	turn := toolTurn{engine: e, name: name, gen: generation, q: q, target: target, binding: binding, path: path, tools: e.Policy.Inference[name].ForThread(q.Thread)}
	if action == "watch" {
		j := e.Policy.Journals[name]
		if j.Standby == nil || j.FailoverSeconds == 0 || j.Directory == "" {
			return out, ErrPolicy
		}
		done, err := turn.watch(ctx, j, key, intent, previous, exists)
		if err != nil || done != nil {
			if done != nil {
				return *done, nil
			}
			return out, err
		}
		if e.livePolicy {
			live, err := Home(false)
			if err != nil || live.Path != e.Path {
				return out, ErrPolicy
			}
			e = live
		}
		payload, _ := json.Marshal(q)
		return e.Infer(ctx, "reconcile", name, generation, bytes.NewReader(payload))
	}
	if j, shared := e.Policy.Journals[name]; shared {
		if err := turn.openJournal(ctx, j, action, key, intent, previous, exists); err != nil {
			return out, err
		}
		if action == "takeover" {
			return InferenceReceipt{Status: "transferred", Context: history}, nil
		}
		previous = turn.shared.row.Intent
	} else if action == "takeover" {
		return out, ErrPolicy
	}
	if !exists {
		if action != "start" {
			return out, ErrMissing
		}
		var client *inference.Client
		if !e.Simulated {
			client, err = inference.Open(e.Policy.Inference[name])
			if err != nil {
				return out, ErrPolicy
			}
		}
		// An orphaned result is never permission to reissue a paid call.
		prior, err := store.Read(path)
		if err != nil {
			return out, err
		}
		if prior != nil {
			return unknown(), nil
		}
		if err = turn.remember(key, turn.currentIntent()); err != nil {
			return out, err
		}
		if turn.shared != nil {
			first := checkpoint{Version: 2, Binding: binding, Context: history, Phase: "posting"}
			b, _ := json.Marshal(first)
			if err = turn.shared.exchange(ctx, "reserve", intent, b); err != nil {
				return out, err
			}
			turn.prior = b
			if !turn.authorized() {
				return out, ErrPolicy
			}
		}
		if client != nil && len(turn.tools) > 0 {
			return turn.run(ctx, client, checkpoint{Version: 2, Binding: binding, Context: history, Phase: "first"})
		}
		answer := inference.Response{ID: key, Model: "simulation", Text: "Resposta simulada pelo Fleet."}
		if client != nil {
			answer, err = client.Run(ctx, q.Messages)
			if err != nil {
				return unknown(), nil
			}
		}
		out = InferenceReceipt{Status: "saved", Context: history, Digest: textHash(answer.Text), Response: textHash(answer.ID), Model: answer.Model, Completed: e.now()}
		err = store.Update(path, func(b []byte) ([]byte, error) {
			if len(b) != 0 {
				return nil, ErrConflict
			}
			return json.Marshal(savedAnswer{Version: 1, Binding: binding, Text: answer.Text, Receipt: out})
		})
		if err != nil {
			return unknown(), nil
		}
		return out, nil
	}
	if action != "status" && intent != previous {
		return out, ErrConflict
	}
	readOnly := action == "status" || action == "start" || action == "reconcile"
	var raw []byte
	if readOnly || len(turn.tools) > 0 && !e.Simulated {
		if turn.shared != nil {
			raw = turn.shared.row.Data
		} else {
			raw, err = store.Read(path)
		}
		if err != nil {
			return out, err
		}
		if len(raw) == 0 {
			return unknown(), nil
		}
		var v struct{ Version int }
		if len(turn.tools) > 0 && !e.Simulated && json.Unmarshal(raw, &v) == nil && v.Version == 2 {
			var p checkpoint
			if strict(raw, &p) != nil || p.Binding != binding || hash([]string{binding, p.Context}) != previous {
				return out, ErrState
			}
			if action != "reconcile" || (p.Phase != "applying" && p.Phase != "ready") {
				return p.receipt(), nil
			}
			client, err := inference.Open(e.Policy.Inference[name])
			if err != nil {
				return out, ErrPolicy
			}
			turn.prior = raw
			return turn.run(ctx, client, p)
		}
	}
	reconcile := func(b []byte) ([]byte, error) {
		if len(b) == 0 {
			return nil, store.ErrUncertain
		}
		var record savedAnswer
		if strict(b, &record) != nil || record.Version != 1 || record.Binding != binding ||
			hash([]string{binding, record.Receipt.Context}) != previous || record.Receipt.Status != "saved" ||
			record.Receipt.Suffix != nil || record.Receipt.Completed.IsZero() || record.Receipt.Response == "" ||
			!record.Confirmed && (record.Text == "" || textHash(record.Text) != record.Receipt.Digest) {
			return nil, ErrState
		}
		out = record.Receipt
		if record.Confirmed {
			out.Status = "confirmed"
		} else if record.IssuedFrom != nil {
			out.Status = "issued"
		}
		if readOnly {
			return b, nil
		}
		prefix := *q.Persisted
		if record.Confirmed || action == "confirm" {
			if textHash(prefix) != out.Digest {
				return nil, ErrConflict
			}
			record.Confirmed = true
			record.Text = ""
			out.Status = "confirmed"
		} else if !strings.HasPrefix(record.Text, prefix) {
			out.Status = "blocked"
			out.Reason = "prefix_mismatch"
			return b, nil
		} else if len(prefix) == len(record.Text) {
			out.Status = "complete"
			n := len(prefix)
			record.IssuedFrom = &n
		} else {
			n := len(prefix)
			if record.IssuedFrom != nil && n <= *record.IssuedFrom {
				out.Status = "uncertain"
				out.Reason = "delivery_unconfirmed"
				return b, nil
			}
			suffix := record.Text[n:]
			record.IssuedFrom = &n
			out.Status = "issued"
			out.Suffix = &suffix
		}
		return json.Marshal(record)
	}
	if readOnly {
		_, err = reconcile(raw)
	} else {
		err = turn.update(ctx, reconcile)
	}
	if err == store.ErrUncertain {
		return unknown(), nil
	}
	if err != nil {
		return InferenceReceipt{}, err
	}
	return out, nil
}

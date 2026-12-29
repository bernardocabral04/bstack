package control

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"fleet/internal/inference"
	"fleet/internal/store"
)

// A standby grant names just the approved endpoint. It never imports machine
// management permissions or the primary coordinator's inventory.
type Standby struct {
	Endpoint
	Profile string `json:"profile"`
	Digest  string `json:"digest"`
}
type Journal struct {
	FailoverSeconds int      `json:"failoverSeconds,omitempty"`
	Primary         *Standby `json:"primary,omitempty"`
	ID              string   `json:"id"`
	Directory       string   `json:"directory,omitempty"`
	Path            string   `json:"path,omitempty"`
	SHA             string   `json:"sha256,omitempty"`
	Standby         *Standby `json:"standby,omitempty"`
}

func (j Journal) role() string {
	if j.Standby != nil {
		return "standby"
	}
	return "primary"
}
func (j Journal) valid() bool {
	if j.FailoverSeconds != 0 && (j.FailoverSeconds < 3 || j.FailoverSeconds > 3600) {
		return false
	}
	if j.Primary != nil && (j.Standby != nil || j.FailoverSeconds == 0) {
		return false
	}
	if !nameRE.MatchString(j.ID) {
		return false
	}
	if j.Directory != "" {
		return j.Path == "" && j.SHA == "" && filepath.IsAbs(j.Directory) && filepath.Clean(j.Directory) == j.Directory
	}
	return filepath.IsAbs(j.Path) && journalHash.MatchString(j.SHA)
}

var journalHash = regexp.MustCompile("^[0-9a-f]{64}$")

type journalRequest struct {
	Action, Key, Intent, Expected, Writer string
	Next                                  json.RawMessage
}
type journalRecord struct {
	Pulse                      uint64 `json:",omitempty"`
	Key, Intent, Owner, Writer string
	Revision                   uint64
	Data                       json.RawMessage
}

// JournalIO is an stdin-only RPC for trusted peers. The operator fixes the
// directory and role in the transport, never in the request from the client.
func JournalIO(dir, role string, in io.Reader, out io.Writer) error {
	var q journalRequest
	b, err := io.ReadAll(io.LimitReader(in, store.MaxSize+1))
	if err != nil || len(b) > store.MaxSize || strict(b, &q) != nil {
		return ErrInput
	}
	r, err := transact(dir, role, q)
	if err != nil {
		return err
	}
	return json.NewEncoder(out).Encode(r)
}

func transact(dir, role string, q journalRequest) (journalRecord, error) {
	var r journalRecord
	if !filepath.IsAbs(dir) || filepath.Clean(dir) != dir || (role != "primary" && role != "standby") || !journalHash.MatchString(q.Key) || q.Action != "read" && (!journalHash.MatchString(q.Intent) || !journalHash.MatchString(q.Writer)) {
		return r, ErrInput
	}
	path := filepath.Join(dir, q.Key+".sqlite")
	load := func(b []byte) error {
		if b == nil {
			return ErrMissing
		}
		if strict(b, &r) != nil || r.Key != q.Key || !journalHash.MatchString(r.Intent) || !journalHash.MatchString(r.Writer) || r.Revision == 0 || (r.Owner != "primary" && r.Owner != "standby") || len(r.Data) == 0 || r.Data[0] != '{' {
			return ErrState
		}
		return nil
	}
	if q.Action == "read" {
		b, err := store.Read(path)
		if err != nil {
			return r, err
		}
		if b == nil {
			return journalRecord{Key: q.Key}, nil
		}
		err = load(b)
		return r, err
	}
	err := store.Update(path, func(b []byte) ([]byte, error) {
		if q.Action == "reserve" {
			if b != nil || role != "primary" || q.Expected != "" || len(q.Next) == 0 || q.Next[0] != '{' {
				return nil, ErrConflict
			}
			r = journalRecord{Key: q.Key, Intent: q.Intent, Owner: role, Writer: q.Writer, Revision: 1, Data: q.Next}
		} else {
			if err := load(b); err != nil {
				return nil, err
			}
			if q.Action == "pulse" {
				if q.Intent != r.Intent || role != "primary" || role != r.Owner || r.Writer != q.Writer {
					return nil, ErrConflict
				}
				r.Pulse++
				return json.Marshal(r)
			}
			if q.Intent != r.Intent || q.Expected != r.token(q.Action) {
				return nil, ErrConflict
			}
			switch q.Action {
			case "takeover":
				// One irreversible transfer. An already reserved POST is never retried.
				var p struct {
					Version int
					Phase   string
				}
				if role != "standby" || r.Owner != "primary" || json.Unmarshal(r.Data, &p) != nil || !(p.Version == 2 && (p.Phase == "applying" || p.Phase == "ready") || p.Version == 1) {
					return nil, ErrConflict
				}
				r.Owner, r.Writer = role, q.Writer
			case "write":
				if r.Owner != role || r.Writer != q.Writer || len(q.Next) == 0 || q.Next[0] != '{' {
					return nil, ErrConflict
				}
				r.Data = q.Next
			default:
				return nil, ErrInput
			}
			r.Revision++
		}
		return json.Marshal(r)
	})
	return r, err
}

type sharedTurn struct {
	config     Journal
	key, nonce string
	row        journalRecord
}

func (s *sharedTurn) exchange(ctx context.Context, action, intent string, next []byte) error {
	j := s.config
	q := journalRequest{Action: action, Key: s.key, Intent: intent, Next: next}
	if action != "read" {
		q.Writer = textHash(s.nonce)
	}
	if s.row.Revision != 0 && action != "read" {
		q.Expected = s.row.token(action)
	}
	var r journalRecord
	if j.Directory != "" {
		var err error
		r, err = transact(j.Directory, j.role(), q)
		if err != nil {
			return err
		}
	} else {
		if !pinned(Driver{Path: j.Path, SHA: j.SHA}) {
			return ErrPolicy
		}
		b, err := json.Marshal(q)
		if err != nil {
			return ErrState
		}
		ctx, cancel := context.WithTimeout(ctx, 25*time.Second)
		defer cancel()
		cmd := exec.CommandContext(ctx, j.Path)
		cmd.Dir = filepath.Dir(j.Path)
		cmd.Env = []string{"PATH=/usr/bin:/bin", "LANG=C.UTF-8"}
		cmd.WaitDelay = time.Second
		cmd.Stdin = bytes.NewReader(b)
		out, err := cmd.StdoutPipe()
		if err != nil || cmd.Start() != nil {
			return store.ErrFailed
		}
		reply, err := io.ReadAll(io.LimitReader(out, store.MaxSize+2))
		out.Close()
		if cmd.Wait() != nil || err != nil || len(reply) > store.MaxSize+1 || strict(reply, &r) != nil {
			return store.ErrUncertain
		}
	}
	if r.Key != s.key {
		return ErrState
	}
	if action != "read" {
		if action == "pulse" {
			if r.Writer != q.Writer || r.Owner != "primary" || r.Intent != intent || r.Pulse == 0 {
				return store.ErrUncertain
			}
			return nil
		}
		if action == "takeover" {
			next = s.row.Data
		}
		if r.Writer != q.Writer || r.Intent != intent || r.Owner != j.role() || r.Revision != s.row.Revision+1 || !bytes.Equal(r.Data, next) {
			return store.ErrUncertain
		}
	} else if r.Revision != 0 && (!journalHash.MatchString(r.Intent) || !journalHash.MatchString(r.Writer) || len(r.Data) == 0 || (r.Owner != "primary" && r.Owner != "standby")) {
		return ErrState
	}
	s.row = r
	return nil
}

func (s *sharedTurn) update(ctx context.Context, fn func([]byte) ([]byte, error)) error {
	if s.row.Owner != s.config.role() || s.row.Writer != textHash(s.nonce) {
		return ErrConflict
	}
	next, err := fn(s.row.Data)
	if err != nil || bytes.Equal(next, s.row.Data) {
		return err
	}
	return s.exchange(ctx, "write", s.row.Intent, next)
}

// A local tombstone prevents fallback to a local-only run if the journal
// grant is later removed. Neither host needs the other host's state file.
func (t *toolTurn) remember(key, intent string) error {
	return t.engine.update(func(s *State) error {
		target, err := t.engine.inferenceTarget(s, t.name, t.gen, t.q)
		if err != nil {
			return err
		}
		if target != t.target {
			return ErrConflict
		}
		if _, ok := s.Inferences[key]; ok {
			return ErrBusy
		}
		if s.Inferences == nil {
			s.Inferences = map[string]string{}
		}
		s.Inferences[key] = intent
		return nil
	})
}

func (t *toolTurn) currentIntent() string {
	value := hash([]string{t.binding, hash(t.q.Messages)})
	if t.shared != nil {
		return t.localMarker(value)
	}
	return value
}
func (t *toolTurn) update(ctx context.Context, fn func([]byte) ([]byte, error)) error {
	if t.shared != nil {
		return t.shared.update(ctx, fn)
	}
	return store.Update(t.path, fn)
}

// Each candidate generates its own durable nonce before attempting the CAS.
// Losing candidates using the same policy cannot subsequently act as winner.
// Local executable paths are pinned here even though the peer can differ.
func (t *toolTurn) localMarker(intent string) string {
	return "shared:" + hash([]any{intent, t.shared.config, t.tools}) + ":" + t.shared.nonce
}

func (t *toolTurn) openJournal(ctx context.Context, j Journal, action, key, intent, previous string, exists bool) error {
	t.shared = &sharedTurn{config: j, key: key}
	if err := t.shared.exchange(ctx, "read", "", nil); err != nil {
		return err
	}
	row := t.shared.row
	if err := t.bindCandidate(previous, exists); err != nil {
		return err
	}
	if row.Revision != 0 && action != "status" && row.Intent != intent {
		return ErrConflict
	}
	if action == "takeover" {
		return t.takeover(ctx, exists, intent)
	}
	if j.Standby != nil && action == "start" {
		return ErrPolicy
	}
	if row.Revision != 0 && (row.Owner != j.role() || !exists || row.Writer != textHash(t.shared.nonce)) {
		return ErrConflict
	}
	return nil
}

// Validate prerequisites before an irreversible transfer. This command never
// calls the tool, sends a POST or releases any part of an answer.
func (t *toolTurn) takeover(ctx context.Context, exists bool, intent string) error {
	s := t.shared
	if s.config.Standby == nil || s.row.Owner != "primary" {
		return ErrConflict
	}
	var v struct{ Version int }
	if json.Unmarshal(s.row.Data, &v) != nil {
		return ErrState
	}
	switch v.Version {
	case 2:
		var p checkpoint
		if strict(s.row.Data, &p) != nil || p.Binding != t.binding || p.Context != hash(t.q.Messages) {
			return ErrState
		}
		if p.Phase != "applying" && p.Phase != "ready" {
			return ErrConflict
		}
		if _, err := inference.Open(t.engine.Policy.Inference[t.name]); err != nil {
			return ErrPolicy
		}
		for _, tool := range t.tools {
			if !pinned(Driver{Path: tool.Path, SHA: tool.SHA}) {
				return ErrPolicy
			}
		}
	case 1:
		var r savedAnswer
		if strict(s.row.Data, &r) != nil || r.Binding != t.binding || r.Receipt.Context != hash(t.q.Messages) || r.Receipt.Status != "saved" || r.Confirmed || r.Text == "" || textHash(r.Text) != r.Receipt.Digest {
			return ErrConflict
		}
	default:
		return ErrState
	}
	if !exists {
		if err := t.remember(s.key, t.currentIntent()); err != nil {
			return err
		}
	}
	if !t.authorized() {
		return ErrPolicy
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	return s.exchange(ctx, "takeover", intent, nil)
}

func (s *sharedTurn) current(ctx context.Context) bool {
	probe := sharedTurn{config: s.config, key: s.key}
	return probe.exchange(ctx, "read", "", nil) == nil && s.row.token("write") == probe.row.token("write")
}

func (t *toolTurn) bindCandidate(previous string, exists bool) error {
	row := t.shared.row
	if exists {
		_, nonce, ok := strings.Cut(strings.TrimPrefix(previous, "shared:"), ":")
		if !ok || len(nonce) != 24 || row.Revision == 0 {
			return ErrConflict
		}
		t.shared.nonce = nonce
		if previous != t.localMarker(row.Intent) {
			return ErrConflict
		}
	} else {
		t.shared.nonce = NewID()
	}
	return nil
}

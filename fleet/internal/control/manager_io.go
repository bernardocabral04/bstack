package control

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"time"
)

// A fixed, authenticated transport carries one message per process. None of
// the fields can supply a path, an adapter call or a replacement inventory.
type managerRequest struct {
	ID      string `json:"id"`
	Seconds int    `json:"failoverSeconds"`
	Action  string `json:"action"`
	Grant   grant  `json:"grant"`
}
type managerResult struct {
	Leadership
	Last   time.Time `json:"lastTick"`
	Active bool      `json:"active"`
	Error  string    `json:"error,omitempty"`
}

func (e *Engine) DaemonStatus(ctx context.Context) (any, error) {
	if e.Policy.Manager != nil {
		return e.exchangeManager(ctx, "status", grant{})
	}
	s, err := e.Read()
	if err != nil {
		return nil, err
	}
	return map[string]any{"active": s.Owner != "" && e.now().Sub(s.Heartbeat) < 90*time.Second, "lastTick": s.Heartbeat}, nil
}

func (e *Engine) exchangeManager(ctx context.Context, action string, g grant) (managerResult, error) {
	var res managerResult
	if err := ctx.Err(); err != nil {
		return res, err
	}
	m := *e.Policy.Manager
	current, err := e.currentManager()
	if err != nil {
		return res, err
	}
	e = current
	q := managerRequest{m.ID, m.FailoverSeconds, action, g}
	if m.Path == "" {
		return e.handleManager(ctx, q)
	}
	if !m.valid() {
		return res, ErrPolicy
	}
	timeout := time.Duration(m.FailoverSeconds) * time.Second
	if action == "tick" {
		timeout = 30 * time.Minute
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, m.Path)
	cmd.WaitDelay = 2 * time.Second
	cmd.Dir = filepath.Dir(m.Path)
	cmd.Env = []string{"HOME=" + os.Getenv("HOME"), "PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8"}
	raw, _ := json.Marshal(q)
	cmd.Stdin = bytes.NewReader(raw)
	var output limited
	cmd.Stdout = &output
	if cmd.Run() != nil || strict(output.buf.Bytes(), &res) != nil || res.ID != m.ID {
		if ctx.Err() != nil {
			return res, ctx.Err()
		}
		return res, ErrState
	}
	switch res.Error {
	case "":
		if action != "status" && (res.Epoch == 0 || action != "acquire" && g.Epoch != res.Epoch) {
			return res, ErrConflict
		}
		return res, nil
	case "busy":
		return res, ErrBusy
	case "conflict":
		return res, ErrConflict
	default:
		return res, ErrState
	}
}

func (e Engine) handleManager(ctx context.Context, q managerRequest) (managerResult, error) {
	var res managerResult
	m := e.Policy.Manager
	if m == nil || m.Path != "" || q.ID != m.ID || q.Seconds != m.FailoverSeconds {
		return res, ErrPolicy
	}
	res.ID = m.ID
	g := q.Grant
	res.Epoch = g.Epoch
	if q.Action == "status" {
		if g != (grant{}) {
			return res, ErrInput
		}
		s, err := e.readManager(ctx)
		if err != nil {
			return res, err
		}
		if s.Leadership.ID != "" {
			res.Leadership = s.Leadership
		}
		res.Last = s.Heartbeat
		res.Active = s.Owner != "" && e.now().Sub(s.Heartbeat) < time.Duration(m.FailoverSeconds)*time.Second
		return res, nil
	}
	if len(g.Writer) != 24 || !idRE.MatchString(g.Writer) {
		return res, ErrInput
	}
	if q.Action == "acquire" && g.Epoch == 0 {
		next, err := e.elect(g.Writer, nil)
		res.Epoch = next.Epoch
		return res, err
	}
	if g.Epoch == 0 {
		return res, ErrInput
	}
	e.leader = &g
	switch q.Action {
	case "pulse", "release":
		err := e.update(func(s *State) error {
			if q.Action == "pulse" {
				s.Leadership.Pulse++
				s.Heartbeat = e.now()
			} else {
				s.Owner = ""
				s.Leadership.Role = ""
			}
			return nil
		})
		return res, err
	case "tick":
		return res, e.Tick(ctx, g.Writer)
	default:
		return res, ErrInput
	}
}

// ManagerIO is intended for a trusted, operator-pinned SSH command only.
func ManagerIO(in io.Reader, out io.Writer) error {
	var q managerRequest
	raw, err := io.ReadAll(io.LimitReader(in, 4097))
	if err != nil || len(raw) > 4096 || strict(raw, &q) != nil {
		return ErrInput
	}
	e, err := Home(false)
	if err != nil {
		return err
	}
	res, err := e.handleManager(context.Background(), q)
	if errors.Is(err, ErrBusy) {
		res.Error = "busy"
	} else if errors.Is(err, ErrConflict) {
		res.Error = "conflict"
	} else if err != nil {
		return err
	}
	return json.NewEncoder(out).Encode(res)
}

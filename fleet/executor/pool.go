package executor

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

// PoolCheckout is a precondition for execution, not a transfer. In particular
// never run the destination's stale checkout in place of local edits.
type PoolCheckout struct {
	Dir    string `json:"dir"`
	Origin string `json:"origin"`
	Head   string `json:"head"`
}

var errPoolCheckout = errors.New("Usa um checkout Git limpo na mesma pasta relativa a HOME e na mesma revisão nos dois destinos, ou --home para comandos independentes.")

func (e *Executor) PoolCheckout(dir string) (PoolCheckout, error) {
	rel, err := filepath.Rel(e.home, dir)
	if err != nil || badRelative(rel) || rel == "." {
		return PoolCheckout{}, errPoolCheckout
	}
	real, err := filepath.EvalSymlinks(dir)
	if err != nil || dir != real {
		return PoolCheckout{}, errPoolCheckout
	}
	origin, err := e.git.identity(dir)
	if err != nil {
		return PoolCheckout{}, errPoolCheckout
	}
	head, err := e.git.rev(dir, "HEAD")
	if err != nil || !objectID.MatchString(head) {
		return PoolCheckout{}, errPoolCheckout
	}
	status, err := e.git.line(dir, "--no-optional-locks", "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none")
	if err != nil || status != "" {
		return PoolCheckout{}, errPoolCheckout
	}
	return PoolCheckout{rel, origin, head}, nil
}

type PoolRequest struct {
	Direct      bool          `json:"direct,omitempty"`
	Pool        string        `json:"pool"`
	Source      string        `json:"source"`
	Target      string        `json:"target"`
	Environment string        `json:"environment"`
	Checkout    *PoolCheckout `json:"checkout,omitempty"`
	Home        bool          `json:"home"`
	Args        []string      `json:"args"`
	RequestID   string        `json:"requestId,omitempty"`
	DrainOutput bool          `json:"drainOutput,omitempty"`
	// Set only by the verified admission receiver. The public wire request
	// and the digest used by earlier receipt readers remain unchanged.
	verifyCheckout bool
}

const PoolRequestLimit = 1 << 20

// Only a fixed command goes through the remote shell. This is intentionally
// separate from the read-only worker. Never resend after losing the connection.
func (e *Executor) DispatchPool(req PoolRequest, out, errOut io.Writer) int {
	m, ok := e.inv.Machines[req.Target]
	if !ok || req.DrainOutput || req.Target == e.inv.Local || req.Source != e.inv.Local || req.Environment != m.Environment {
		return 2
	}
	b, err := json.Marshal(req)
	if err != nil || len(b) > PoolRequestLimit || req.RequestID != "" && !req.ReceiptQuery().Valid() {
		return 2
	}
	cmd := exec.Command("ssh", sshArgs(m.SSH, `"$HOME/.local/bin/fleet" pool-exec`, true)...)
	cmd.Stdin = bytes.NewReader(b)
	cmd.Stdout, cmd.Stderr = out, errOut
	if err := cmd.Run(); err != nil {
		if cmd.ProcessState == nil || cmd.ProcessState.ExitCode() < 0 || cmd.ProcessState.ExitCode() == 255 {
			fmt.Fprintln(errOut, "Resultado SSH incerto. Confirma o destino antes de repetir.")
			return 255
		}
		return cmd.ProcessState.ExitCode()
	}
	return 0
}

func (e *Executor) RunInPool(req PoolRequest, in io.Reader, out, errOut io.Writer) int {
	// Legacy, local and unverified callers cannot select the new I/O mode.
	if req.DrainOutput {
		return 2
	}
	return e.runPoolRequest(req, in, out, errOut)
}

func (e *Executor) runPoolRequest(req PoolRequest, in io.Reader, out, errOut io.Writer) int {
	if req.Target != e.inv.Local || req.Environment != e.inv.Machines[e.inv.Local].Environment || len(req.Args) == 0 || req.Args[0] == "" {
		return 2
	}
	if req.RequestID != "" {
		return e.runWithReceipt(req, in, out, errOut)
	}
	dir, code := e.poolDirectory(req, errOut)
	if code != 0 {
		return code
	}
	if dir != "" {
		prev, err := os.Open(".")
		if err != nil {
			return 3
		}
		defer prev.Close()
		if err := os.Chdir(dir); err != nil {
			return 3
		}
		defer prev.Chdir()
		original := e.env
		defer func() { e.env = original }()
		e.env = e.poolEnv(dir)
	}
	return e.Main(append([]string{"run", "--"}, req.Args...), in, out, errOut)
}

// RunVerifiedInPool keeps the stricter Git checks through actual admission,
// including a second check when a queued heavy job obtains its slot.
func (e *Executor) RunVerifiedInPool(req PoolRequest, in io.Reader, out, errOut io.Writer) int {
	if req.RequestID == "" || req.Source == e.inv.Local || req.Home != (req.Checkout == nil) {
		return 2
	}
	req.verifyCheckout = !req.Home
	return e.runPoolRequest(req, in, out, errOut)
}

func (e *Executor) poolDirectory(req PoolRequest, errOut io.Writer) (string, int) {
	if req.Home {
		if req.Checkout != nil {
			return "", 2
		}
		return e.home, 0
	}
	if req.Source != e.inv.Local {
		if req.Checkout == nil || badRelative(req.Checkout.Dir) || strings.ContainsRune(req.Checkout.Dir, 0) {
			return "", 2
		}
		dir := filepath.Join(e.home, req.Checkout.Dir)
		var got PoolCheckout
		var err error
		if req.verifyCheckout {
			got, err = e.VerifiedPoolCheckout(context.Background(), req.Checkout.Dir)
		} else {
			got, err = e.PoolCheckout(dir)
		}
		if err != nil || got != *req.Checkout {
			fmt.Fprintln(errOut, errPoolCheckout)
			return "", 3
		}
		return dir, 0
	}
	return "", 0
}

func (e *Executor) poolEnv(dir string) []string {
	if dir == "" {
		return e.env
	}
	env := make([]string, 0, len(e.env)+1)
	for _, kv := range e.env {
		if !strings.HasPrefix(kv, "PWD=") {
			env = append(env, kv)
		}
	}
	return append(env, "PWD="+dir)
}

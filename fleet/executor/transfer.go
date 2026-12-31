package executor

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

// outgoing is the source record of a task, compatible with Agent Home.
type outgoing struct {
	ID      string   `json:"id"`
	Machine string   `json:"machine"`
	Origin  string   `json:"origin"`
	Base    string   `json:"base"`
	Initial string   `json:"initial"`
	Repo    string   `json:"repo"`
	Kind    string   `json:"kind"`
	Include []string `json:"include"`
	Commit  string   `json:"commit,omitempty"`
	Result  string   `json:"result,omitempty"`
	New     []string `json:"new,omitempty"`
}

// Call sends one worker operation to name. The local machine answers in
// process. The result is the worker's JSON.
func (e *Executor) Call(name, op string, data any) (json.RawMessage, error) {
	if name == e.inv.Local {
		raw, err := json.Marshal(data)
		if err != nil {
			return nil, err
		}
		result, err := e.receive(Request{Machine: name, Environment: e.inv.Machines[name].Environment, Op: op, Data: raw})
		if err != nil {
			return nil, err
		}
		return json.Marshal(result)
	}
	m, ok := e.inv.Machines[name]
	if !ok {
		return nil, fmt.Errorf("Máquina fora do inventário: %s.", name)
	}
	request := map[string]any{"machine": name, "op": op, "data": data}
	if m.Environment != "" {
		request["environment"] = m.Environment
	}
	req, err := json.Marshal(request)
	if err != nil {
		return nil, err
	}
	out, err := e.transport(name, m, op, req)
	if err != nil {
		return nil, err
	}
	if !json.Valid(out) {
		return nil, errors.New("Resposta inválida do destino.")
	}
	return bytes.TrimSpace(out), nil
}

func (e *Executor) transfer(action string, f parsed) (any, error) {
	g := e.git
	local := e.inv.Local
	if action == "gc" {
		target := f.pos[0]
		if target == "local" {
			target = local
		}
		return e.Call(target, "gc", map[string]bool{"apply": f.bools["--apply"]})
	}
	dir := e.dir
	if dir == "" {
		wd, err := os.Getwd()
		if err != nil {
			return nil, err
		}
		dir = wd
	}
	repo, err := g.line(dir, "rev-parse", "--show-toplevel")
	if err != nil {
		return nil, err
	}
	origin, err := g.identity(repo)
	if err != nil {
		return nil, err
	}
	include := list(f.lists["--include"])
	if action == "sync" {
		machine, destination := f.pos[0], f.pos[1]
		kinds := f.lists["--kind"]
		kind := kinds[len(kinds)-1]
		if machine == local {
			return nil, errors.New("Escolhe outra máquina.")
		}
		base, err := g.rev(repo, "HEAD")
		if err != nil {
			return nil, err
		}
		initial, err := g.snapshot(repo, include)
		if err != nil {
			return nil, err
		}
		dl, err := g.diff(repo, base, initial, include)
		if err != nil {
			return nil, err
		}
		if !f.bools["--apply"] {
			return struct {
				Base        string   `json:"base"`
				Origin      string   `json:"origin"`
				Files       []string `json:"files"`
				Destination string   `json:"destination"`
			}{base, origin, dl.Files, destination}, nil
		}
		id := make([]byte, 12)
		if _, err := rand.Read(id); err != nil {
			return nil, err
		}
		tok := hex.EncodeToString(id)
		raw, err := e.Call(machine, "preflight", map[string]string{"id": tok, "base": base, "origin": origin, "repo": destination})
		if err != nil {
			return nil, err
		}
		var target struct {
			Repo string `json:"repo"`
		}
		if err := json.Unmarshal(raw, &target); err != nil || target.Repo == "" {
			return nil, errors.New("Resposta inválida do destino.")
		}
		file, _ := e.record("outgoing", tok)
		meta := outgoing{ID: tok, Machine: machine, Origin: origin, Base: base, Initial: initial,
			Repo: repo, Kind: kind, Include: include}
		if err := save(file, meta); err != nil {
			return nil, err
		}
		if _, err := g.git(repo, "update-ref", e.taskRefPrefix()+tok, initial); err != nil {
			return nil, err
		}
		result, err := e.Call(machine, "prepare", map[string]string{"id": tok, "base": base, "initial": initial,
			"origin": origin, "repo": target.Repo, "kind": kind, "patch": dl.Patch})
		if err != nil {
			return nil, fmt.Errorf("Verifica a tarefa %s antes de repetir: %v", tok, err)
		}
		return result, nil
	}

	id := f.pos[0]
	file, err := e.record("outgoing", id)
	if err != nil {
		return nil, err
	}
	var meta outgoing
	raw, err := os.ReadFile(file)
	if err != nil {
		return nil, errors.New("Tarefa desconhecida nesta origem.")
	}
	if err := decode(raw, &meta, "id", "machine", "origin", "base", "initial", "repo", "kind", "include"); err != nil {
		return nil, err
	}
	if meta.Repo != repo || meta.Origin != origin {
		return nil, errors.New("Usa o checkout de partida.")
	}
	remote := meta.Machine
	if action == "finish" {
		verified := meta.Result
		if verified == "" {
			verified = meta.Initial
		}
		if meta.Kind == "edit" {
			pending := meta.Result == ""
			if !pending {
				head, err := g.rev(repo, "HEAD^{tree}")
				if err != nil {
					return nil, err
				}
				pending = head != verified
			}
			if pending {
				if err := e.integrated(repo, meta, verified); err != nil {
					return nil, err
				}
			}
		}
		result, err := e.Call(remote, "finish", map[string]any{"id": id, "verified": verified, "include": list(meta.New)})
		if err != nil {
			return nil, err
		}
		if _, err := g.git(repo, "update-ref", "-d", e.taskRefPrefix()+id); err != nil {
			return nil, err
		}
		if err := os.Remove(file); err != nil {
			return nil, err
		}
		return result, nil
	}

	raw, err = e.Call(remote, "collect", map[string]any{"id": id, "include": include})
	if err != nil {
		return nil, err
	}
	var changes collected
	if err := json.Unmarshal(raw, &changes); err != nil {
		return nil, errors.New("Resposta inválida do destino.")
	}
	mode := "direct"
	if f.bools["--branch"] || changes.Structural {
		mode = "branch"
	}
	result := struct {
		Mode    string   `json:"mode"`
		Files   []string `json:"files"`
		Final   string   `json:"final"`
		Omitted []string `json:"omitted"`
		Branch  string   `json:"branch,omitempty"`
	}{mode, list(changes.Files), changes.Final, list(changes.Omitted), ""}
	if !f.bools["--apply"] {
		return result, nil
	}
	if meta.Kind != "edit" {
		return nil, errors.New("Tarefa de verificação com alterações. Inspeciona a worktree.")
	}
	if !sameSet(result.Omitted, f.lists["--omit"]) {
		return nil, errors.New("Revê os ficheiros novos. Usa --include ou --omit após verificar a pré-visualização.")
	}
	meta.Commit = ""
	if len(changes.Files) > 0 {
		if mode == "branch" {
			result.Branch, meta.Commit, err = e.branch(repo, id, meta, changes)
			if err != nil {
				return nil, err
			}
		} else {
			head, err := g.rev(repo, "HEAD")
			if err != nil {
				return nil, err
			}
			snap, err := g.snapshot(repo, meta.Include)
			if err != nil {
				return nil, err
			}
			if head != meta.Base || snap != meta.Initial {
				return nil, errors.New("A origem mudou. Preserva as versões com --branch.")
			}
			if err := g.apply(repo, changes.Patch, ""); err != nil {
				return nil, err
			}
		}
	}
	meta.Result, meta.New = changes.Final, include
	if err := save(file, meta); err != nil {
		return nil, err
	}
	return result, nil
}

// integrated checks that the collected result reached a verified commit.
func (e *Executor) integrated(repo string, meta outgoing, verified string) error {
	g := e.git
	missing := errors.New("Falta recolher e integrar o resultado num commit verificado.")
	if meta.Commit == "" {
		return missing
	}
	tree, err := g.rev(repo, meta.Commit+"^{tree}")
	if err != nil {
		return err
	}
	head, err := g.rev(repo, "HEAD")
	if err != nil {
		return err
	}
	if tree != verified || head == meta.Base {
		return missing
	}
	if _, err := g.git(repo, "merge-base", "--is-ancestor", meta.Commit, "HEAD"); err == nil {
		return nil
	}
	// Squash or rebase with parallel work. Confirm every received path.
	raw, err := g.git(repo, "diff", "--no-renames", "--name-only", "-z", meta.Base, meta.Commit)
	if err != nil {
		return err
	}
	changed := paths(raw)
	if len(changed) == 0 {
		return errors.New("Falta integrar o resultado verificado da branch.")
	}
	rest, err := g.git(repo, append([]string{"diff", "--name-only", "-z", meta.Commit, "HEAD", "--"}, changed...)...)
	if err != nil {
		return err
	}
	if len(rest) > 0 {
		return errors.New("Falta integrar o resultado verificado da branch.")
	}
	return nil
}

// branch records the result as refs/heads/fleet/ID without touching the checkout.
func (e *Executor) branch(repo, id string, meta outgoing, changes collected) (string, string, error) {
	g := e.git
	ref := "refs/heads/fleet/" + id
	tmp, err := os.MkdirTemp("", "fleet-index-")
	if err != nil {
		return "", "", err
	}
	defer os.RemoveAll(tmp)
	index := filepath.Join(tmp, "index")
	if _, err := g.run(repo, nil, index, "read-tree", meta.Initial); err != nil {
		return "", "", err
	}
	if err := g.apply(repo, changes.Patch, index, "--cached"); err != nil {
		return "", "", err
	}
	out, err := g.run(repo, nil, index, "write-tree")
	if err != nil {
		return "", "", err
	}
	if strings.TrimSpace(string(out)) != changes.Final {
		return "", "", errors.New("A árvore recebida não coincide com o resultado.")
	}
	commit, err := g.line(repo, "commit-tree", changes.Final, "-p", meta.Base, "-m", "Fleet "+id)
	if err != nil {
		return "", "", err
	}
	if _, err := g.git(repo, "update-ref", ref, commit, ""); err != nil {
		return "", "", err
	}
	return ref, commit, nil
}

func sameSet(a, b []string) bool {
	set := func(s []string) map[string]bool {
		m := map[string]bool{}
		for _, v := range s {
			m[v] = true
		}
		return m
	}
	x, y := set(a), set(b)
	if len(x) != len(y) {
		return false
	}
	for k := range x {
		if !y[k] {
			return false
		}
	}
	return true
}

// SSH options come before the user's ssh_config, where the first value wins.
// Each call opens and closes its own connection: a ControlMaster from the
// user's configuration would outlive the command (ControlPersist) and keep
// the heavy scope and its slot busy, or reuse a master opened elsewhere.
// Pool operations, inspections and separate transfer connections may need
// longer to connect. The overall deadlines and single attempt still apply.
func sshArgs(destination, worker string, longerConnect bool) []string {
	timeout := "-oConnectTimeout=4"
	if longerConnect {
		timeout = "-oConnectTimeout=12"
	}
	return []string{"-oBatchMode=yes", timeout, "-oStrictHostKeyChecking=yes",
		"-oForwardAgent=no", "-oControlMaster=no", "-oControlPath=none", "-oControlPersist=no", "--", destination, worker}
}

// sshTransport runs the worker on the destination with host key checking,
// batch mode, no agent forwarding and no connection sharing.
func sshTransport(worker string, env []string) Transport {
	return sshTransportContext(context.Background(), worker, env)
}

// InspectionTransport limits the lifetime of read-only probes. A wait for
// capacity must never cancel or retry the command ultimately dispatched.
func InspectionTransport(ctx context.Context, worker string) Transport {
	send := sshTransportContext(ctx, worker, os.Environ())
	return func(name string, m Machine, op string, request []byte) ([]byte, error) {
		if op != "inspect" {
			return nil, errors.New("Sonda reservada a leituras de capacidade.")
		}
		return send(name, m, op, request)
	}
}

// Choose once, before opening SSH. Pool admission, execution and receipts
// always use Machine.SSH directly, including when a transfer is refused.
func (m Machine) workerDestination(worker, op string) (string, error) {
	if m.TransferSSH == "" {
		return m.SSH, nil
	}
	if worker != NativeWorker {
		return "", ErrInventory
	}
	switch op {
	case "inspect", "status":
		return m.SSH, nil
	case "gc", "preflight", "prepare", "collect", "finish":
		return m.TransferSSH, nil
	default:
		return "", ErrInventory
	}
}

func sshTransportContext(parent context.Context, worker string, env []string) Transport {
	return func(name string, m Machine, op string, request []byte) ([]byte, error) {
		destination, err := m.workerDestination(worker, op)
		if err != nil {
			return nil, err
		}
		timeout := 120 * time.Second
		switch op {
		case "status", "inspect", "health":
			timeout = 15 * time.Second
		case "apply":
			timeout = 1900 * time.Second
		}
		ctx, cancel := context.WithTimeout(parent, timeout)
		defer cancel()
		fileRoute := m.TransferSSH != "" && destination == m.TransferSSH
		cmd := exec.CommandContext(ctx, "ssh", sshArgs(destination, worker, op == "inspect" || fileRoute)...)
		if parent.Done() != nil || op == "inspect" {
			cmd.WaitDelay = time.Second
		}
		cmd.Env = env
		cmd.Stdin = bytes.NewReader(request)
		if op == "inspect" {
			reply, err := runProbe(ctx, cancel, cmd)
			if parent.Err() != nil {
				return nil, parent.Err()
			}
			return reply, err
		}
		var out, errOut bytes.Buffer
		cmd.Stdout, cmd.Stderr = &out, &errOut
		err = cmd.Run()
		if parent.Err() != nil {
			return nil, parent.Err()
		}
		if ctx.Err() != nil {
			return nil, fmt.Errorf("%s sem resposta em %s.", name, timeout)
		}
		if err != nil {
			msg := []rune(strings.TrimSpace(errOut.String()))
			if len(msg) > 450 {
				msg = msg[len(msg)-450:]
			}
			if len(msg) == 0 {
				code := -1
				if cmd.ProcessState != nil {
					code = cmd.ProcessState.ExitCode()
				}
				return nil, fmt.Errorf("SSH %d", code)
			}
			return nil, errors.New(string(msg))
		}
		return out.Bytes(), nil
	}
}

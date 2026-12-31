package executor

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"time"
)

// Request is the worker protocol shared with Agent Home.
type Request struct {
	Machine     string          `json:"machine"`
	Environment string          `json:"environment,omitempty"`
	Op          string          `json:"op"`
	Data        json.RawMessage `json:"data"`
}

// WorkerOps lists the worker operations implemented natively. apply,
// health and doctor are separate from the executor.
var WorkerOps = []string{"status", "inspect", "gc", "preflight", "prepare", "collect", "finish"}

// Serve answers one worker request read from in. It writes indented JSON to
// out and returns 0, or writes the message to errOut and returns 1.
func (e *Executor) Serve(in io.Reader, out, errOut io.Writer) int {
	var req Request
	dec := json.NewDecoder(io.LimitReader(in, 64<<20))
	result, err := any(nil), dec.Decode(&req)
	if err == nil {
		result, err = e.receive(req)
	}
	if err == nil {
		err = writeJSON(out, result)
	}
	if err != nil {
		fmt.Fprintln(errOut, err)
		return 1
	}
	return 0
}

// keys reports the fields present in a JSON object.
func keys(raw json.RawMessage) (map[string]json.RawMessage, error) {
	var m map[string]json.RawMessage
	if err := json.Unmarshal(raw, &m); err != nil || m == nil {
		return nil, errors.New("Pedido ou registo inválido.")
	}
	return m, nil
}

// decode fills v from raw after checking that every required field is present.
func decode(raw json.RawMessage, v any, required ...string) error {
	m, err := keys(raw)
	if err != nil {
		return err
	}
	for _, k := range required {
		if _, ok := m[k]; !ok {
			return fmt.Errorf("Falta o campo %s.", k)
		}
	}
	if err := json.Unmarshal(raw, v); err != nil {
		return errors.New("Pedido ou registo inválido.")
	}
	return nil
}

func (e *Executor) receive(req Request) (any, error) {
	if e.inv.Local == "" || req.Machine != e.inv.Local {
		return nil, errors.New("Host diferente do inventário.")
	}
	m := e.inv.Machines[e.inv.Local]
	if (e.inv.Standalone || req.Environment != "") && req.Environment != m.Environment {
		return nil, errors.New("Ambiente diferente do inventário.")
	}
	switch req.Op {
	case "inspect":
		data, err := os.ReadFile(filepath.Join(e.home, ".t3", "userdata", "environment-id"))
		if err != nil || m.Environment == "" || strings.TrimSpace(string(data)) != m.Environment {
			return nil, errors.New("Identidade T3 por confirmar.")
		}
		st, err := e.Probe()
		if err != nil {
			return nil, err
		}
		git, _ := output("git", "--version")
		heavy, err := os.Stat(filepath.Join(e.home, ".local", "bin", "heavy"))
		// The Agent Home compatibility worker cannot accept a native admission.
		var nativeV1 int
		if e.inv.Standalone {
			nativeV1 = 1
		}
		return struct {
			Status
			Environment  string `json:"environment"`
			Matches      bool   `json:"environment_matches"`
			Git          string `json:"git,omitempty"`
			Heavy        bool   `json:"heavy"`
			Admission    int    `json:"pool_admission,omitempty"`
			Verification int    `json:"pool_verification,omitempty"`
			OutputDrain  int    `json:"pool_output_drain,omitempty"`
		}{
			Status: st, Environment: m.Environment, Matches: true, Git: git,
			Heavy:     err == nil && heavy.Mode().IsRegular() && heavy.Mode()&0111 != 0,
			Admission: nativeV1, Verification: nativeV1, OutputDrain: nativeV1,
		}, nil
	case "status":
		return e.Probe()
	case "gc":
		var d struct {
			Apply bool `json:"apply"`
		}
		if err := decode(req.Data, &d, "apply"); err != nil {
			return nil, err
		}
		return e.cleanup(d.Apply, "")
	case "preflight", "prepare", "collect", "finish":
		return e.receiveTask(req.Op, req.Data)
	}
	return nil, fmt.Errorf("Operação %q não suportada pelo executor nativo.", req.Op)
}

// incoming is the destination record of a task, compatible with Agent Home.
// The confirmation fields exist only after finish.
type incoming struct {
	Repo          string `json:"repo"`
	Base          string `json:"base"`
	Initial       string `json:"initial"`
	Kind          string `json:"kind"`
	*confirmation `json:"-"`
}

func (m incoming) MarshalJSON() ([]byte, error) {
	type base struct {
		Repo    string `json:"repo"`
		Base    string `json:"base"`
		Initial string `json:"initial"`
		Kind    string `json:"kind"`
	}
	b := base{m.Repo, m.Base, m.Initial, m.Kind}
	if m.confirmation == nil {
		return json.Marshal(b)
	}
	c := *m.confirmation
	c.Include = list(c.Include)
	return json.Marshal(struct {
		base
		confirmation
	}{b, c})
}

// confirmation is added by finish.
type confirmation struct {
	Verified string   `json:"verified"`
	Include  []string `json:"include"`
	Finished float64  `json:"finished"`
	Inode    uint64   `json:"inode"`
	Index    string   `json:"index"`
	Expires  float64  `json:"expires"`
}

type receipt struct {
	Verified string   `json:"verified"`
	Include  []string `json:"include"`
	Expires  float64  `json:"expires"`
}

func (e *Executor) record(area, id string) (string, error) {
	if !token.MatchString(id) {
		return "", errors.New("Identificador de tarefa inválido.")
	}
	return filepath.Join(e.state, area, id+".json"), nil
}

func (e *Executor) worktree(id string) string { return filepath.Join(e.state, "trees", id) }

// save replaces file atomically with a 0600 copy.
func save(file string, v any) error {
	dir := filepath.Dir(file)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	raw, err := json.Marshal(v)
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(dir, ".tmp-")
	if err != nil {
		return err
	}
	_, werr := tmp.Write(raw)
	cerr := tmp.Close()
	if werr != nil || cerr != nil {
		os.Remove(tmp.Name())
		return errors.Join(werr, cerr)
	}
	return os.Rename(tmp.Name(), file)
}

func exists(p string) bool { _, err := os.Stat(p); return err == nil }

func isLink(p string) bool {
	info, err := os.Lstat(p)
	return err == nil && info.Mode()&os.ModeSymlink != 0
}

func readIncoming(file string) (incoming, map[string]json.RawMessage, error) {
	var meta incoming
	raw, err := os.ReadFile(file)
	if err != nil {
		return meta, nil, errors.New("Tarefa desconhecida neste destino.")
	}
	if err := decode(raw, &meta, "repo", "base", "initial", "kind"); err != nil {
		return meta, nil, err
	}
	m, _ := keys(raw)
	if _, ok := m["expires"]; ok {
		var c confirmation
		if err := decode(raw, &c, "verified", "include", "finished", "inode", "index"); err != nil {
			return meta, nil, err
		}
		meta.confirmation = &c
	}
	return meta, m, nil
}

type taskData struct {
	ID       string   `json:"id"`
	Repo     string   `json:"repo"`
	Base     string   `json:"base"`
	Origin   string   `json:"origin"`
	Initial  string   `json:"initial"`
	Kind     string   `json:"kind"`
	Patch    string   `json:"patch"`
	Include  []string `json:"include"`
	Verified string   `json:"verified"`
}

func (e *Executor) receiveTask(op string, raw json.RawMessage) (any, error) {
	required := map[string][]string{
		"preflight": {"id", "repo", "base", "origin"},
		"prepare":   {"id", "repo", "base", "origin", "initial", "kind", "patch"},
		"collect":   {"id", "include"},
		"finish":    {"id", "verified"},
	}[op]
	var d taskData
	if err := decode(raw, &d, required...); err != nil {
		return nil, err
	}
	file, err := e.record("incoming", d.ID)
	if err != nil {
		return nil, err
	}
	tree := e.worktree(d.ID)
	g := e.git
	if op == "preflight" || op == "prepare" {
		repo := d.Repo
		if repo == "~" || strings.HasPrefix(repo, "~/") {
			repo = filepath.Join(e.home, repo[1:])
		}
		if !filepath.IsAbs(repo) {
			return nil, errors.New("Indica um caminho absoluto no destino.")
		}
		repo = resolve(repo)
		top, err := g.line(repo, "rev-parse", "--show-toplevel")
		if err != nil {
			return nil, err
		}
		if repo != top {
			return nil, errors.New("Indica a raiz do checkout no destino.")
		}
		origin, err := g.identity(repo)
		if err != nil {
			return nil, err
		}
		if origin != d.Origin || !objectID.MatchString(d.Base) {
			return nil, errors.New("Origem ou base incompatível.")
		}
		if got, err := g.rev(repo, d.Base+"^{commit}"); err != nil || got != d.Base || exists(file) || exists(tree) || isLink(tree) {
			return nil, errors.New("Base indisponível ou tarefa existente.")
		}
		if op == "preflight" {
			return map[string]string{"base": d.Base, "repo": repo}, nil
		}
		if d.Kind != "check" && d.Kind != "edit" {
			return nil, errors.New("Tipo de tarefa inválido.")
		}
		if err := os.MkdirAll(filepath.Dir(tree), 0o700); err != nil {
			return nil, err
		}
		if _, err := g.git(repo, "worktree", "add", "--detach", tree, d.Base); err != nil {
			return nil, err
		}
		initial, err := "", g.apply(tree, d.Patch, "", "--index")
		if err == nil {
			initial, err = g.snapshot(tree, nil)
		}
		if err != nil {
			return nil, fmt.Errorf("Falha ao preparar %s. Preservada para revisão. %v", tree, err)
		}
		if initial != d.Initial {
			return nil, fmt.Errorf("Cópia diferente da origem. Inspeciona %s.", tree)
		}
		if _, err := g.git(repo, "update-ref", e.taskRefPrefix()+d.ID, initial); err != nil {
			return nil, err
		}
		if err := save(file, incoming{Repo: repo, Base: d.Base, Initial: initial, Kind: d.Kind}); err != nil {
			return nil, err
		}
		return struct {
			ID      string `json:"id"`
			Path    string `json:"path"`
			Base    string `json:"base"`
			Initial string `json:"initial"`
		}{d.ID, tree, d.Base, initial}, nil
	}

	include := list(d.Include)
	rfile, _ := e.record("finished", d.ID)
	if op == "finish" && exists(rfile) {
		var prior receipt
		raw, err := os.ReadFile(rfile)
		if err == nil {
			err = decode(raw, &prior, "verified", "include", "expires")
		}
		if err != nil {
			return nil, err
		}
		if prior.Verified != d.Verified || !slices.Equal(list(prior.Include), include) {
			return nil, errors.New("Confirmação diferente da anterior.")
		}
		return map[string]any{"expires": prior.Expires, "confirmed": true}, nil
	}
	meta, _, err := readIncoming(file)
	if err != nil {
		return nil, err
	}
	if c := meta.confirmation; c != nil {
		if op == "finish" && c.Verified == d.Verified && slices.Equal(list(c.Include), include) {
			return map[string]any{"expires": c.Expires, "confirmed": true}, nil
		}
		return nil, errors.New("A tarefa já foi confirmada.")
	}
	if _, err := e.validate(tree, meta); err != nil {
		return nil, err
	}
	final, err := g.snapshot(tree, include)
	if err != nil {
		return nil, err
	}
	if op == "collect" {
		raw, err := g.git(tree, "ls-files", "--others", "--exclude-standard", "-z")
		if err != nil {
			return nil, err
		}
		omitted := sortedDiff(paths(raw), include)
		dl, err := g.diff(tree, meta.Initial, final, include)
		if err != nil {
			return nil, err
		}
		return collected{Final: final, Omitted: omitted, delta: dl}, nil
	}
	if op == "finish" && final == d.Verified {
		info, err := os.Stat(tree)
		if err != nil {
			return nil, err
		}
		index, err := g.line(tree, "write-tree")
		if err != nil {
			return nil, err
		}
		finished := float64(e.now().UnixNano()) / 1e9
		delay := 0.0
		if meta.Kind != "check" {
			delay = Retention.Seconds()
		}
		meta.confirmation = &confirmation{Verified: final, Include: include, Finished: finished,
			Inode: inode(info), Index: index, Expires: finished + delay}
		if err := save(file, meta); err != nil {
			return nil, err
		}
		results, err := e.cleanup(true, file)
		if err != nil {
			return nil, err
		}
		return map[string]any{"expires": meta.Expires, "cleanup": results}, nil
	}
	return nil, errors.New("O destino mudou ou a operação é inválida.")
}

// collected keeps the Agent Home field order: final, omitted, files, patch, structural.
type collected struct {
	Final   string   `json:"final"`
	Omitted []string `json:"omitted"`
	delta
}

// validate refuses a copy that moved, gained a branch or commits, or whose
// Git registration or initial reference changed. It returns the admin dir.
func (e *Executor) validate(tree string, meta incoming) (string, error) {
	g := e.git
	moved := errors.New("Worktree movida, com branch ou commits próprios. Preservada para revisão.")
	dotgit := filepath.Join(tree, ".git")
	info, err := os.Lstat(dotgit)
	if resolve(tree) != tree || err != nil || !info.Mode().IsRegular() {
		return "", moved
	}
	top, err := g.line(tree, "rev-parse", "--show-toplevel")
	if err != nil {
		return "", err
	}
	head, err := g.rev(tree, "HEAD")
	if err != nil {
		return "", err
	}
	branch, err := g.line(tree, "branch", "--show-current")
	if err != nil {
		return "", err
	}
	if resolve(tree) != top || head != meta.Base || branch != "" {
		return "", moved
	}
	common, err := g.line(meta.Repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
	if err != nil {
		return "", err
	}
	admin, err := g.line(tree, "rev-parse", "--absolute-git-dir")
	if err != nil {
		return "", err
	}
	back, err := os.ReadFile(filepath.Join(admin, "gitdir"))
	if err != nil {
		return "", err
	}
	link := strings.TrimSpace(string(back))
	if !filepath.IsAbs(link) {
		link = filepath.Join(admin, link)
	}
	if filepath.Dir(admin) != filepath.Join(common, "worktrees") || resolve(link) != dotgit {
		return "", errors.New("Registo Git da worktree incompatível.")
	}
	if ref, err := g.rev(tree, e.taskRefPrefix()+filepath.Base(tree)); err != nil || ref != meta.Initial {
		return "", errors.New("Referência inicial alterada. Worktree preservada.")
	}
	return admin, nil
}

var markers = []string{"locked", "index.lock", "HEAD.lock", "MERGE_HEAD", "CHERRY_PICK_HEAD",
	"REVERT_HEAD", "rebase-apply", "rebase-merge", "sequencer", "BISECT_START"}

// cleanupOne removes one confirmed copy whose deadline passed. An empty
// result means the deadline has not passed yet.
func (e *Executor) cleanupOne(file string, meta incoming, applyChanges bool) (result string, err error) {
	c := meta.confirmation
	if c == nil {
		return "pendente: sem confirmação da origem", nil
	}
	var delay float64
	switch meta.Kind {
	case "check":
	case "edit":
		delay = Retention.Seconds()
	default:
		return "", errors.New("Tipo de tarefa inválido.")
	}
	if math.IsInf(c.Finished, 0) || math.IsNaN(c.Finished) || c.Finished <= 0 || c.Expires != c.Finished+delay ||
		(delay == 0 && c.Verified != meta.Initial) {
		return "", errors.New("Confirmação ou prazo inválido.")
	}
	if c.Expires > float64(e.now().UnixNano())/1e9 {
		return "", nil
	}
	id := strings.TrimSuffix(filepath.Base(file), ".json")
	g := e.git
	tree := e.worktree(id)
	parked := filepath.Join(e.state, "cleanup", id)
	if exists(parked) || isLink(parked) {
		return "preservada: limpeza interrompida, rever a cópia em cleanup", nil
	}
	admin, err := e.validate(tree, meta)
	if err != nil {
		return "", err
	}
	unchanged := func() (bool, error) {
		info, err := os.Stat(tree)
		if err != nil {
			return false, err
		}
		if inode(info) != c.Inode {
			return false, nil
		}
		for _, name := range markers {
			if _, err := os.Lstat(filepath.Join(admin, name)); err == nil {
				return false, nil
			}
		}
		// Without --exclude-standard the ignored files count too.
		raw, err := g.git(tree, "ls-files", "--others", "-z")
		if err != nil {
			return false, err
		}
		if len(sortedDiff(paths(raw), c.Include)) > 0 || (c.Index != meta.Initial && c.Index != c.Verified) {
			return false, nil
		}
		index, err := g.line(tree, "write-tree")
		return index == c.Index, err
	}
	same := func() (bool, error) {
		ok, err := unchanged()
		if !ok || err != nil {
			return false, err
		}
		snap, err := g.snapshot(tree, c.Include)
		return snap == c.Verified, err
	}
	if ok, err := same(); err != nil || !ok {
		return "preservada: bloqueio, ficheiros locais ou alterações posteriores", err
	}
	if !applyChanges {
		return "elegível", nil
	}
	// Only copies with verified changes may need --force.
	head, err := g.rev(tree, "HEAD^{tree}")
	if err != nil {
		return "", err
	}
	var force []string
	if !(head == c.Index && c.Index == c.Verified) {
		force = []string{"--force"}
	}
	if again, err := e.validate(tree, meta); err != nil || again != admin {
		return "preservada: alterações durante a verificação", err
	}
	if ok, err := unchanged(); err != nil || !ok {
		return "preservada: alterações durante a verificação", err
	}
	// Move the copy off its working path before the last content check, so an
	// editor writing to the old path never writes into the removal target.
	if err := os.Mkdir(filepath.Dir(parked), 0o700); err != nil && !os.IsExist(err) {
		return "", err
	}
	if resolve(parked) != parked {
		return "", errors.New("Pasta de limpeza redirecionada.")
	}
	original := tree
	if _, err := g.git(meta.Repo, "worktree", "move", original, parked); err != nil {
		return "", err
	}
	tree = parked
	defer func() {
		if exists(parked) && !(exists(original) || isLink(original)) {
			if _, back := g.git(meta.Repo, "worktree", "move", parked, original); back != nil {
				result, err = "", back
			}
		}
	}()
	if e.inUse(tree) {
		return "preservada: ficheiros abertos ou verificação lsof indisponível", nil
	}
	if again, err := e.validate(tree, meta); err != nil || again != admin {
		return "preservada: alterações durante a verificação", err
	}
	if ok, err := same(); err != nil || !ok || exists(original) || isLink(original) {
		return "preservada: alterações durante a verificação", err
	}
	// If finish dies right after recording expires, gc still leaves a receipt.
	rfile, _ := e.record("finished", id)
	if err := save(rfile, receipt{c.Verified, list(c.Include), c.Expires}); err != nil {
		return "", err
	}
	if _, err := g.git(meta.Repo, append(append([]string{"worktree", "remove"}, force...), tree)...); err != nil {
		return "", err
	}
	if _, err := g.git(meta.Repo, "update-ref", "-d", e.taskRefPrefix()+id, meta.Initial); err != nil {
		return "", err
	}
	if err := os.Remove(file); err != nil {
		return "", err
	}
	return "removida", nil
}

// cleanup visits every incoming record, or only one. Without only it also
// reports copies left without a record.
func (e *Executor) cleanup(applyChanges bool, only string) (map[string]string, error) {
	results := map[string]string{}
	files := []string{only}
	if only == "" {
		files, _ = filepath.Glob(filepath.Join(e.state, "incoming", "*.json"))
	}
	for _, file := range files {
		id := strings.TrimSuffix(filepath.Base(file), ".json")
		result, err := e.cleanupFile(file, id, applyChanges)
		if err != nil {
			results[id] = "rever: falha de validação ou limpeza"
		} else if result != "" {
			results[id] = result
		}
	}
	if only == "" {
		for _, area := range []string{"trees", "cleanup"} {
			entries, _ := os.ReadDir(filepath.Join(e.state, area))
			for _, entry := range entries {
				name := entry.Name()
				in, _ := e.record("incoming", name)
				done, _ := e.record("finished", name)
				if token.MatchString(name) && !exists(in) && exists(filepath.Join(e.state, area, name)) && !exists(done) {
					results[name] = "preservada: cópia sem registo"
				}
			}
		}
	}
	return results, nil
}

func (e *Executor) cleanupFile(file, id string, applyChanges bool) (string, error) {
	want, err := e.record("incoming", id)
	if err != nil {
		return "", err
	}
	info, err := os.Lstat(file)
	if file != want || resolve(file) != file || err != nil || !info.Mode().IsRegular() {
		return "", errors.New("Registo inválido.")
	}
	f, err := os.Open(file)
	if err != nil {
		return "", err
	}
	defer f.Close()
	if err := tryLock(f); err != nil {
		return "", err
	}
	meta, _, err := readIncoming(file)
	if err != nil {
		return "", err
	}
	return e.cleanupOne(file, meta, applyChanges)
}

// lsofInUse treats a failed or slow check as in use.
func lsofInUse(tree string) bool {
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "lsof", "-nP", "-Fp", "+D", tree)
	out, err := cmd.Output()
	var exit *exec.ExitError
	if err != nil && !errors.As(err, &exit) {
		return true
	}
	if cmd.ProcessState == nil || cmd.ProcessState.ExitCode() != 1 || len(out) > 0 {
		return true
	}
	if exit != nil && len(exit.Stderr) > 0 {
		return true
	}
	return false
}

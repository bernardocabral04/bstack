// Package executor runs Fleet jobs and transfers. Imported inventories retain
// compatibility with Agent Home records, slot files and task references.
package executor

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"
)

// Commands lists the operations this package executes.
var Commands = []string{"run", "sync", "collect", "finish", "gc"}

// AgentHomeWorker is the remote command of the current fleet. The destination
// runs it through its login shell, with the request on stdin.
const AgentHomeWorker = `python3 -B "$HOME/.agents/fleet/tool.py" worker`

const NativeWorker = `"$HOME/.local/bin/fleet" worker`

// Retention is how long an `edit` copy stays after `finish`.
const Retention = 48 * time.Hour

// Transport sends one worker request to machine name and returns its stdout.
// A non-nil error carries the message shown to the user.
type Transport func(name string, m Machine, op string, request []byte) ([]byte, error)

// Config describes one executor. Only Inventory is required.
type Config struct {
	Inventory Inventory
	// Home defaults to the current user's home.
	Home string
	// Fleet-owned inventories use ~/.local/state/fleet/executor.
	// Migrated inventories keep the existing slots, tasks and receipts.
	State string
	// Dir is the checkout used by sync, collect and finish. Defaults to the
	// working directory.
	Dir string
	// RemoteWorker is the shell command run on the destination by the SSH
	// transport. Defaults to NativeWorker.
	RemoteWorker string
	// Transport defaults to SSH with host key checking and no agent forwarding.
	Transport Transport
	// Resources defaults to reading this machine.
	Resources func() (Resources, error)
	// Env is the environment of git and of the commands started by run.
	// Defaults to os.Environ().
	Env []string
}

// Executor runs the commands for one machine of the inventory.
type Executor struct {
	inv       Inventory
	home      string
	state     string
	dir       string
	transport Transport
	resources func() (Resources, error)
	env       []string
	git       gitRunner

	// Test hooks.
	now   func() time.Time
	inUse func(string) bool
	exec  func(string, []string, []string) error
}

// New validates cfg and fills the defaults.
func New(cfg Config) (*Executor, error) {
	if err := cfg.Inventory.Validate(); err != nil {
		return nil, err
	}
	e := &Executor{inv: cfg.Inventory, home: cfg.Home, state: cfg.State, dir: cfg.Dir,
		transport: cfg.Transport, resources: cfg.Resources, env: cfg.Env,
		now: time.Now, inUse: lsofInUse, exec: execve}
	if e.home == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return nil, err
		}
		e.home = home
	}
	if e.state == "" && e.inv.Standalone {
		e.state = filepath.Join(e.home, ".local", "state", "fleet", "executor")
	}
	if e.state == "" {
		e.state = filepath.Join(e.home, ".local", "state", "agent-home")
	}
	if !filepath.IsAbs(e.home) || !filepath.IsAbs(e.state) {
		return nil, errors.New("Home e State têm de ser caminhos absolutos.")
	}
	if e.env == nil {
		e.env = os.Environ()
	}
	e.git = gitRunner{env: e.env}
	if e.transport == nil {
		worker := cfg.RemoteWorker
		if worker == "" {
			worker = NativeWorker
		}
		e.transport = sshTransport(worker, e.env)
	}
	if e.resources == nil {
		heavy := e.heavy()
		e.resources = func() (Resources, error) { return systemResources(e.home, heavy) }
	}
	return e, nil
}

func (e *Executor) heavy() bool { return e.inv.Heavy != "" && e.inv.Local == e.inv.Heavy }

// usageError ends with code 2, like an argparse error.
type usageError string

func (u usageError) Error() string { return string(u) }

const usage = `uso: fleet run [--suite] [--runtime-seconds N] -- COMANDO...
     fleet sync MÁQUINA REPO --kind {check,edit} [--include F]... [--apply]
     fleet collect ID [--include F]... [--omit F]... [--branch] [--apply]
     fleet finish ID
     fleet gc {local,MÁQUINA} [--apply]`

// Main executes one command. args starts with the command. It returns the
// process exit code: the child's code for run, 0 on success, 1 when the
// operation is refused and 2 for invalid arguments. Results go to out as
// indented JSON and messages to errOut, as in Agent Home.
func (e *Executor) Main(args []string, in io.Reader, out, errOut io.Writer) int {
	if len(args) == 0 || !slices.Contains(Commands, args[0]) {
		fmt.Fprintln(errOut, usage)
		return 2
	}
	if wantsHelp(args) {
		fmt.Fprintln(out, usage)
		return 0
	}
	if args[0] == "run" {
		return e.run(args[1:], in, out, errOut)
	}
	result, err := e.dispatch(args)
	if err == nil {
		err = writeJSON(out, result)
	}
	var u usageError
	switch {
	case errors.As(err, &u):
		fmt.Fprintf(errOut, "%s\n%s\n", usage, u)
		return 2
	case err != nil:
		fmt.Fprintln(errOut, err)
		return 1
	}
	return 0
}

// wantsHelp looks for -h before `--` and, for run, before the command.
func wantsHelp(args []string) bool {
	for _, a := range args[1:] {
		if a == "--" || (args[0] == "run" && !strings.HasPrefix(a, "-")) {
			return false
		}
		if a == "-h" || a == "--help" {
			return true
		}
	}
	return false
}

func (e *Executor) dispatch(args []string) (any, error) {
	spec := map[string]struct {
		pos         int
		bools, list []string
	}{
		"sync":    {2, []string{"--apply"}, []string{"--kind", "--include"}},
		"collect": {1, []string{"--branch", "--apply"}, []string{"--include", "--omit"}},
		"finish":  {1, nil, nil},
		"gc":      {1, []string{"--apply"}, nil},
	}[args[0]]
	f, err := parseFlags(args[1:], spec.bools, spec.list)
	if err != nil {
		return nil, err
	}
	if len(f.pos) != spec.pos {
		return nil, usageError("número de argumentos inválido")
	}
	switch args[0] {
	case "sync":
		kinds := f.lists["--kind"]
		if len(kinds) == 0 {
			return nil, usageError("--kind é obrigatório")
		}
		if kind := kinds[len(kinds)-1]; kind != "check" && kind != "edit" {
			return nil, usageError("--kind aceita check ou edit")
		}
		if _, ok := e.inv.Machines[f.pos[0]]; !ok {
			return nil, usageError("máquina fora do inventário: " + f.pos[0])
		}
	case "gc":
		if _, ok := e.inv.Machines[f.pos[0]]; !ok && f.pos[0] != "local" {
			return nil, usageError("máquina fora do inventário: " + f.pos[0])
		}
	}
	if e.inv.Local == "" {
		return nil, errors.New("Regista esta máquina no inventário antes de executar.")
	}
	return e.transfer(args[0], f)
}

type parsed struct {
	pos   []string
	bools map[string]bool
	lists map[string][]string
}

// parseFlags accepts options anywhere, `--opt=value` and `--` before
// positionals that start with a dash. Abbreviations are not accepted.
func parseFlags(args, bools, lists []string) (parsed, error) {
	p := parsed{bools: map[string]bool{}, lists: map[string][]string{}}
	for i := 0; i < len(args); i++ {
		a := args[i]
		switch {
		case a == "--":
			p.pos = append(p.pos, args[i+1:]...)
			return p, nil
		case slices.Contains(bools, a):
			p.bools[a] = true
		case strings.HasPrefix(a, "--") && strings.Contains(a, "=") && slices.Contains(lists, a[:strings.Index(a, "=")]):
			k := a[:strings.Index(a, "=")]
			p.lists[k] = append(p.lists[k], a[len(k)+1:])
		case slices.Contains(lists, a):
			if i+1 >= len(args) {
				return p, usageError(a + " precisa de um valor")
			}
			i++
			p.lists[a] = append(p.lists[a], args[i])
		case strings.HasPrefix(a, "-") && a != "-":
			return p, usageError("opção desconhecida: " + a)
		default:
			p.pos = append(p.pos, a)
		}
	}
	return p, nil
}

// parseRun reads the options of run up to the command.
func parseRun(args []string) (suite bool, runtime *int, command []string, err error) {
	for i := 0; i < len(args); i++ {
		a := args[i]
		switch {
		case a == "--":
			return suite, runtime, args[i+1:], nil
		case a == "--suite":
			suite = true
		case a == "--runtime-seconds" || strings.HasPrefix(a, "--runtime-seconds="):
			value, ok := strings.CutPrefix(a, "--runtime-seconds=")
			if !ok {
				if i+1 >= len(args) {
					return false, nil, nil, usageError("--runtime-seconds precisa de um inteiro")
				}
				i++
				value = args[i]
			}
			n, convErr := strconv.Atoi(strings.TrimSpace(value))
			if convErr != nil {
				return false, nil, nil, usageError("--runtime-seconds precisa de um inteiro")
			}
			runtime = &n
		case strings.HasPrefix(a, "-"):
			return false, nil, nil, usageError("opção desconhecida: " + a)
		case a == "status":
			return false, nil, nil, usageError("Usa fleet pool receipt ID --json ou indica -- antes de um programa chamado status.")
		default:
			return suite, runtime, args[i:], nil
		}
	}
	return suite, runtime, nil, nil
}

// writeJSON prints like json.dumps(indent=2, ensure_ascii=False).
func writeJSON(out io.Writer, v any) error {
	if raw, ok := v.(json.RawMessage); ok {
		var buf bytes.Buffer
		if err := json.Indent(&buf, raw, "", "  "); err != nil {
			return fmt.Errorf("resposta inválida do destino: %v", err)
		}
		buf.WriteByte('\n')
		_, err := out.Write(buf.Bytes())
		return err
	}
	enc := json.NewEncoder(out)
	enc.SetEscapeHTML(false)
	enc.SetIndent("", "  ")
	return enc.Encode(v)
}

func (e *Executor) taskRefPrefix() string {
	if e.inv.Standalone {
		return "refs/fleet/"
	}
	return "refs/agent-home/"
}

// Package monitoring turns the JSON of the Fleet CLI into alerts for agents.
//
// One run reads, compares with the previous run and exits. It sends nothing,
// starts nothing and changes no Fleet resource. What it could not read stays
// unknown: a failed query never becomes a zero or closes an alert.
package monitoring

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// Schema versions `data`. A field may be added. A change of meaning or a
// removal takes a new version.
const Schema = "fleet.monitor/v1"

const Usage = `fleet monitor [--json] [--simulate] [--state CAMINHO | --no-state]
  [--mesh] [--pool NOME]... [--file FICHEIRO] [--profile PERFIL]
  [--stale-seconds N] [--queue-seconds N] [--timeout-seconds N] [--fleet CAMINHO]
fleet monitor rollback [--capture before|first | --apply --expect SHA256] [--json]

Lê a CLI uma vez, compara com a leitura anterior e termina. Não envia avisos.
rollback prepara o regresso ao monitor anterior. Sem opções apresenta apenas o plano.
--mesh e --pool contactam os adaptadores ou as máquinas, só para leitura.
Saída: 0 sem alertas, 3 com alertas, 5 leitura incompleta, 4 estado, 2 argumentos.`

var poolRE = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$`)

type options struct {
	json, simulate, noState, mesh, help bool
	fleet, path, file, profile          string
	pools                               []string
	stale, queue, timeout               time.Duration
}

func parse(args []string) (options, bool) {
	o := options{json: slices.Contains(args, "--json"), stale: 10 * time.Minute, queue: 10 * time.Minute, timeout: 30 * time.Second}
	seen := map[string]bool{}
	for len(args) > 0 {
		a := args[0]
		args = args[1:]
		if seen[a] && a != "--pool" {
			return o, false
		}
		seen[a] = true
		switch a {
		case "--json":
		case "--simulate":
			o.simulate = true
		case "--no-state":
			o.noState = true
		case "--mesh":
			o.mesh = true
		case "--help", "-h":
			o.help = true
		default:
			if len(args) == 0 || args[0] == "" || strings.HasPrefix(args[0], "-") {
				return o, false
			}
			value := args[0]
			args = args[1:]
			seconds, err := strconv.Atoi(value)
			valid := err == nil && seconds > 0 && seconds <= 86400
			d := time.Duration(seconds) * time.Second
			switch a {
			case "--state":
				o.path, valid = value, filepath.IsAbs(value) && filepath.Clean(value) == value
			case "--fleet":
				o.fleet, valid = value, filepath.IsAbs(value)
			case "--file":
				o.file, valid = value, true
			case "--profile":
				o.profile, valid = value, true
			case "--pool":
				valid = poolRE.MatchString(value) && !slices.Contains(o.pools, value) && len(o.pools) < 16
				o.pools = append(o.pools, value)
			case "--stale-seconds":
				o.stale = d
			case "--queue-seconds":
				o.queue = d
			case "--timeout-seconds":
				o.timeout, valid = d, valid && seconds <= 600
			default:
				valid = false
			}
			if !valid {
				return o, false
			}
		}
	}
	return o, !(o.noState && o.path != "") && !(o.simulate && len(o.pools) > 0)
}

type reason struct {
	Machine string `json:"machine"`
	Code    string `json:"code"`
}

// Result uses the envelope of the other commands of the CLI.
type Result struct {
	Version int       `json:"version"`
	Command string    `json:"command"`
	Source  string    `json:"source"`
	Status  string    `json:"status"` // ok, alert, incomplete, error
	At      time.Time `json:"observedAt"`
	Data    *Report   `json:"data"`
	Reasons []reason  `json:"reasons"`
	Next    string    `json:"nextAction,omitempty"`
}

func (r Result) write(o options, out, errOut io.Writer, exit int) int {
	if o.json {
		if json.NewEncoder(out).Encode(r) != nil {
			return 4
		}
		return exit
	}
	if r.Data != nil {
		r.Data.render(out, r)
	}
	if r.Status == "error" {
		fmt.Fprintln(errOut, map[string]string{
			"invalid_arguments":     "Argumentos inválidos.",
			"busy":                  "Outra leitura usa o mesmo estado. Tenta de novo ou indica outro --state.",
			"monitor_state_invalid": "O estado da monitorização não é legível ou privado. Usa --no-state para ler sem comparação.",
			"interrupted":           "Leitura interrompida. O estado anterior não mudou.",
			"monitor_state_unsaved": "Não foi possível guardar o estado. A próxima leitura vai repetir as novidades.",
		}[r.Reasons[0].Code])
	}
	if exit == 2 {
		fmt.Fprintln(errOut, Usage)
	}
	return exit
}

// Run executes `fleet monitor`. Without --fleet it queries the running
// executable, so the monitor and the CLI it reads are the same version.
func Run(args []string, out, errOut io.Writer) int {
	if len(args) > 0 && args[0] == "rollback" {
		return runRollback(args[1:], out, errOut)
	}
	o, ok := parse(args)
	r := Result{Version: 1, Command: "monitor", Source: "fleet", Status: "error", At: time.Now().UTC(), Reasons: []reason{}}
	fail := func(why string, exit int) int {
		r.Status, r.Reasons = "error", []reason{{Code: why}}
		return r.write(o, out, errOut, exit)
	}
	if !ok {
		return fail("invalid_arguments", 2)
	}
	if o.help {
		fmt.Fprintln(out, Usage)
		return 0
	}
	if o.simulate {
		r.Source = "simulation"
	}
	if o.fleet == "" {
		self, err := os.Executable()
		if err == nil && filepath.Base(self) == "fleet-monitor" {
			self, err = exec.LookPath("fleet")
		}
		if err == nil {
			o.fleet = self
		}
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	st := newState()
	if !o.noState {
		if o.path == "" {
			home, err := os.UserHomeDir()
			if err != nil || !filepath.IsAbs(home) {
				return fail("monitor_state_invalid", 4)
			}
			name := "live.json"
			if o.simulate {
				name = "simulation.json"
			}
			o.path = filepath.Join(home, ".local", "state", "fleet", "monitor", name)
		}
		unlock, err := lockState(o.path, o.timeout)
		if err == errBusy {
			return fail("busy", 3)
		}
		if err == nil {
			defer unlock()
			st, err = loadState(o.path)
		}
		if err != nil {
			r.Next = "monitor --no-state --json"
			return fail("monitor_state_invalid", 4)
		}
	}
	reads := o.collect(ctx, st)
	if ctx.Err() != nil {
		return fail("interrupted", 4) // keep the previous state untouched
	}
	now := time.Now().UTC()
	r.At = now
	previous := st.clone()
	st.remember(reads)
	open, closed := st.merge(now, evaluate(o, reads, previous, now), reads)
	r.Data = report(reads, open, closed, !o.noState)
	exit := r.conclude()
	if !o.noState && saveState(o.path, st) != nil {
		return fail("monitor_state_unsaved", 4)
	}
	return r.write(o, out, errOut, exit)
}

// conclude gives an incomplete run precedence: the alerts found are real, but
// their absence elsewhere is not known.
func (r *Result) conclude() int {
	r.Status = "ok"
	exit := 0
	for _, a := range r.Data.Alerts {
		if a.Severity == Info {
			continue
		}
		r.Status, exit = "alert", 3
		if !slices.ContainsFunc(r.Reasons, func(x reason) bool { return x.Code == a.Code && x.Machine == a.Subject.Name }) {
			r.Reasons = append(r.Reasons, reason{a.Subject.Name, a.Code})
		}
		if r.Next == "" {
			r.Next = strings.Join(a.Action.Argv[1:], " ")
		}
	}
	if !r.Data.Complete {
		r.Status, exit = "incomplete", 5
	}
	return exit
}

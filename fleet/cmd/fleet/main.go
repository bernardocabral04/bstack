package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"slices"
	"strings"
	"time"

	"fleet/executor"
	"fleet/internal/control"
	"fleet/internal/fleet"
	"fleet/internal/legacy"
	"fleet/monitoring"
)

const usage = `fleet list
fleet version [--json] | fleet --version [--json]
fleet inspect MÁQUINA
fleet route TAREFA [--urgent] [--pool NOME] [--prefer MÁQUINA]
fleet pool list | pool status NOME [--json]
fleet run [--suite] [--runtime-seconds N] -- COMANDO [ARG...]
fleet run --machine NOME [--request-id ID] [--require-handshake] [--receiver-sha256 HEX [--expect-head REV] [--drain-output]] [--wait-ready SEGUNDOS] [--home] [--dry-run] -- COMANDO [ARG...]
  --receiver-sha256 exige um destino remoto, --request-id e --require-handshake.
  Para um projeto indica também --expect-head com a revisão Git completa. Para trabalho independente usa --home.
  --drain-output exige --receiver-sha256. Só para tarefas finitas que podem continuar se a ligação fechar a saída.
  O recetor descarta os dados do canal fechado. O recibo contém o estado e o código, sem cópia da saída.
fleet run --pool NOME [--prefer MÁQUINA] [--request-id ID] [--require-handshake] [--receiver-sha256 MÁQUINA=HEX ...] [--expect-head REV] [--drain-output] [--wait-ready SEGUNDOS] [--home] [--dry-run] -- COMANDO [ARG...]
  Para verificar um grupo próprio, repete --receiver-sha256 MÁQUINA=HEX por destino remoto aprovado.
  Apenas os membros indicados podem receber o pedido. A escolha pode mudar entre o plano e a execução.
  --require-handshake exige --request-id e confirmação na ligação de entrega para destinos remotos.
  Com --dry-run, confirma também a leitura de recibos e testa a ligação sem enviar o comando.
fleet pool receipt ID [--wait SEGUNDOS] [--json]
` + patchUsage + `
` + cloudCheckUsage + `
fleet run --pool cloud --enqueue --request-id ID [--wait SEGUNDOS] [--dry-run] -- git-roundtrip-v1
fleet run --pool cloud [--reuse-only] [--request-id ID] [--wait SEGUNDOS] [--simulate] [--dry-run] -- COMANDO [ARG...]
fleet run --pool cloud --request-id ID [--wait SEGUNDOS] [--dry-run] -- git-revision-v1 PROJETO REVISÃO
  Só lê a revisão aprovada em cloudPool.revisionCheck, no terminal Ardia. Não executa ficheiros da revisão.
fleet run --pool cloud --diagnostic FORNECEDOR --request-id rc68-FORNECEDOR|rc69-FORNECEDOR|rc70-openai|rc71-openai|rc71-resume-openai|rc72-openai|rc72-resume-openai|rc73-a-openai|rc73-b-openai --sha256 HEX --json
  OpenAI: (--dry-run | --included-only --confirm DIGEST) -- git-roundtrip-v1 https://HOST
  Anthropic: --included-only -- identity-v1 TRIGGER (token pelo stdin)
  Consulta nos dois fornecedores: --verify-only

Tarefas: normal, tests, build, audit, long, scheduled, desktop, ios
Opções: --json, --snapshot FICHEIRO, --help

fleet providers | profile show PERFIL [--file fleet.yaml]
fleet create anthropic|openai|auto [--name NOME] [--profile PERFIL]
fleet adapter digest CAMINHO_ABSOLUTO
fleet discover local|ssh [UTILIZADOR@HOST] --name NOME
fleet add local|ssh [UTILIZADOR@HOST] --name NOME
fleet apply NOME --profile PERFIL
fleet status | list --managed | inspect NOME --managed | doctor
fleet doctor cloud [--file fleet.yaml] [--profile PERFIL] [--json]
` + providerUsage + `
fleet verify NOME --generation N
fleet health|wake|drain NOME
fleet recover NOME [--generation N] (geração obrigatória na OpenAI real)
fleet inference start|status|watch|takeover|reconcile|resume|confirm NOME --generation N --json < pedido.json
fleet remove|destroy NOME --generation N
fleet mesh status|reconcile|verify
fleet mesh ready [--expect N] [--json]
fleet operation get|resume|cancel ID
fleet operation releases [--json]
fleet operation release-audit --json
  Só lê a libertação e a cobrança registadas por geração. O código 0 não autoriza produção.
fleet operation record-evidence --stdin [--confirm RESUMO] [--json]
fleet operation reconcile-release --confirm REF [--json]
fleet operation confirm-release ID --generation N --external-id ID
fleet inventory init FICHEIRO | status|import|verify|activate|rollback|export|backups|restore
fleet warm status|reconcile [--simulate] [--json]
fleet monitor [--json] [--simulate] [--state CAMINHO | --no-state] [--mesh] [--pool NOME]...
fleet monitor rollback [--capture before|first | --apply --expect SHA256] --json
` + continuityUsage + `
fleet continuity reserve < pedido.json
fleet checkpoint save|verify|restore|release --file CAMINHO
fleet replica seed|rebuild|sync|status|health
fleet daemon start|watch [--once] | daemon status
  watch com protection repõe a reserva antes de retomar a fila
fleet daemon start|watch|status --diagnostic rc69|rc70|rc71|rc72|rc73 [--once] (gestor isolado dos diagnósticos)
fleet run --on PERFIL [--name NOME] [--wait SEGUNDOS] --request-id ID -- COMANDO [ARG...]
fleet thread --on PERFIL [--name NOME] [--wait SEGUNDOS] --request-id ID (--stdin | -- PEDIDO)
  --provision auto|anthropic [--file fleet.yaml] cria um destino dedicado
fleet job status|logs|reconcile|cancel-queued|cancel-turn|collect|discard ID
fleet job revoke-project ID --receipt HEX
fleet job discard ID --loss-sha256 RESUMO (só para perda ou revogação comprovada)
fleet transport send|status|revoke|recover|watch|list (envio único com reserva, ver docs/transport.md)
fleet provision preflight | run|status|close RUN | job status|logs ID (exige a instalação fixada em RC34_WIRED_POLICY)
fleet sync | collect | finish | gc (executor nativo com inventário ativo)

Usa --dry-run para planear e --simulate para testar com estado separado.
Mutações em automação exigem --request-id ID. --enqueue aguarda pelo coordenador.`

type options struct {
	command, arg, snapshot, pool, prefer string
	json, urgent, help                   bool
}

func parse(args []string) (options, bool) {
	o := options{json: slices.Contains(args, "--json")}
	nargs := len(args)
	var pos []string
	for len(args) > 0 {
		a := args[0]
		args = args[1:]
		switch a {
		case "--json":
		case "--version":
			if len(pos) != 0 {
				return o, false
			}
			pos = append(pos, "version")
		case "--urgent":
			o.urgent = true
		case "--help", "-h":
			o.help = true
		case "--pool", "--prefer":
			field := &o.pool
			if a == "--prefer" {
				field = &o.prefer
			}
			if len(args) == 0 || *field != "" || args[0] == "" || strings.HasPrefix(args[0], "-") {
				return o, false
			}
			*field, args = args[0], args[1:]
		case "--snapshot":
			if len(args) == 0 || o.snapshot != "" || args[0] == "" || strings.HasPrefix(args[0], "-") {
				return o, false
			}
			o.snapshot, args = args[0], args[1:]
		default:
			if strings.HasPrefix(a, "-") {
				return o, false
			}
			pos = append(pos, a)
		}
	}
	if o.help {
		return o, true
	}
	if len(pos) == 0 || len(pos) > 2 {
		return o, false
	}
	o.command = pos[0]
	if len(pos) == 2 {
		o.arg = pos[1]
	}
	if (o.pool != "" || o.prefer != "") && (o.command != "route" || o.snapshot != "") {
		return o, false
	}
	if o.urgent && o.command != "route" {
		return o, false
	}
	switch o.command {
	case "version":
		return o, len(pos) == 1 && o.snapshot == "" && nargs <= 2
	case "list":
		return o, len(pos) == 1
	case "inspect":
		return o, o.arg != ""
	case "route":
		_, ok := fleet.PlanRoute(o.arg, "", o.urgent)
		return o, ok
	}
	return o, false
}

// Applies to the entire local cloud diagnosis, including the selected provider
// and reusable slots. A pinned adapter can still be a laboratory fixture.
type capacityEvidence struct {
	Basis            string `json:"basis"`
	ProviderVerified bool   `json:"providerVerified"`
}

type result struct {
	Version       int                   `json:"version"`
	Command       string                `json:"command"`
	Source        string                `json:"source"`
	Status        string                `json:"status"`
	At            time.Time             `json:"observedAt"`
	Data          any                   `json:"data"`
	Reasons       []fleet.Reason        `json:"reasons"`
	Next          string                `json:"nextAction,omitempty"`
	RefusalDetail string                `json:"refusalDetail,omitempty"`
	ProbeIssue    executor.ProbeIssue   `json:"probeIssue,omitempty"`
	ProbeTimeout  executor.ProbeTimeout `json:"probeTimeout,omitempty"`
	Capacity      *capacityEvidence     `json:"capacityEvidence,omitempty"`
}

type inspection struct {
	Spec fleet.Machine `json:"spec"`
	fleet.Observation
	Age int64 `json:"ageSeconds"`
}

type route struct {
	Pool    string             `json:"pool,omitempty"`
	Reports []fleet.PoolReport `json:"reports,omitempty"`
	fleet.Plan
	fleet.Decision
}

func (r *result) fail(code, machine string, exit int) int {
	r.Status = "error"
	r.Reasons = []fleet.Reason{{Machine: machine, Code: code}}
	return exit
}

func query(o options, r *result) int {
	var s fleet.Snapshot
	var err error
	var home string
	if o.snapshot != "" {
		r.Source = "snapshot"
		s, err = fleet.Replay(o.snapshot)
	} else {
		home, err = os.UserHomeDir()
		if err == nil {
			s.Inventory, r.Source, err = fleet.LiveWithSource(home)
		}
		s.Observations = make(map[string]fleet.Observation)
	}
	if err != nil {
		return r.fail("invalid_inventory", "", 4)
	}
	observe := func(name string) fleet.Observation {
		if _, ok := s.Machines[name]; ok && o.snapshot == "" {
			s.Observations[name] = s.Inventory.Inspect(home, name, r.Source)
		}
		return s.Observations[name]
	}
	switch o.command {
	case "list":
		r.Data = s.Inventory
	case "inspect":
		spec, ok := s.Machines[o.arg]
		if !ok {
			return r.fail("unknown_machine", o.arg, 2)
		}
		obs := observe(o.arg)
		now := time.Now().UTC()
		if !obs.At.IsZero() {
			r.At = obs.At
		}
		if code := s.Check(o.arg, obs, now); code != "" {
			r.ProbeIssue = obs.ProbeIssue()
			r.ProbeTimeout = obs.ProbeTimeout()
			if code == "stale_observation" {
				r.Next = "refresh"
			}
			return r.fail(code, o.arg, 3)
		}
		r.Data = inspection{spec, obs, int64(now.Sub(obs.At).Seconds())}
	case "route":
		if s.Local == "" {
			return r.fail("unknown_origin", "", 3)
		}
		if o.snapshot == "" && (o.pool != "" || o.prefer != "" || o.arg != "normal" && o.arg != "desktop" && o.arg != "ios") {
			if handled, code := poolRoute(home, s, o, r); handled {
				return code
			}
		}
		p := s.Inventory.Plan(o.arg, o.urgent)
		if p.Task != "normal" {
			first := observe(p.Preferred)
			if p.Fallback != "" && (len(first.Blockers) > 0 || s.Check(p.Preferred, first, time.Now()) != "") {
				observe(p.Fallback)
			}
		}
		d := s.Decide(p, time.Now())
		observed := p.Preferred
		if d.Target != nil {
			observed = *d.Target
		}
		if at := s.Observations[observed].At; p.Task != "normal" && !at.IsZero() {
			r.At = at
		}
		r.Data = route{Plan: p, Decision: d}
		r.Reasons = d.Reasons
		if d.Action == "wait" {
			r.Status = "wait"
			r.Next = "refresh"
		}
	}
	return 0
}

func run(args []string, out, errOut io.Writer) int {
	if len(args) > 0 && args[0] == "patch" {
		return patchCommand(args[1:], os.Stdin, out)
	}
	if len(args) > 0 && args[0] == "cloud-check" {
		return cloudCheck(args[1:], out, errOut)
	}
	if len(args) > 0 && args[0] == "cloud" {
		return cloudMachines(args[1:], out, errOut)
	}
	// A live diagnostic is opt-in. Never open the state, select a driver
	// from a policy or start the manager for this operation.
	if len(args) >= 2 && args[0] == "doctor" && args[1] == "provider" {
		return providerDoctor(args, out, errOut)
	}
	if len(args) == 1 && args[0] == "worker" {
		return legacy.Worker(os.Stdin, out, errOut)
	}
	if len(args) > 0 && args[0] == "ssh-entry" {
		return sshEntry(args, os.Stdin, out, errOut)
	}
	if len(args) == 1 && args[0] == "replica-io" {
		if control.ReplicaIO(os.Stdin, out) != nil {
			return 5
		}
		return 0
	}
	if len(args) == 1 && args[0] == "manager-io" {
		if control.ManagerIO(os.Stdin, out) != nil {
			return 5
		}
		return 0
	}
	if len(args) == 3 && args[0] == "journal-io" {
		if control.JournalIO(args[1], args[2], os.Stdin, out) != nil {
			return 5
		}
		return 0
	}
	if len(args) > 0 && args[0] == "monitor" {
		return monitoring.Run(args[1:], out, errOut)
	}
	if len(args) == 2 && args[0] == "continuity" && args[1] == "reserve" {
		if err := control.ReserveMigration(os.Stdin, out); err != nil {
			switch err {
			case control.ErrBusy, control.ErrConflict, control.ErrMissing, control.ErrInput, control.ErrPolicy:
				reason := err.Error()
				if err == control.ErrBusy {
					reason = "reservation_active"
				}
				if json.NewEncoder(out).Encode(map[string]string{"error": reason}) == nil {
					return 3
				}
			}
			return 5
		}
		return 0
	}
	if len(args) > 0 && args[0] == "continuity" {
		return continuityCommand(args[1:], out, errOut)
	}
	if len(args) > 0 && args[0] == "provision" {
		return provisionCommand(args[1:], out, errOut)
	}
	if len(args) > 0 && args[0] == "transport" {
		return transportCommand(args[1:], out, errOut)
	}
	if len(args) > 0 && args[0] == "inventory" {
		return fleet.InventoryCommand(args[1:], out, errOut)
	}
	opts, _, _ := splitCommand(args)
	if len(opts) > 0 && opts[0] == "run" && (slices.Contains(opts, "--help") || slices.Contains(opts, "-h")) {
		show := false
		for _, line := range strings.Split(usage, "\n") {
			show = strings.HasPrefix(line, "fleet run ") || strings.HasPrefix(line, "fleet pool receipt ") || show && strings.HasPrefix(line, "  ")
			if show {
				fmt.Fprintln(out, line)
			}
		}
		return 0
	}
	// Older clients can execute a program named "status" on their run
	// path. Keep the read-only protocol entirely outside that namespace.
	if len(opts) > 1 && opts[0] == "run" && opts[1] == "status" {
		fmt.Fprintln(errOut, "Usa fleet pool receipt ID --json na origem. Para executar um programa local indica -- antes do nome.")
		return 2
	}
	if len(opts) > 1 && opts[0] == "run" && (slices.Contains(opts, "--receiver-sha256") || slices.Contains(opts, "--expect-head") ||
		slices.Contains(opts, "--drain-output")) {
		pool := slices.Index(opts, "--pool")
		if !slices.Contains(opts, "--machine") && (pool < 0 || pool+1 >= len(opts) || opts[pool+1] == "cloud" ||
			slices.Contains(opts, "--diagnostic") || slices.Contains(opts, "--on")) {
			fmt.Fprintln(errOut, "A verificação do recetor exige --machine remota ou --pool de máquinas próprias.")
			return 2
		}
	}
	if len(opts) > 0 && (opts[0] == "pool" || opts[0] == "pool-exec" || opts[0] == "pool-admit" || opts[0] == "pool-receipt" || opts[0] == "pool-record-check" ||
		opts[0] == "run" && (slices.Contains(opts, "--pool") || slices.Contains(opts, "--machine"))) {
		return machinePoolCommand(args, os.Stdin, out, errOut)
	}
	if len(opts) > 0 && (opts[0] == "thread" || opts[0] == "job" || opts[0] == "run" && slices.Contains(opts, "--on")) {
		if slices.Contains(opts, "--help") || slices.Contains(opts, "-h") {
			fmt.Fprintln(out, usage)
			return 0
		}
		return controlRun(args, out, errOut)
	}
	if len(args) > 0 && legacy.Handles(args[0]) && !(args[0] == "run" && (len(args) == 1 || args[1] == "--json")) {
		return legacy.Run(args, os.Stdin, out, errOut)
	}
	// Even malformed version probes must not open the coordinator's policy or state.
	if len(args) > 0 && !versionRequest(args) && !slices.Contains(args, "--help") && !slices.Contains(args, "-h") {
		if slices.Contains(args, "--managed") || slices.Contains(args, "--simulate") || slices.Contains([]string{"warm", "checkpoint", "replica", "inference", "providers", "adapter", "discover", "profile", "create", "add", "apply", "status", "doctor", "health", "verify", "recover", "wake", "drain", "remove", "destroy", "mesh", "operation", "daemon"}, args[0]) {
			return controlRun(args, out, errOut)
		}
	}
	o, ok := parse(args)
	r := result{Version: 1, Command: o.command, Source: "fleet", Status: "ok", At: time.Now().UTC(), Reasons: []fleet.Reason{}}
	var code int
	switch {
	case !ok:
		code = r.fail("invalid_arguments", "", 2)
	case o.help:
		r.Command = "help"
		r.Data = usage
	case o.command == "version":
		code = queryVersion(&r)
	default:
		code = query(o, &r)
	}
	if o.json {
		if err := json.NewEncoder(out).Encode(r); err != nil {
			return 4
		}
	} else if code == 5 && o.command == "version" {
		fmt.Fprintf(errOut, "Não foi possível confirmar a versão local do Fleet (%s).\n", describe(r.Reasons))
	} else if code != 0 {
		fmt.Fprintln(errOut, describe(r.Reasons))
		if r.ProbeIssue != "" {
			fmt.Fprintln(errOut, probeHint(r.ProbeIssue))
		}
		if code == 2 {
			fmt.Fprintln(errOut, usage)
		}
	} else if info, ok := r.Data.(versionInfo); ok {
		fmt.Fprintln(out, info)
	} else {
		render(out, r)
	}
	return code
}

func main() { os.Exit(run(os.Args[1:], os.Stdout, os.Stderr)) }

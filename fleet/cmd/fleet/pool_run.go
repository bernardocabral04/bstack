package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"os/signal"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"

	"fleet/executor"
	"fleet/internal/fleet"
	"fleet/internal/jsoncheck"
)

// Prefer the existing wire format when possible, including during a rolling
// upgrade. The pool is only a membership proof, never a choice of destination.
func membership(c fleet.MachinePools, target string) string {
	for _, name := range slices.Sorted(maps.Keys(c.Pools)) {
		if name != target && slices.Contains(c.Pools[name].Members, target) {
			return name
		}
	}
	if slices.Contains(c.Pools[target].Members, target) {
		return target
	}
	return ""
}

// With --machine the destination is explicit. With --pool pin each permitted
// remote separately. Never infer approval from a probe, a platform or a peer.
func receiverPins(values []string, machine, local string, pool fleet.MachinePool) map[string]string {
	if machine != "" {
		if len(values) != 1 || machine == local || !executor.ValidReceiverDigest(values[0]) {
			return nil
		}
		return map[string]string{machine: values[0]}
	}
	pins := make(map[string]string, len(values))
	for _, spec := range values {
		name, digest, ok := strings.Cut(spec, "=")
		if !ok || name == local || !slices.Contains(pool.Members, name) || pins[name] != "" || !executor.ValidReceiverDigest(digest) {
			return nil
		}
		pins[name] = digest
	}
	return pins
}

// This describes only the current invocation. A lost negotiation says nothing
// about earlier requests with this ID. Never forward the SSH client's stderr.
func poolPreflightHint(blocker string, admissionErr error) string {
	if (blocker == "handshake_unconfirmed" || blocker == "receiver_unconfirmed") &&
		errors.Is(admissionErr, executor.ErrPoolReceiptTransport) {
		return "SSH terminou com código 255 sem resposta à negociação (ssh_255_no_reply). Conserva o ID."
	}
	switch blocker {
	case "receiver_unconfirmed", "receiver_mismatch":
		return "O recetor não confirmou a instalação ou a revisão aprovada."
	case "handshake_unconfirmed":
		return "O destino não confirmou a ligação de entrega."
	case "receipt_reserved":
		return "O destino já registou este ID. Confirma o pedido original e não repitas o envio."
	case "request_reserved":
		return "ID reservado nesta origem. Confirma a disponibilidade do recibo e não repitas o envio."
	case "sender_record_unconfirmed":
		return "Não foi possível confirmar a disponibilidade do recibo. Verifica o registo da origem e conserva o ID."
	case "route_changed":
		return "Confirma o inventário e a configuração originais do grupo."
	default:
		return "Não foi possível confirmar a disponibilidade do recibo no destino."
	}
}

// This last check runs after reservePoolSend for tracked requests. A refusal
// here sends no body but must never be treated as permission to reuse the ID.
func poolDispatchGuard(ctx context.Context, home string, inv fleet.Inventory, pools fleet.MachinePools, id string) error {
	err := waitGuard(ctx, home, inv, pools)
	if err != nil && id != "" {
		return fmt.Errorf("%w ID reservado nesta origem (request_reserved). Consulta fleet pool receipt %s --json. Não repitas o envio.", err, id)
	}
	return err
}

func submitPoolRun(home string, s fleet.Snapshot, c fleet.MachinePools, opts, argv []string, in io.Reader, out, errOut io.Writer) int {
	var name, prefer, machine, id, revision string
	var receivers []string
	var wait time.Duration
	var dry, atHome, requireHandshake, drainOutput bool
	for i := 0; i < len(opts); i++ {
		switch opts[i] {
		case "--receiver-sha256":
			i++
			if i >= len(opts) {
				return 2
			}
			receivers = append(receivers, opts[i])
		case "--pool", "--prefer", "--machine", "--request-id", "--expect-head":
			f := &name
			if opts[i] == "--prefer" {
				f = &prefer
			} else if opts[i] == "--machine" {
				f = &machine
			} else if opts[i] == "--request-id" {
				f = &id
			} else if opts[i] == "--expect-head" {
				f = &revision
			}
			i++
			if i >= len(opts) || *f != "" || opts[i] == "" || strings.HasPrefix(opts[i], "-") {
				return 2
			}
			*f = opts[i]
		case "--wait-ready":
			i++
			if wait != 0 || i >= len(opts) {
				return 2
			}
			n, err := strconv.ParseUint(opts[i], 10, 32)
			if err != nil || n == 0 || n > 86400 {
				fmt.Fprintln(errOut, "Indica entre 1 e 86400 segundos para --wait-ready.")
				return 2
			}
			wait = time.Duration(n) * time.Second
		case "--home":
			atHome = true
		case "--require-handshake":
			if requireHandshake {
				return 2
			}
			requireHandshake = true
		case "--drain-output":
			if drainOutput {
				return 2
			}
			drainOutput = true
		case "--dry-run":
			dry = true
		default:
			fmt.Fprintln(errOut, "Opção inválida para run --pool ou --machine.")
			return 2
		}
	}
	for _, a := range argv {
		if !utf8.ValidString(a) {
			return 2
		}
	}
	if machine != "" {
		if _, ok := s.Machines[machine]; !ok || name != "" || prefer != "" {
			fmt.Fprintln(errOut, "Indica uma máquina do inventário sem --pool ou --prefer.")
			return 2
		}
		name = membership(c, machine)
	} else {
		p, ok := c.Pools[name]
		if !ok || name == "cloud" && wait > 0 || prefer != "" && !slices.Contains(p.Members, prefer) {
			fmt.Fprintln(errOut, "Pool ou membro desconhecido.")
			return 2
		}
	}
	if requireHandshake && id == "" {
		fmt.Fprintln(errOut, "A negociação de entrega exige --request-id.")
		return 2
	}
	verified := len(receivers) > 0
	var pins map[string]string
	if verified || revision != "" || drainOutput {
		pins = receiverPins(receivers, machine, s.Local, c.Pools[name])
		if !requireHandshake || len(pins) == 0 || prefer != "" && pins[prefer] == "" ||
			atHome && revision != "" || !atHome && !executor.ValidCheckoutHead(revision) {
			fmt.Fprintln(errOut, "Usa --request-id, --require-handshake e --receiver-sha256 HEX com --machine ou --receiver-sha256 NOME=HEX por membro remoto de --pool. Indica --home ou --expect-head com a revisão completa.")
			return 2
		}
	}
	if prefer == "" {
		prefer = s.Local
	}
	if id != "" {
		if !executor.ValidPoolRequestID(id) || name == "cloud" {
			fmt.Fprintln(errOut, "O ID da execução tem de ser válido e o destino uma máquina própria.")
			return 2
		}
		if _, err := readPoolSend(home, id); err == nil || !os.IsNotExist(err) {
			blocker := "request_reserved"
			if err != nil {
				blocker = "sender_record_unconfirmed"
			}
			fmt.Fprintf(errOut, "%s Consulta fleet pool receipt %s --json. Comando por enviar. %s\n", poolPreflightHint(blocker, nil), id, blocker)
			return 3
		}
	}
	ctx := context.Background()
	stop := func() {}
	if wait > 0 && (!dry || id != "") {
		signals, unsubscribe := signal.NotifyContext(ctx, os.Interrupt, syscall.SIGTERM)
		timed, cancel := context.WithTimeout(signals, wait)
		ctx = timed
		stop = func() { cancel(); unsubscribe() }
		defer stop()
	}
	requirements := runRequirements{dry: dry, receipt: id != "", requireHandshake: requireHandshake,
		pins: pins, drainOutput: drainOutput}
	report, code := chooseForRun(ctx, home, s, c, name, machine, prefer, requirements, errOut)
	if code != 0 {
		return code
	}
	if dry && (id == "" || report.Target == "") {
		if json.NewEncoder(out).Encode(report) != nil {
			return 4
		}
		return 0
	}
	if report.Target == "" {
		if machine != "" {
			fmt.Fprintln(errOut, "Máquina indisponível:", machine, strings.Join(report.Members[0].Blockers, ", "))
		} else {
			fmt.Fprintln(errOut, "Sem destino elegível. Consulta fleet pool status", name)
		}
		for _, member := range report.Members {
			if member.ProbeIssue != "" {
				fmt.Fprintln(errOut, member.Name, "·", probeHint(member.ProbeIssue))
			}
		}
		return 3
	}
	receiverSHA := pins[report.Target]
	if verified && (report.Target == s.Local || receiverSHA == "") {
		fmt.Fprintln(errOut, "Destino sem resumo aprovado. Comando por enviar.")
		return 3
	}
	req := executor.PoolRequest{RequestID: id, Direct: machine != "" && name == "", Pool: name, Source: s.Local,
		Target: report.Target, Environment: s.Machines[report.Target].Environment, Args: argv, Home: atHome, DrainOutput: drainOutput}
	e, err := poolExecutor(s)
	if err != nil {
		return 4
	}
	if req.Target != s.Local && !atHome {
		dir, err := os.Getwd()
		if err != nil {
			return 4
		}
		var checkout executor.PoolCheckout
		if verified {
			rel, err := filepath.Rel(home, dir)
			if err == nil {
				checkout, err = e.VerifiedPoolCheckout(ctx, rel)
			}
			if err != nil || checkout.Head != revision {
				fmt.Fprintln(errOut, "A cópia Git local não confirma a revisão aprovada. Comando por enviar.")
				return 3
			}
		} else {
			checkout, err = e.PoolCheckout(dir)
			if err != nil {
				fmt.Fprintln(errOut, err)
				return 3
			}
		}
		req.Checkout = &checkout
	}
	var admission *executor.PoolAdmission
	if id != "" {
		q := req.ReceiptQuery()
		if !q.Valid() {
			fmt.Fprintln(errOut, "Pedido incompatível com o protocolo de recibos.")
			return 2
		}
		protocol := s.Observations[req.Target].PoolAdmission
		// A forced command can admit reads but refuse delivery. A strict
		// plan checks both routes using the same query, never the work body.
		// Actual delivery still needs just the one live admission channel.
		handshake := req.Target != s.Local && (requireHandshake || !dry && protocol != 0)
		var receipt executor.PoolReceipt
		var blocker string
		if dry || !handshake {
			receipt, blocker = preflightReceipt(ctx, home, s, c, q, func() (executor.PoolReceipt, error) {
				return queryPoolReceipt(ctx, s, c, e, q)
			})
		}
		var admissionErr error
		if blocker == "" && handshake {
			receipt, blocker = preflightReceipt(ctx, home, s, c, q, func() (executor.PoolReceipt, error) {
				if protocol != 1 || !slices.Contains(c.RunFrom[q.Target], s.Local) || !validMembership(c, req) {
					return executor.PoolReceipt{}, os.ErrPermission
				}
				var r executor.PoolReceipt
				if verified {
					r, admission, admissionErr = e.OpenVerifiedPoolAdmission(ctx, req, receiverSHA)
				} else {
					r, admission, admissionErr = e.OpenPoolAdmission(ctx, q)
				}
				return r, admissionErr
			})
			if admission != nil {
				defer admission.Close()
			}
			if blocker == "receipt_unconfirmed" || blocker == "" && !admission.Pending() {
				blocker = "handshake_unconfirmed"
				if verified {
					blocker = "receiver_unconfirmed"
					if errors.Is(admissionErr, executor.ErrPoolReceiverMismatch) {
						blocker = "receiver_mismatch"
					}
				}
			}
		}
		if blocker != "" {
			fmt.Fprintln(errOut, poolPreflightHint(blocker, admissionErr), "Comando por enviar.", blocker)
			if dry {
				for i := range report.Members {
					member := &report.Members[i]
					if member.Name == report.Target {
						member.Blockers = append(member.Blockers, blocker)
					}
				}
				report.Target = ""
				if json.NewEncoder(out).Encode(report) != nil {
					return 4
				}
			}
			return 3
		}
		if dry {
			plan := struct {
				fleet.PoolReport
				Receipt          executor.PoolReceipt   `json:"receipt"`
				PoolAdmission    int                    `json:"poolAdmission,omitempty"`
				HandshakeChecked bool                   `json:"handshakeChecked,omitempty"`
				Receiver         *executor.PoolReceiver `json:"receiver,omitempty"`
			}{report, receipt, protocol, handshake, admission.Receiver()}
			if json.NewEncoder(out).Encode(plan) != nil {
				return 4
			}
			return 0
		}
		// Pin the route around the exclusive sender reservation even when no
		// capacity wait was requested. No dispatch follows a failed write.
		if ctx.Done() == nil {
			var cancel context.CancelFunc
			ctx, cancel = context.WithCancel(ctx)
			defer cancel()
		}
		if err := waitGuard(ctx, home, s.Inventory, c); err != nil {
			fmt.Fprintln(errOut, err)
			return 3
		}
		unlock, err := executor.LockPoolActivity(home)
		if err != nil {
			fmt.Fprintln(errOut, "Não foi possível confirmar a versão ativa ou proteger o envio durante a instalação. Comando por enviar.")
			return 3
		}
		defer unlock()
		if handshake && !admission.Pending() {
			fmt.Fprintln(errOut, "A ligação ao recetor terminou antes da reserva. Comando por enviar. handshake_unconfirmed")
			return 3
		}
		if err := reservePoolSend(home, s.Inventory, q); err != nil {
			fmt.Fprintf(errOut, "Não foi possível reservar o ID. Consulta fleet pool receipt %s --json. Comando por enviar.\n", id)
			if os.IsExist(err) {
				return 3
			}
			return 4
		}
	}
	if err := poolDispatchGuard(ctx, home, s.Inventory, c, id); err != nil {
		fmt.Fprintln(errOut, err)
		return 3
	}
	stop()
	if req.Target == s.Local {
		return e.RunInPool(req, in, out, errOut)
	}
	if machine != "" {
		fmt.Fprintln(errOut, "Fleet · machine →", req.Target)
	} else {
		fmt.Fprintln(errOut, "Fleet ·", name, "→", req.Target)
	}
	var exit int
	if admission != nil {
		exit = admission.Dispatch(req, out, errOut)
	} else {
		exit = e.DispatchPool(req, out, errOut)
	}
	if id != "" && exit == 255 {
		fmt.Fprintf(errOut, "Consulta fleet pool receipt %s --json. Não repitas o envio.\n", id)
	}
	return exit
}

func receivePoolRun(home string, s fleet.Snapshot, c fleet.MachinePools, in io.Reader, out, errOut io.Writer) int {
	var req executor.PoolRequest
	b, err := io.ReadAll(io.LimitReader(in, executor.PoolRequestLimit+1))
	if err != nil || len(b) > executor.PoolRequestLimit || !jsoncheck.Unique(b) {
		return 2
	}
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if d.Decode(&req) != nil || d.Decode(new(any)) != io.EOF || req.Source == s.Local || req.Target != s.Local ||
		req.Environment != s.Machines[s.Local].Environment || !slices.Contains(c.RunFrom[s.Local], req.Source) ||
		!validMembership(c, req) {
		fmt.Fprintln(errOut, "Destino ou origem fora da configuração do pool.")
		return 3
	}
	e, err := poolExecutor(s)
	if err != nil {
		return 4
	}
	return e.RunInPool(req, nil, out, errOut)
}

// An explicitly ungrouped request must be ungrouped on both ends. An omitted
// or misspelled pool in a normal request still fails closed.
func validMembership(c fleet.MachinePools, req executor.PoolRequest) bool {
	if req.Direct {
		return req.Pool == "" && membership(c, req.Target) == ""
	}
	return slices.Contains(c.Pools[req.Pool].Members, req.Target)
}

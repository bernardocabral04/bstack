package executor

import (
	"bytes"
	"crypto/rand"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"fleet/internal/jsoncheck"
)

func (e *Executor) closePoolRun(claim PoolReceipt, state string, code int, errOut io.Writer) int {
	if state == "uncertain" || e.finishPoolReceipt(claim, state, code) != nil {
		fmt.Fprintln(errOut, errPoolReceipt)
		return 4
	}
	return code
}

func (e *Executor) runWithReceipt(req PoolRequest, in io.Reader, out, errOut io.Writer) int {
	q := req.ReceiptQuery()
	if !e.receiptTarget(q) {
		return 2
	}
	stop := protectPoolReceipt(req.Source != e.inv.Local)
	defer stop()
	if req.DrainOutput {
		out, errOut = drainPoolOutput(out, errOut)
	}
	release, err := LockPoolActivity(e.home)
	if err != nil {
		fmt.Fprintln(errOut, err)
		return 3
	}
	defer release()
	claim, err := e.reservePoolReceipt(q)
	if err != nil {
		if os.IsExist(err) {
			fmt.Fprintln(errOut, "O ID do pedido já foi reservado nesta máquina. Comando por executar nesta tentativa.")
			return 3
		}
		fmt.Fprintln(errOut, errPoolReceipt)
		return 4
	}
	refuse := func(reason string) int {
		code := e.closePoolRun(claim, "refused", 1, errOut)
		fmt.Fprintln(errOut, reason)
		return code
	}
	dir, code := e.poolDirectory(req, errOut)
	if code != 0 {
		return e.closePoolRun(claim, "refused", code, errOut)
	}
	status, err := e.Probe()
	if err != nil {
		return refuse("Não foi possível confirmar os recursos desta máquina.")
	}
	if len(status.Blockers) > 0 {
		return refuse("Aguarda por recursos: " + strings.Join(status.Blockers, ", "))
	}
	if e.heavy() {
		return e.launchHeavyReceipt(req, claim, dir, in, out, errOut)
	}
	for i := range e.inv.Machines[e.inv.Local].Limits.Jobs {
		f, err := e.slot(i, true)
		if errors.Is(err, errBusy) {
			continue
		}
		if err != nil {
			return refuse("Não foi possível reservar a vaga.")
		}
		defer f.Close()
		defer unlock(f)
		return e.executeWithReceipt(req, claim, dir, f, in, out, errOut)
	}
	return refuse("Sem slots disponíveis.")
}

func (e *Executor) executeWithReceipt(req PoolRequest, claim PoolReceipt, dir string, slot *os.File, in io.Reader, out, errOut io.Writer) int {
	args := req.Args
	if e.heavy() {
		args = heavyPoolArgs(dir, args)
	}
	cmd := exec.Command(args[0], args[1:]...)
	cmd.Dir, cmd.Env = dir, e.poolEnv(dir)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = in, out, errOut
	if slot != nil {
		cmd.ExtraFiles = []*os.File{slot}
	}
	code, state := supervisePoolChild(cmd, nil, io.Discard)
	result := e.closePoolRun(claim, state, code, errOut)
	if state == "refused" {
		fmt.Fprintln(errOut, "Não foi possível iniciar o programa do pedido.")
	}
	return result
}

// The heavy command is constant apart from the Fleet executable path. The
// command and the one-use launch ticket travel only through the inherited pipe.
const receiptShell = `export FLEET_EXECUTOR=native
exec "$1" run --inside-receipt`

type poolLaunch struct {
	Key            string      `json:"key"`
	Ticket         string      `json:"ticket"`
	Request        PoolRequest `json:"request"`
	VerifyCheckout bool        `json:"verifyCheckout,omitempty"`
}

func (e *Executor) poolTicketPath(q PoolReceiptQuery, ticket string) (string, error) {
	dir, err := e.receiptDir(q.RequestID, false)
	if err != nil || !poolIntent.MatchString(ticket) {
		return "", errPoolReceipt
	}
	hash := sha256.Sum256([]byte(q.IntentSHA256 + "-" + ticket))
	return filepath.Join(dir, fmt.Sprintf("permit-%x", hash)), nil
}

func (e *Executor) launchHeavyReceipt(req PoolRequest, claim PoolReceipt, dir string, in io.Reader, out, errOut io.Writer) int {
	refuse := func() int {
		code := e.closePoolRun(claim, "refused", 1, errOut)
		fmt.Fprintln(errOut, "Não foi possível iniciar o lançador do pedido.")
		return code
	}
	client, err := os.Executable()
	if err != nil {
		return refuse()
	}
	var random [32]byte
	if _, err := rand.Read(random[:]); err != nil {
		return refuse()
	}
	ticket := fmt.Sprintf("%x", random)
	permit, err := e.poolTicketPath(claim.PoolReceiptQuery, ticket)
	if err != nil || os.Mkdir(permit, 0700) != nil {
		return refuse()
	}
	defer os.Remove(permit)
	reader, writer, err := os.Pipe()
	if err != nil {
		return refuse()
	}
	defer reader.Close()
	defer writer.Close()
	heavy := filepath.Join(e.home, ".local", "bin", "heavy")
	cmd := exec.Command(heavy, "-L", "--", "/bin/sh", "-c", receiptShell, "fleet-receipt", strings.ReplaceAll(client, "$", "$$"))
	cmd.Dir, cmd.Env = dir, e.poolEnv(dir)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = in, out, errOut
	cmd.ExtraFiles = []*os.File{reader}
	handoff := func(pid int) {
		reader.Close()
		key, err := e.queueKey(pid)
		if err == nil && writer.SetWriteDeadline(time.Now().Add(20*time.Second)) == nil {
			_ = json.NewEncoder(writer).Encode(poolLaunch{Key: key, Ticket: ticket, Request: req, VerifyCheckout: req.verifyCheckout})
		}
		writer.Close()
	}
	_, state := supervisePoolChild(cmd, handoff, io.Discard)
	if state == "refused" {
		return refuse()
	}
	// A successful launcher is not proof of a successful executable. Only
	// the supervisor inside the verified systemd scope may certify the exit.
	r, err := e.ReadPoolReceipt(claim.PoolReceiptQuery)
	if err != nil || !r.ReservedAt.Equal(claim.ReservedAt) || (r.State != "completed" && r.State != "refused") {
		fmt.Fprintln(errOut, errPoolReceipt)
		return 5
	}
	return *r.ExitCode
}

func (e *Executor) insidePoolReceipt(in io.Reader, out, errOut io.Writer) int {
	// Refuse a standalone invocation with no inherited Linux pipe before
	// wrapping any descriptor that could belong to the Go runtime.
	st, err := os.Stat("/proc/self/fd/3")
	if err != nil || st.Mode()&os.ModeNamedPipe == 0 {
		return 3
	}
	f := os.NewFile(3, "request")
	if f == nil {
		return 3
	}
	data, err := io.ReadAll(io.LimitReader(f, PoolRequestLimit+2049))
	f.Close()
	if err != nil {
		return 3
	}
	return e.receivePoolLaunch(data, in, out, errOut)
}

func (e *Executor) receivePoolLaunch(data []byte, in io.Reader, out, errOut io.Writer) int {
	var launch poolLaunch
	d := json.NewDecoder(bytes.NewReader(data))
	d.DisallowUnknownFields()
	if len(data) > PoolRequestLimit+2048 || !jsoncheck.Unique(data) || d.Decode(&launch) != nil || d.Decode(new(any)) != io.EOF {
		return 3
	}
	req := launch.Request
	req.verifyCheckout = launch.VerifyCheckout
	if req.DrainOutput && (req.Source == e.inv.Local || req.Home == req.verifyCheckout || req.Home != (req.Checkout == nil)) {
		return 3
	}
	stop := protectPoolReceipt(req.Source != e.inv.Local)
	defer stop()
	if req.DrainOutput {
		out, errOut = drainPoolOutput(out, errOut)
	}
	release, err := LockPoolActivity(e.home)
	if err != nil {
		fmt.Fprintln(errOut, err)
		return 3
	}
	defer release()
	claim, err := e.ReadPoolReceipt(req.ReceiptQuery())
	if err != nil || claim.State != "uncertain" || len(req.Args) == 0 || req.Args[0] == "" {
		return 3
	}
	permit, err := e.poolTicketPath(claim.PoolReceiptQuery, launch.Ticket)
	if err != nil || e.checkQueued(launch.Key, io.Discard) != nil {
		return 3
	}
	// Consume the ticket once, before any command launch. If the machine
	// restarts, a claim without a terminal receipt can never be reused.
	if os.Remove(permit) != nil || syncPoolDir(filepath.Dir(permit)) != nil {
		return 3
	}
	dir, code := e.poolDirectory(req, errOut)
	if code != 0 {
		return e.closePoolRun(claim, "refused", code, errOut)
	}
	return e.executeWithReceipt(req, claim, dir, nil, in, out, errOut)
}

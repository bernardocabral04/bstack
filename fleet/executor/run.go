package executor

import (
	"errors"
	"fmt"
	"io"
	"io/fs"
	"math"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// Status is the resource reading returned by the worker `status` operation.
type Status struct {
	Machine      string   `json:"machine"`
	Host         string   `json:"host"`
	Cores        int      `json:"cores"`
	Load         float64  `json:"load"`
	RAMGiB       float64  `json:"ram_gib"`
	AvailableGiB float64  `json:"available_gib"`
	DiskFreeGiB  float64  `json:"disk_free_gib"`
	HeavyJobs    int      `json:"heavy_jobs"`
	Blockers     []string `json:"blockers"`
}

func round(x float64, places int) float64 {
	p := math.Pow(10, float64(places))
	return math.RoundToEven(x*p) / p
}

// Probe measures this machine against its limits. The blockers are, in order,
// RAM, disco, carga and slots.
func (e *Executor) Probe() (Status, error) {
	return e.probe("")
}

func (e *Executor) probe(ownScope string) (Status, error) {
	r, err := e.resources()
	if err != nil {
		return Status{}, err
	}
	if ownScope != "" {
		if !e.heavy() || r.scope != ownScope || r.Scopes < 1 {
			return Status{}, errors.New("não foi possível confirmar a vaga do heavy")
		}
		// The current scope counts in systemd but does not own a Fleet slot
		// file. Never deduct it from the independent file-lock count.
		r.Scopes--
	}
	m := e.inv.Machines[e.inv.Local]
	jobs, err := e.occupied(m.Limits.Jobs)
	if err != nil {
		return Status{}, err
	}
	if e.heavy() {
		jobs = max(jobs, r.Scopes)
	}
	cores := max(r.Cores, 1)
	blockers := []string{}
	if float64(r.FreeRAM) < m.Limits.ReserveGiB*gib {
		blockers = append(blockers, "RAM")
	}
	if float64(r.FreeDisk) < m.Limits.FreeDiskGiB*gib {
		blockers = append(blockers, "disco")
	}
	if r.Load >= m.Limits.LoadPerCPU*float64(cores) {
		blockers = append(blockers, "carga")
	}
	if jobs >= m.Limits.Jobs {
		blockers = append(blockers, "slots")
	}
	return Status{Machine: e.inv.Local, Host: m.Host, Cores: cores, Load: round(r.Load, 2),
		RAMGiB: round(float64(r.TotalRAM)/gib, 1), AvailableGiB: round(float64(r.FreeRAM)/gib, 1),
		DiskFreeGiB: round(float64(r.FreeDisk)/gib, 1), HeavyJobs: jobs, Blockers: blockers}, nil
}

// slot opens and locks State/slot-N. Without create, a missing file is free.
func (e *Executor) slot(n int, create bool) (*os.File, error) {
	path := filepath.Join(e.state, "slot-"+strconv.Itoa(n))
	flags := os.O_WRONLY | os.O_APPEND
	if create {
		if err := os.MkdirAll(e.state, 0o700); err != nil {
			return nil, err
		}
		flags |= os.O_CREATE
	}
	f, err := os.OpenFile(path, flags, 0o600)
	if err != nil {
		return nil, err
	}
	if err := tryLock(f); err != nil {
		f.Close()
		return nil, err
	}
	return f, nil
}

func (e *Executor) occupied(limit int) (int, error) {
	count := 0
	for i := range limit {
		f, err := e.slot(i, false)
		switch {
		case errors.Is(err, errBusy):
			count++
		case errors.Is(err, fs.ErrNotExist):
		case err != nil:
			return 0, err
		default:
			f.Close()
		}
	}
	return count, nil
}

func (e *Executor) run(args []string, in io.Reader, out, errOut io.Writer) int {
	fail := func(err error) int {
		var u usageError
		if errors.As(err, &u) {
			fmt.Fprintf(errOut, "%s\n%s\n", usage, u)
			return 2
		}
		fmt.Fprintln(errOut, err)
		return 1
	}
	if len(args) > 0 && args[0] == "--check-queued" {
		if len(args) != 2 {
			return fail(usageError("verificação da fila inválida"))
		}
		if err := e.checkQueued(args[1], out); err != nil {
			return fail(fmt.Errorf("Fleet após a fila: %w", err))
		}
		return 0
	}
	if len(args) > 0 && args[0] == "--inside-receipt" {
		if len(args) != 1 || !e.heavy() {
			return 2
		}
		return e.insidePoolReceipt(in, out, errOut)
	}
	suite, runtime, command, err := parseRun(args)
	if err != nil {
		return fail(err)
	}
	if e.inv.Local == "" {
		return fail(errors.New("Regista esta máquina no inventário antes de executar."))
	}
	if len(command) == 0 {
		return fail(errors.New("Indica o comando após --"))
	}
	if runtime != nil && (!e.heavy() || *runtime <= 0) {
		return fail(errors.New("--runtime-seconds requer um inteiro positivo na máquina pesada do inventário."))
	}
	status, err := e.Probe()
	if err != nil {
		return fail(err)
	}
	if b := status.Blockers; len(b) > 0 && !(e.heavy() && suite && slices.Equal(b, []string{"slots"})) {
		return fail(fmt.Errorf("Aguarda por recursos: %s", strings.Join(b, ", ")))
	}
	if e.heavy() {
		heavy := filepath.Join(e.home, ".local", "bin", "heavy")
		argv := []string{heavy, "-L"}
		if suite {
			command, err = e.queuedCommand(command)
			if err != nil {
				return fail(err)
			}
			argv = append(argv, "-q")
		}
		if runtime != nil {
			argv = append(argv, "-t", strconv.Itoa(*runtime)+"s")
		}
		argv = append(append(argv, "--"), command...)
		return fail(e.exec(heavy, argv, e.env))
	}
	for i := range e.inv.Machines[e.inv.Local].Limits.Jobs {
		f, err := e.slot(i, true)
		if errors.Is(err, errBusy) {
			continue
		}
		if err != nil {
			return fail(err)
		}
		return e.child(f, command, in, out, errOut)
	}
	return fail(errors.New("Sem slots disponíveis."))
}

// child runs command while holding the slot. The child inherits the lock, but
// the slot is released as soon as it ends, even if a daemon kept the descriptor.
func (e *Executor) child(slot *os.File, command []string, in io.Reader, out, errOut io.Writer) int {
	defer slot.Close()
	defer unlock(slot)
	cmd := exec.Command(command[0], command[1:]...)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = in, out, errOut
	cmd.Env = e.env
	cmd.ExtraFiles = []*os.File{slot}
	code, _ := supervisePoolChild(cmd, nil, errOut)
	return code
}

// Keep one signal and wait implementation for tracked and legacy execution.
// Only an observed process status can produce a completed receipt.
func supervisePoolChild(cmd *exec.Cmd, onStart func(int), errOut io.Writer) (int, string) {
	cmd.WaitDelay = time.Second

	// The terminal signals the whole group, so the child already has SIGINT
	// and SIGQUIT. SIGTERM and SIGHUP aimed at this process are passed on.
	signals := make(chan os.Signal, 4)
	signal.Notify(signals, os.Interrupt, syscall.SIGQUIT, syscall.SIGTERM, syscall.SIGHUP)
	defer signal.Stop(signals)
	if err := cmd.Start(); err != nil {
		fmt.Fprintln(errOut, err)
		return 1, "refused"
	}
	done := make(chan struct{})
	defer close(done)
	go func() {
		for {
			select {
			case s := <-signals:
				if s == syscall.SIGTERM || s == syscall.SIGHUP {
					_ = cmd.Process.Signal(s)
				}
			case <-done:
				return
			}
		}
	}()
	if onStart != nil {
		onStart(cmd.Process.Pid)
	}
	err := cmd.Wait()
	if cmd.ProcessState == nil {
		fmt.Fprintln(errOut, err)
		return 1, "uncertain"
	}
	if code, ok := signalCode(cmd.ProcessState); ok {
		return code, "completed"
	}
	if cmd.ProcessState.ExitCode() < 0 {
		return 1, "uncertain"
	}
	return cmd.ProcessState.ExitCode(), "completed"
}

// Package legacy dispatches execution commands to Fleet or the compatibility
// bridge. Only the bridge starts Agent Home, with unchanged arguments.
package legacy

import (
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"slices"
	"syscall"
	"time"
)

// Commands lists the operations supported by both executors.
var Commands = []string{"run", "sync", "collect", "finish", "gc"}

// BridgeEnv marks a process started by the bridge. Agent Home removes it
// before running the command, so only a direct loop back still carries it.
const BridgeEnv = "AGENT_HOME_FLEET_BRIDGE"

// Handles reports whether name is an execution command.
func Handles(name string) bool {
	return slices.Contains(Commands, name)
}

// Executable returns ~/.agents/bin/agent-home for the current user.
func Executable() (string, error) {
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, ".agents", "bin", "agent-home"), nil
}

// Run invokes the selected executor with the given streams and returns
// its exit code. args starts with the command, for example {"run", "--", "make"}.
// A child killed by a signal yields 128 plus the signal number, as in a shell.
func Run(args []string, in io.Reader, out, errOut io.Writer) int {
	fail := func(code int, format string, a ...any) int {
		fmt.Fprintf(errOut, "fleet: "+format+"\n", a...)
		return code
	}
	if len(args) == 0 || !Handles(args[0]) {
		return fail(2, "comando de compatibilidade desconhecido. Usa um de: run, sync, collect, finish, gc.")
	}
	if os.Getenv(BridgeEnv) != "" {
		return fail(1, "recusado: o Agent Home voltou a chamar o Fleet (%s definido).", BridgeEnv)
	}
	if native, selected, err := selectMode(); err != nil {
		return fail(2, "%v", err)
	} else if native {
		return runNative(selected, args, in, out, errOut)
	}
	path, err := Executable()
	if err != nil {
		return fail(127, "pasta pessoal desconhecida: %v", err)
	}
	target, err := os.Stat(path)
	if err != nil {
		return fail(127, "Agent Home não encontrado em %s.", path)
	}
	if self, err := os.Executable(); err == nil {
		if info, err := os.Stat(self); err == nil && os.SameFile(info, target) {
			return fail(1, "recusado: %s é o próprio Fleet.", path)
		}
	}

	cmd := exec.Command(path, append([]string{"fleet"}, args...)...)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = in, out, errOut
	cmd.Env = append(os.Environ(), BridgeEnv+"=1")
	// A daemon started by `run` may keep a copied stream open after the child exits.
	cmd.WaitDelay = time.Second

	// The terminal sends SIGINT and SIGQUIT to the whole group, so the child
	// already has them. Signals aimed at this process are passed on. Either
	// way the bridge waits and reports the child's own code.
	signals := make(chan os.Signal, 4)
	signal.Notify(signals, os.Interrupt, syscall.SIGQUIT, syscall.SIGTERM, syscall.SIGHUP)
	defer signal.Stop(signals)
	if err := cmd.Start(); err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return fail(127, "Agent Home não encontrado em %s.", path)
		}
		return fail(126, "não foi possível executar %s: %v", path, err)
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

	err = cmd.Wait()
	state := cmd.ProcessState
	if state == nil {
		return fail(1, "falha ao aguardar o Agent Home: %v", err)
	}
	if ws, ok := state.Sys().(syscall.WaitStatus); ok && ws.Signaled() {
		return 128 + int(ws.Signal())
	}
	code := state.ExitCode()
	var exit *exec.ExitError
	if err != nil && code == 0 && !errors.As(err, &exit) && !errors.Is(err, exec.ErrWaitDelay) {
		// The command succeeded but its output did not reach the caller.
		return fail(1, "falha ao transmitir a saída: %v", err)
	}
	return code
}

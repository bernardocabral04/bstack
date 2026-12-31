package executor

import (
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
)

// Only heavy starts this shell. The Fleet invocation inside it is a read-only
// query with no command argument. An old client, a bridge or a failed check
// must never be treated as permission merely because it returned zero.
const queuedShell = `proof=$(FLEET_EXECUTOR=native "$1" run --check-queued "$2" </dev/null) || exit $?
if [ "$proof" != "fleet-queued-v1:$2" ]; then
    echo "Fleet: sem confirmação de recursos após a fila." >&2
    exit 1
fi
shift 2
case "$1" in ""|-*) exit 2 ;; esac
exec "$@"`

func (e *Executor) queueKey(pid int) (string, error) {
	b, err := json.Marshal([]any{pid, e.home, e.state, e.inv.Local, e.inv.Heavy,
		e.inv.Standalone, e.inv.Machines[e.inv.Local]})
	if err != nil {
		return "", err
	}
	return fmt.Sprintf("%d-%x", pid, sha256.Sum256(b)), nil
}

// The queue replaces the Fleet process with heavy. Its PID becomes the
// suffix of the scope name, including when heavy forks a child for logging.
func (e *Executor) checkQueued(key string, out io.Writer) error {
	prefix, _, _ := strings.Cut(key, "-")
	pid, err := strconv.Atoi(prefix)
	if !e.heavy() || err != nil || pid <= 0 {
		return errors.New("máquina da fila não confirmada")
	}
	expected, err := e.queueKey(pid)
	if err != nil || key != expected {
		return errors.New("identidade ou limites da fila mudaram")
	}
	s, err := e.probe(fmt.Sprintf("heavy-sh-%d.scope", pid))
	if err != nil {
		return err
	}
	if len(s.Blockers) != 0 {
		return fmt.Errorf("aguarda por recursos: %s", strings.Join(s.Blockers, ", "))
	}
	_, err = fmt.Fprintln(out, "fleet-queued-v1:"+key)
	return err
}

func (e *Executor) queuedCommand(command []string) ([]string, error) {
	if command[0] == "" || strings.HasPrefix(command[0], "-") {
		return nil, usageError("programa inválido para a fila")
	}
	client, err := os.Executable()
	if err != nil {
		return nil, err
	}
	key, err := e.queueKey(os.Getpid())
	if err != nil {
		return nil, err
	}
	// heavy uses systemd-run --scope with environment expansion enabled.
	// Escape dollars in every supplied argument, including the executable.
	argv := []string{"/bin/sh", "-c", queuedShell, "fleet-queued", strings.ReplaceAll(client, "$", "$$"), key}
	for _, arg := range command {
		argv = append(argv, strings.ReplaceAll(arg, "$", "$$"))
	}
	return argv, nil
}

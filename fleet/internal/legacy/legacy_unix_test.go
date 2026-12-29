//go:build unix

package legacy

import (
	"bufio"
	"errors"
	"os"
	"os/exec"
	"os/signal"
	"syscall"
	"testing"
	"time"
)

func fakeMode(mode string) int {
	switch mode {
	case "kill":
		_ = syscall.Kill(os.Getpid(), syscall.SIGKILL)
		time.Sleep(time.Minute)
	case "term":
		signals := make(chan os.Signal, 1)
		signal.Notify(signals, syscall.SIGTERM)
		os.Stdout.WriteString("ready\n")
		<-signals
		return 42
	case "daemon":
		// A grandchild inherits stdout and outlives agent-home.
		child := exec.Command(os.Args[0])
		child.Env = append(os.Environ(), fakeEnv+"=sleep")
		child.Stdout = os.Stdout
		if child.Start() != nil {
			return 9
		}
		return 0
	case "sleep":
		time.Sleep(5 * time.Second)
	}
	return 3
}

func TestSignalledChildReportsShellCode(t *testing.T) {
	install(t, "kill")
	if code, _, errOut := run([]string{"run", "--", "x"}, ""); code != 128+int(syscall.SIGKILL) {
		t.Fatalf("code %d, stderr %q", code, errOut)
	}
}

func TestDaemonHoldingOutputDoesNotBlock(t *testing.T) {
	install(t, "daemon")
	start := time.Now()
	code, _, errOut := run([]string{"run", "--", "server"}, "")
	if code != 0 || time.Since(start) > 4*time.Second {
		t.Fatalf("code %d after %s, stderr %q", code, time.Since(start), errOut)
	}
}

// SIGTERM aimed at the bridge reaches agent-home, and the bridge returns
// the code agent-home chose instead of dying first.
func TestRelaysTerminationAndKeepsChildCode(t *testing.T) {
	path := install(t, "term")
	bridge := exec.Command(os.Args[0], "run", "--", "long")
	bridge.Env = append(os.Environ(), fakeEnv+"=bridge", "FLEET_LEGACY_CHILD=term")
	stdout, err := bridge.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := bridge.Start(); err != nil {
		t.Fatal(err)
	}
	line, err := bufio.NewReader(stdout).ReadString('\n')
	if err != nil || line != "ready\n" {
		t.Fatalf("%q %v (agent-home %s)", line, err, path)
	}
	if err := bridge.Process.Signal(syscall.SIGTERM); err != nil {
		t.Fatal(err)
	}
	err = bridge.Wait()
	var exit *exec.ExitError
	if !errors.As(err, &exit) || exit.ExitCode() != 42 {
		t.Fatalf("bridge ended with %v", err)
	}
}

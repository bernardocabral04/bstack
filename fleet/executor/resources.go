package executor

import (
	"context"
	"os/exec"
	"strings"
	"time"
)

const gib = 1 << 30

// Resources is one reading of this machine. Tests replace the reader.
type Resources struct {
	TotalRAM uint64
	FreeRAM  uint64
	FreeDisk uint64
	Cores    int
	Load     float64
	// Scopes counts the running heavy-* units. Only read on the heavy machine.
	Scopes int
}

// output runs a fixed command with the five second limit of Agent Home.
func output(name string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, name, args...).Output()
	return strings.TrimSpace(string(out)), err
}

// heavyScopes counts the systemd user scopes started by heavy.
func heavyScopes() (int, error) {
	out, err := output("systemctl", "--user", "list-units", "--type=scope", "--state=running",
		"--no-legend", "--plain", "heavy-*")
	if err != nil || out == "" {
		return 0, err
	}
	return len(strings.Split(out, "\n")), nil
}

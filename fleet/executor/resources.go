package executor

import (
	"context"
	"os/exec"
	"path/filepath"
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
	// scope is populated only when the current cgroup matches a running unit.
	scope string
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
	rows, err := runningHeavyScopes()
	return len(rows), err
}

func runningHeavyScopes() ([]string, error) {
	out, err := output("systemctl", "--user", "list-units", "--type=scope", "--state=running",
		"--no-legend", "--plain", "--full", "heavy-*")
	if err != nil || out == "" {
		return nil, err
	}
	return strings.Split(out, "\n"), nil
}

// Keep the membership check and the count on the same systemd snapshot.
// An ordinary probe still counts all units even outside a unified cgroup.
func (r *Resources) recordScopes(rows []string, cgroup string) {
	r.Scopes, r.scope = len(rows), ""
	path, unified := strings.CutPrefix(strings.TrimSpace(cgroup), "0::")
	if !unified || !filepath.IsAbs(path) || filepath.Clean(path) != path || strings.Contains(path, "\n") ||
		filepath.Base(filepath.Dir(path)) != "app-heavy.slice" {
		return
	}
	for _, row := range rows {
		fields := strings.Fields(row)
		if len(fields) >= 4 && fields[0] == filepath.Base(path) && fields[1] == "loaded" &&
			fields[2] == "active" && fields[3] == "running" {
			r.scope = fields[0]
			return
		}
	}
}

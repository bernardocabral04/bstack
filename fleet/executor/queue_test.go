//go:build unix

package executor

import (
	"bytes"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestQueuedAdmissionNeedsOwnScope(t *testing.T) {
	e := local(t, true, func() (Resources, error) {
		r, _ := idle()
		r.Scopes = 1
		return r, nil
	})
	key, err := e.queueKey(os.Getpid())
	if err != nil {
		t.Fatal(err)
	}
	code, out, stderr := runCLI(e, "", "--check-queued", key)
	if code != 1 || out != "" || !strings.Contains(stderr, "após a fila") {
		t.Fatalf("unproven scope: %d %q %q", code, out, stderr)
	}
	if code, out, _ := runCLI(e, "", "--check-queued", key, "--", "/bin/echo", "wrong"); code != 2 || out != "" {
		t.Fatalf("accepted command: %d %q", code, out)
	}
}

func TestQueuedShellRequiresMatchingProofAndPreservesStreams(t *testing.T) {
	dir := t.TempDir()
	client := filepath.Join(dir, "client with spaces")
	const proof = `printf 'fleet-queued-v1:%s\n' "$3"`
	for _, test := range []struct {
		name, response string
		exit           int
	}{
		{"old client", "exit 2", 2},
		{"bridge", "echo uso", 1},
		{"silent success", "exit 0", 1},
		{"different result", "echo fleet-queued-v1:old", 1},
		{"failure with output", proof + "\nexit 3", 3},
		{"authorized", proof, 7},
	} {
		t.Run(test.name, func(t *testing.T) {
			header := `#!/bin/sh
[ "$#" = 3 ] && [ "$1" = run ] && [ "$2" = --check-queued ] && [ "$3" = claim ] || exit 21
[ "$FLEET_EXECUTOR" = native ] && [ -z "$(cat)" ] || exit 22
`
			if err := os.WriteFile(client, []byte(header+test.response+"\n"), 0700); err != nil {
				t.Fatal(err)
			}
			const job = `cat; printf '<%s>' "$@"; echo aviso >&2; exit 7`
			cmd := exec.Command("/bin/sh", "-c", queuedShell, "fleet-queued", client, "claim",
				"/bin/sh", "-c", job, "task", "", "two words", "--", "$(exit 2)", "$HOME", "a\nb", ";")
			cmd.Stdin = strings.NewReader("entrada")
			var out, stderr bytes.Buffer
			cmd.Stdout, cmd.Stderr, cmd.Env = &out, &stderr, []string{"PATH=/usr/bin:/bin", "FLEET_EXECUTOR=agent-home"}
			err := cmd.Run()
			if cmd.ProcessState == nil || cmd.ProcessState.ExitCode() != test.exit {
				t.Fatalf("exit %v, stderr %q", err, stderr.String())
			}
			if test.exit == 7 {
				if out.String() != "entrada<><two words><--><$(exit 2)><$HOME><a\nb><;>" || stderr.String() != "aviso\n" {
					t.Fatalf("changed streams: %q %q", out.String(), stderr.String())
				}
			} else if out.Len() != 0 || strings.Contains(stderr.String(), "aviso") {
				t.Fatal("job reached after refusal")
			}
		})
	}
}

func TestQueuedRejectsOptionAsExecutable(t *testing.T) {
	e := local(t, true, idle)
	for _, name := range []string{"", "-a", "--help"} {
		if code, out, _ := runCLI(e, "", "--suite", "--", name, "later"); code != 2 || out != "" {
			t.Fatalf("queued %q", name)
		}
	}
}

func TestQueuedPreservesLiteralArgumentsThroughSystemd(t *testing.T) {
	e := local(t, true, idle)
	var got []string
	e.exec = func(_ string, argv, _ []string) error {
		got = argv
		return errors.New("stop before dispatch")
	}
	runCLI(e, "", "--suite", "--", "/bin/echo", "$HOME", "${HOME}", "x$$", "")
	if len(got) < 5 || strings.Join(got[len(got)-5:], "|") != "/bin/echo|$$HOME|$${HOME}|x$$$$|" {
		t.Fatal("systemd would expand user arguments", got)
	}
}

func TestQueuedAdmissionRechecksResources(t *testing.T) {
	const scope = "heavy-sh-7821.scope"
	const group = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-heavy.slice/" + scope + "\n"
	const row = scope + " loaded active running /bin/sh"
	measure, _ := idle()
	measure.recordScopes([]string{row}, group)
	e := local(t, true, func() (Resources, error) { return measure, nil })
	key, err := e.queueKey(7821)
	if err != nil {
		t.Fatal(err)
	}
	check := func(reason string) {
		t.Helper()
		code, out, stderr := runCLI(e, "", "--check-queued", key)
		if reason == "" {
			if code != 0 || out != "fleet-queued-v1:"+key+"\n" || stderr != "" {
				t.Fatalf("own scope not recognized: %d %q %q", code, out, stderr)
			}
		} else if code != 1 || out != "" || !strings.Contains(stderr, reason) {
			t.Fatalf("expected %q: %d %q %q", reason, code, out, stderr)
		}
	}
	check("")
	if report, err := e.Probe(); err != nil || report.HeavyJobs != 1 || len(report.Blockers) != 1 {
		t.Fatal("ordinary probe must still count the running scope", report, err)
	}
	valid := measure
	measure.FreeRAM, measure.FreeDisk, measure.Load = gib-1, gib-1, 4
	check("RAM, disco, carga")
	measure = valid
	measure.recordScopes([]string{row, "heavy-other-900.scope loaded active running other"}, group)
	check("slots")
	measure = valid
	held, err := e.slot(0, true)
	if err != nil {
		t.Fatal(err)
	}
	check("slots")
	held.Close()
	check("")
	for _, invalid := range []struct{ row, group string }{
		{row, ""}, {row, strings.Replace(group, "app-heavy", "other", 1)},
		{row, strings.Replace(group, "7821", "7822", 1)},
		{strings.Replace(row, "running", "exited", 1), group},
		{strings.Replace(row, "7821", "7822", 1), strings.Replace(group, "7821", "7822", 1)},
		{row, group + group},
	} {
		measure.recordScopes([]string{invalid.row}, invalid.group)
		check("vaga do heavy")
	}
	measure = valid
	m := e.inv.Machines[e.inv.Local]
	for _, change := range []func(*Machine){
		func(m *Machine) { m.Limits.LoadPerCPU++ },
		func(m *Machine) { m.Environment = "different" },
		func(m *Machine) { m.Host = "other" },
	} {
		next := m
		change(&next)
		e.inv.Machines[e.inv.Local] = next
		check("identidade ou limites")
	}
	e.inv.Machines[e.inv.Local] = m
	e.resources = func() (Resources, error) { return Resources{}, errors.New("medição indisponível") }
	check("medição indisponível")
}

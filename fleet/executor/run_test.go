//go:build unix

package executor

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func local(t *testing.T, heavy bool, r func() (Resources, error)) *Executor {
	t.Helper()
	inv := inventory("alfa")
	if heavy {
		inv.Heavy = "alfa"
	}
	home := dir(t)
	e, err := New(Config{Inventory: inv, Home: home, Resources: r, Env: gitEnv(home),
		Transport: func(string, Machine, string, []byte) ([]byte, error) { return nil, errors.New("sem rede") }})
	if err != nil {
		t.Fatal(err)
	}
	e.exec = func(string, []string, []string) error {
		t.Fatal("exec inesperado")
		return nil
	}
	return e
}

func runCLI(e *Executor, stdin string, args ...string) (int, string, string) {
	var out, errOut bytes.Buffer
	code := e.Main(append([]string{"run"}, args...), strings.NewReader(stdin), &out, &errOut)
	return code, out.String(), errOut.String()
}

func TestRunPassesStreamsAndCode(t *testing.T) {
	e := local(t, false, idle)
	code, out, errOut := runCLI(e, "entrada", "--", "/bin/sh", "-c", `cat; printf ' %s' "$1"; echo aviso >&2; exit 7`, "x", "a b")
	if code != 7 || out != "entrada a b" || errOut != "aviso\n" {
		t.Fatalf("%d %q %q", code, out, errOut)
	}
	if n, err := e.occupied(1); n != 0 || err != nil {
		t.Fatalf("slot ocupado depois do fim: %d %v", n, err)
	}
}

func TestRunHoldsSlotWhileChildRuns(t *testing.T) {
	e := local(t, false, idle)
	marker := filepath.Join(dir(t), "dentro")
	// The child checks from inside that the slot is taken.
	probe := `exec 9>>"$1"; if command -v flock >/dev/null; then flock -n 9 && exit 3; fi; : > "$2"`
	code, _, errOut := runCLI(e, "", "/bin/sh", "-c", probe, "x", filepath.Join(e.state, "slot-0"), marker)
	if code != 0 {
		t.Fatalf("%d %q", code, errOut)
	}
	if _, err := os.Stat(marker); err != nil {
		t.Fatal(err)
	}
}

func TestRunReleasesSlotHeldByDaemon(t *testing.T) {
	e := local(t, false, idle)
	code, _, errOut := runCLI(e, "", "/bin/sh", "-c", "sleep 3 >/dev/null 2>&1 </dev/null & exit 0")
	if code != 0 {
		t.Fatalf("%d %q", code, errOut)
	}
	if n, _ := e.occupied(1); n != 0 {
		t.Fatal("o daemon manteve a vaga")
	}
}

func TestRunSignalledChild(t *testing.T) {
	e := local(t, false, idle)
	if code, _, _ := runCLI(e, "", "/bin/sh", "-c", "kill -9 $$"); code != 137 {
		t.Fatal(code)
	}
}

func TestRunAdmission(t *testing.T) {
	low := func() (Resources, error) {
		return Resources{TotalRAM: 8 * gib, FreeRAM: gib / 2, FreeDisk: gib / 2, Cores: 2, Load: 5}, nil
	}
	e := local(t, false, low)
	code, out, errOut := runCLI(e, "", "--", "true")
	if code != 1 || out != "" || errOut != "Aguarda por recursos: RAM, disco, carga\n" {
		t.Fatalf("%d %q %q", code, out, errOut)
	}
	e = local(t, false, func() (Resources, error) { return Resources{}, errors.New("vm_stat indisponível") })
	if code, _, errOut := runCLI(e, "", "true"); code != 1 || !strings.Contains(errOut, "vm_stat") {
		t.Fatalf("%d %q", code, errOut)
	}
}

// The Agent Home executor and this one share the slot files.
func TestRunRespectsSlotTakenByOtherExecutor(t *testing.T) {
	e := local(t, false, idle)
	held, err := e.slot(0, true)
	if err != nil {
		t.Fatal(err)
	}
	defer held.Close()
	code, _, errOut := runCLI(e, "", "true")
	if code != 1 || errOut != "Aguarda por recursos: slots\n" {
		t.Fatalf("%d %q", code, errOut)
	}
	s, err := e.Probe()
	if err != nil || s.HeavyJobs != 1 || !slices.Equal(s.Blockers, []string{"slots"}) {
		t.Fatalf("%+v %v", s, err)
	}
}

func TestRunOnHeavyMachineUsesHeavy(t *testing.T) {
	busy := func() (Resources, error) {
		r, _ := idle()
		r.Scopes = 1
		return r, nil
	}
	e := local(t, true, busy)
	var got []string
	e.exec = func(path string, argv, env []string) error {
		got = append([]string{path}, argv...)
		return errors.New("fim do teste")
	}
	heavy := filepath.Join(e.home, ".local", "bin", "heavy")
	// Only slots are blocked, and a suite may queue.
	code, _, errOut := runCLI(e, "", "--suite", "--runtime-seconds=90", "--", "make", "test")
	want := []string{heavy, heavy, "-L", "-q", "-t", "90s", "--", "/bin/sh", "-c"}
	if code != 1 || len(got) <= len(want)+2 || !slices.Equal(got[:len(want)], want) ||
		!slices.Equal(got[len(got)-2:], []string{"make", "test"}) || errOut != "fim do teste\n" {
		t.Fatalf("%d %q %q", code, got, errOut)
	}
	got = nil
	if code, _, errOut := runCLI(e, "", "make"); code != 1 || got != nil || !strings.Contains(errOut, "slots") {
		t.Fatalf("sem --suite: %d %q %q", code, got, errOut)
	}
	if code, _, errOut := runCLI(e, "", "--runtime-seconds", "0", "make"); code != 1 || !strings.Contains(errOut, "positivo") {
		t.Fatalf("%d %q", code, errOut)
	}
}

func TestRunArguments(t *testing.T) {
	e := local(t, false, idle)
	cases := []struct {
		args []string
		code int
		want string
	}{
		{nil, 1, "Indica o comando"},
		{[]string{"--"}, 1, "Indica o comando"},
		{[]string{"--runtime-seconds", "5", "true"}, 1, "máquina pesada"},
		{[]string{"--runtime-seconds", "x", "true"}, 2, "inteiro"},
		{[]string{"--runtime-seconds"}, 2, "inteiro"},
		{[]string{"--verbose", "true"}, 2, "opção desconhecida"},
		{[]string{"--help"}, 0, ""},
	}
	for _, c := range cases {
		code, _, errOut := runCLI(e, "", c.args...)
		if code != c.code || !strings.Contains(errOut, c.want) {
			t.Errorf("%q: %d %q", c.args, code, errOut)
		}
	}
	// After the command, options belong to it.
	if code, out, _ := runCLI(e, "", "/bin/echo", "--help", "--suite"); code != 0 || out != "--help --suite\n" {
		t.Fatalf("%d %q", code, out)
	}
	if code, out, _ := runCLI(e, "", "--", "/bin/echo", "--"); code != 0 || out != "--\n" {
		t.Fatalf("%d %q", code, out)
	}
}

func TestUnregisteredMachineRefusesEverything(t *testing.T) {
	inv := inventory("")
	home := dir(t)
	e, err := New(Config{Inventory: inv, Home: home, Resources: idle})
	if err != nil {
		t.Fatal(err)
	}
	for _, args := range [][]string{{"run", "true"}, {"gc", "local"}, {"finish", strings.Repeat("a", 24)}, {"sync", "beta", "/r", "--kind", "check"}} {
		var out, errOut bytes.Buffer
		if code := e.Main(args, nil, &out, &errOut); code != 1 || !strings.Contains(errOut.String(), "Regista") {
			t.Errorf("%q: %d %q", args, code, errOut.String())
		}
	}
}

// Reads this machine only. No limits are applied.
func TestSystemResourcesReadsThisMachine(t *testing.T) {
	r, err := systemResources(dir(t), false)
	if err != nil || r.TotalRAM == 0 || r.FreeRAM > r.TotalRAM || r.Cores < 1 || r.FreeDisk == 0 || r.Load < 0 {
		t.Fatalf("%+v %v", r, err)
	}
}

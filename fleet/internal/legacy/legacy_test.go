package legacy

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
)

// The test binary doubles as a fake agent-home, so the tests stay offline.
const fakeEnv = "FLEET_LEGACY_FAKE"

type report struct {
	Args   []string `json:"args"`
	Bridge string   `json:"bridge"`
	Stdin  string   `json:"stdin"`
}

func TestMain(m *testing.M) {
	switch os.Getenv(fakeEnv) {
	case "":
		os.Exit(m.Run())
	case "echo":
		stdin, _ := io.ReadAll(os.Stdin)
		_ = json.NewEncoder(os.Stdout).Encode(report{os.Args[1:], os.Getenv(BridgeEnv), string(stdin)})
		os.Stderr.WriteString("aviso do agent-home\n")
		code, _ := strconv.Atoi(os.Getenv("FLEET_LEGACY_CODE"))
		os.Exit(code)
	case "bridge":
		os.Setenv(fakeEnv, os.Getenv("FLEET_LEGACY_CHILD"))
		os.Exit(Run(os.Args[1:], os.Stdin, os.Stdout, os.Stderr))
	default:
		os.Exit(fakeMode(os.Getenv(fakeEnv)))
	}
}

// install places a copy of the test binary at HOME/.agents/bin/agent-home.
func install(t *testing.T, mode string) string {
	t.Helper()
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv(fakeEnv, mode)
	for _, name := range []string{BridgeEnv, ModeEnv, InventoryEnv} {
		t.Setenv(name, "")
		os.Unsetenv(name)
	}
	path := filepath.Join(home, ".agents", "bin", "agent-home")
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(self)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, data, 0o700); err != nil {
		t.Fatal(err)
	}
	return path
}

func run(args []string, stdin string) (int, string, string) {
	var out, errOut bytes.Buffer
	code := Run(args, strings.NewReader(stdin), &out, &errOut)
	return code, out.String(), errOut.String()
}

func TestForwardsArgumentsStreamsAndCode(t *testing.T) {
	install(t, "echo")
	t.Setenv("FLEET_LEGACY_CODE", "7")
	tricky := []string{"--suite", "--", "printf", "%s\n", "a b", "", "$HOME", "'q'", ";", "|", "*", "--json", "ç"}
	for _, command := range Commands {
		args := append([]string{command}, tricky...)
		code, out, errOut := run(args, "entrada\n")
		if code != 7 {
			t.Fatalf("%s: code %d, stderr %q", command, code, errOut)
		}
		var got report
		if err := json.Unmarshal([]byte(out), &got); err != nil {
			t.Fatalf("%s: %v in %q", command, err, out)
		}
		if want := append([]string{"fleet"}, args...); !slices.Equal(got.Args, want) {
			t.Fatalf("%s: args %q, want %q", command, got.Args, want)
		}
		if got.Bridge != "1" || got.Stdin != "entrada\n" || errOut != "aviso do agent-home\n" {
			t.Fatalf("%s: %+v, stderr %q", command, got, errOut)
		}
	}
}

func TestSuccessIsZero(t *testing.T) {
	install(t, "echo")
	t.Setenv("FLEET_LEGACY_CODE", "0")
	if code, _, errOut := run([]string{"gc", "local"}, ""); code != 0 {
		t.Fatalf("code %d, stderr %q", code, errOut)
	}
}

func TestRejectsOtherCommandsWithoutRunning(t *testing.T) {
	install(t, "echo")
	for _, args := range [][]string{nil, {}, {""}, {"list"}, {"route", "tests"}, {"inspect", "x"}, {"apply"}, {"fleet", "run"}, {"RUN"}, {"--json", "run"}} {
		code, out, errOut := run(args, "")
		if code != 2 || out != "" || !strings.Contains(errOut, "run, sync, collect, finish, gc") {
			t.Fatalf("%q: code %d, out %q, stderr %q", args, code, out, errOut)
		}
	}
}

func TestHandles(t *testing.T) {
	for _, name := range Commands {
		if !Handles(name) {
			t.Fatal(name)
		}
	}
	for _, name := range []string{"list", "inspect", "route", "health", "apply", "status", ""} {
		if Handles(name) {
			t.Fatal(name)
		}
	}
}

func TestMissingAgentHome(t *testing.T) {
	path := install(t, "echo")
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	code, out, errOut := run([]string{"run", "--", "true"}, "")
	if code != 127 || out != "" || !strings.Contains(errOut, path) {
		t.Fatalf("code %d, out %q, stderr %q", code, out, errOut)
	}
}

func TestNotExecutable(t *testing.T) {
	path := install(t, "echo")
	if err := os.Chmod(path, 0o600); err != nil {
		t.Fatal(err)
	}
	if code, out, errOut := run([]string{"sync", "x"}, ""); code != 126 || out != "" {
		t.Fatalf("code %d, out %q, stderr %q", code, out, errOut)
	}
}

func TestRefusesToReenterFromAgentHome(t *testing.T) {
	install(t, "echo")
	t.Setenv(BridgeEnv, "1")
	code, out, errOut := run([]string{"run", "--", "true"}, "")
	if code != 1 || out != "" || !strings.Contains(errOut, BridgeEnv) {
		t.Fatalf("code %d, out %q, stderr %q", code, out, errOut)
	}
}

func TestRefusesToCallItself(t *testing.T) {
	path := install(t, "echo")
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(self, path); err != nil {
		t.Fatal(err)
	}
	code, out, errOut := run([]string{"finish", "id"}, "")
	if code != 1 || out != "" || !strings.Contains(errOut, "próprio Fleet") {
		t.Fatalf("code %d, out %q, stderr %q", code, out, errOut)
	}
}

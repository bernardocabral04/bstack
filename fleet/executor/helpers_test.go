package executor

import (
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Synthetic fleet: alfa is the source, beta the destination. Nothing leaves
// the process: the transport calls beta's Serve directly.
const origin = "git@example.invalid:equipa/projeto.git"

func dir(t *testing.T) string {
	t.Helper()
	d, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	return d
}

func gitEnv(home string) []string {
	return []string{"HOME=" + home, "PATH=" + os.Getenv("PATH"), "GIT_CONFIG_NOSYSTEM=1",
		"GIT_CONFIG_GLOBAL=" + filepath.Join(home, "gitconfig"), "GIT_AUTHOR_NAME=Teste",
		"GIT_AUTHOR_EMAIL=teste@example.invalid", "GIT_COMMITTER_NAME=Teste",
		"GIT_COMMITTER_EMAIL=teste@example.invalid", "LC_ALL=C"}
}

func sh(t *testing.T, env []string, repo string, args ...string) string {
	t.Helper()
	cmd := exec.Command("git", append([]string{"-C", repo}, args...)...)
	cmd.Env = env
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("git %v: %v\n%s", args, err, out)
	}
	return strings.TrimSpace(string(out))
}

func write(t *testing.T, path, content string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
}

func limits() Limits { return Limits{ReserveGiB: 1, FreeDiskGiB: 1, LoadPerCPU: 1, Jobs: 1} }

func inventory(local string) Inventory {
	return Inventory{Local: local, Machines: map[string]Machine{
		"alfa": {Host: "alfa", SSH: "alfa.invalid", Limits: limits()},
		"beta": {Host: "beta", SSH: "beta.invalid", Limits: limits()},
	}}
}

func idle() (Resources, error) {
	return Resources{TotalRAM: 16 * gib, FreeRAM: 8 * gib, FreeDisk: 100 * gib, Cores: 4, Load: 0.5}, nil
}

type pair struct {
	src, dst   *Executor
	env        []string
	srcRepo    string
	dstRepo    string
	clock      time.Time
	remoteSeen []string
}

// newPair builds two checkouts of the same synthetic project and two executors.
func newPair(t *testing.T) *pair {
	t.Helper()
	home := dir(t)
	env := gitEnv(home)
	p := &pair{env: env, clock: time.Unix(1_800_000_000, 0)}
	p.srcRepo = filepath.Join(dir(t), "origem")
	sh(t, env, home, "init", "-q", "-b", "main", p.srcRepo)
	write(t, filepath.Join(p.srcRepo, "a.txt"), "um\n")
	write(t, filepath.Join(p.srcRepo, ".gitignore"), "*.log\n")
	sh(t, env, p.srcRepo, "add", ".")
	sh(t, env, p.srcRepo, "commit", "-q", "-m", "inicial")
	sh(t, env, p.srcRepo, "remote", "add", "origin", origin)
	p.dstRepo = filepath.Join(dir(t), "destino")
	sh(t, env, home, "clone", "-q", p.srcRepo, p.dstRepo)
	sh(t, env, p.dstRepo, "remote", "set-url", "origin", "https://example.invalid/equipa/projeto")

	var err error
	p.dst, err = New(Config{Inventory: inventory("beta"), Home: home, State: filepath.Join(dir(t), "beta"), Env: env,
		Resources: idle, Transport: func(string, Machine, string, []byte) ([]byte, error) {
			t.Fatal("beta chamou outra máquina")
			return nil, nil
		}})
	if err != nil {
		t.Fatal(err)
	}
	p.dst.now = func() time.Time { return p.clock }
	p.dst.inUse = func(string) bool { return false }
	p.src, err = New(Config{Inventory: inventory("alfa"), Home: home, State: filepath.Join(dir(t), "alfa"),
		Dir: p.srcRepo, Env: env, Resources: idle,
		Transport: func(name string, m Machine, op string, req []byte) ([]byte, error) {
			if name != "beta" || m.SSH != "beta.invalid" {
				t.Fatalf("destino inesperado %s %+v", name, m)
			}
			p.remoteSeen = append(p.remoteSeen, op)
			var out, errOut bytes.Buffer
			if p.dst.Serve(bytes.NewReader(req), &out, &errOut) != 0 {
				return nil, errorString(strings.TrimSpace(errOut.String()))
			}
			return out.Bytes(), nil
		}})
	if err != nil {
		t.Fatal(err)
	}
	return p
}

type errorString string

func (e errorString) Error() string { return string(e) }

// cli runs a command and decodes its JSON output.
func (p *pair) cli(t *testing.T, e *Executor, args ...string) (int, map[string]any, string) {
	t.Helper()
	var out, errOut bytes.Buffer
	code := e.Main(args, strings.NewReader(""), &out, &errOut)
	var got map[string]any
	if code == 0 && out.Len() > 0 {
		if err := json.Unmarshal(out.Bytes(), &got); err != nil {
			t.Fatalf("%v: %v in %q", args, err, out.String())
		}
	}
	return code, got, errOut.String()
}

func (p *pair) mustCLI(t *testing.T, e *Executor, args ...string) map[string]any {
	t.Helper()
	code, got, errOut := p.cli(t, e, args...)
	if code != 0 {
		t.Fatalf("%v: code %d, stderr %q", args, code, errOut)
	}
	return got
}

func strs(v any) []string {
	var out []string
	for _, x := range v.([]any) {
		out = append(out, x.(string))
	}
	return out
}

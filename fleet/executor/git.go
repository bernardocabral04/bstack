package executor

import (
	"bytes"
	"encoding/base64"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

const maxPatch = 16 * 1024 * 1024

// sensitive matches paths that may hold credentials. It is the Agent Home
// expression, case-insensitive.
var sensitive = regexp.MustCompile(`(?i)(^|/)(\.env($|\.)|\.ssh/|\.aws/|\.npmrc$|\.netrc$|id_(rsa|ed25519)|credentials?[./]|secrets?[./])|\.(pem|p12|pfx|key)$`)

// Python's `$` also matches before a final newline, so check both forms.
func isSensitive(name string) bool {
	return sensitive.MatchString(name) || sensitive.MatchString(strings.TrimSuffix(name, "\n"))
}

var (
	originURL = regexp.MustCompile(`^(?:https://|ssh://git@|git@)([\p{L}\p{N}_.-]+)[:/]([\p{L}\p{N}_./-]+)$`)
	submodule = regexp.MustCompile(`(?m)^160000 `)
	token     = regexp.MustCompile(`^[a-f0-9]{24}$`)
	objectID  = regexp.MustCompile(`^[a-f0-9]{40,64}$`)
)

type gitRunner struct{ env []string }

// run executes git without a shell, without prompts and with literal pathspecs.
func (g gitRunner) run(repo string, stdin []byte, index string, args ...string) ([]byte, error) {
	cmd := exec.Command("git", append([]string{"-C", repo}, args...)...)
	env := append(append([]string{}, g.env...), "GIT_TERMINAL_PROMPT=0", "GIT_LITERAL_PATHSPECS=1")
	if index != "" {
		env = append(env, "GIT_INDEX_FILE="+index)
	}
	cmd.Env = env
	if stdin != nil {
		cmd.Stdin = bytes.NewReader(stdin)
	}
	var out, errOut bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errOut
	if err := cmd.Run(); err != nil {
		if msg := strings.TrimSpace(errOut.String()); msg != "" {
			return nil, errors.New(msg)
		}
		return nil, errors.New("git " + args[0] + " falhou")
	}
	return out.Bytes(), nil
}

func (g gitRunner) git(repo string, args ...string) ([]byte, error) {
	return g.run(repo, nil, "", args...)
}

func (g gitRunner) line(repo string, args ...string) (string, error) {
	out, err := g.git(repo, args...)
	return strings.TrimSpace(string(out)), err
}

func (g gitRunner) rev(repo, ref string) (string, error) {
	return g.line(repo, "rev-parse", "--verify", ref)
}

// identity returns host/path of origin, refusing URLs with credentials.
func (g gitRunner) identity(repo string) (string, error) {
	url, err := g.line(repo, "remote", "get-url", "origin")
	if err != nil {
		return "", err
	}
	m := originURL.FindStringSubmatch(url)
	if m == nil {
		return "", errors.New("É necessário um origin SSH ou HTTPS sem credenciais.")
	}
	return strings.ToLower(m[1]) + "/" + strings.TrimSuffix(m[2], ".git"), nil
}

func paths(raw []byte) []string {
	var out []string
	for _, name := range bytes.Split(raw, []byte{0}) {
		if len(name) > 0 {
			out = append(out, string(name))
		}
	}
	return out
}

// cleanRel mirrors str(Path(name)) for relative names.
func cleanRel(name string) string { return filepath.Clean(name) }

func badRelative(name string) bool {
	if filepath.IsAbs(name) {
		return true
	}
	for _, part := range strings.Split(name, "/") {
		if part == ".." {
			return true
		}
	}
	return false
}

// snapshot writes the tree of the tracked changes plus the listed new files,
// without touching the real index.
func (g gitRunner) snapshot(repo string, include []string) (string, error) {
	if out, err := g.git(repo, "ls-files", "-u"); err != nil {
		return "", err
	} else if len(out) > 0 {
		return "", errors.New("Resolve os conflitos do índice primeiro.")
	}
	stage, err := g.git(repo, "ls-files", "--stage")
	if err != nil {
		return "", err
	}
	if submodule.Match(stage) {
		return "", errors.New("Submódulos exigem validação separada.")
	}
	tmp, err := os.MkdirTemp("", "fleet-index-")
	if err != nil {
		return "", err
	}
	defer os.RemoveAll(tmp)
	index := filepath.Join(tmp, "index")
	tree, err := g.line(repo, "write-tree")
	if err != nil {
		return "", err
	}
	if _, err := g.run(repo, nil, index, "read-tree", tree); err != nil {
		return "", err
	}
	if _, err := g.run(repo, nil, index, "add", "-u", "--", "."); err != nil {
		return "", err
	}
	for _, name := range include {
		info, statErr := os.Stat(filepath.Join(repo, name))
		if badRelative(name) || statErr != nil || !info.Mode().IsRegular() {
			return "", errors.New("Indica cada ficheiro novo pelo caminho relativo à raiz.")
		}
		if _, err := g.run(repo, nil, index, "add", "--", name); err != nil {
			return "", err
		}
	}
	out, err := g.run(repo, nil, index, "write-tree")
	return strings.TrimSpace(string(out)), err
}

type delta struct {
	Files      []string `json:"files"`
	Patch      string   `json:"patch"`
	Structural bool     `json:"structural"`
}

// diff builds the patch between two trees and applies the transfer exclusions.
func (g gitRunner) diff(repo, before, after string, include []string) (delta, error) {
	common := []string{"--no-renames", "--no-ext-diff", "--no-textconv", before, after, "--"}
	raw, err := g.git(repo, append([]string{"diff", "--name-only", "-z"}, common...)...)
	if err != nil {
		return delta{}, err
	}
	files := paths(raw)
	for _, name := range files {
		if isSensitive(name) {
			return delta{}, errors.New("Possível credencial. Exclui o ficheiro antes de transferir.")
		}
	}
	raw, err = g.git(repo, append([]string{"diff", "--diff-filter=A", "--name-only", "-z"}, common...)...)
	if err != nil {
		return delta{}, err
	}
	allowed := map[string]bool{}
	for _, name := range include {
		allowed[cleanRel(name)] = true
	}
	for _, name := range paths(raw) {
		if !allowed[name] {
			return delta{}, errors.New("Indica também os ficheiros novos já no índice com --include.")
		}
	}
	patch, err := g.git(repo, append([]string{"diff", "--binary", "--full-index", "--no-color", "--no-relative",
		"--src-prefix=a/", "--dst-prefix=b/"}, common...)...)
	if err != nil {
		return delta{}, err
	}
	if len(patch) > maxPatch || bytes.Contains(patch, []byte("PRIVATE KEY-----")) {
		return delta{}, errors.New("Patch demasiado grande ou com uma chave privada.")
	}
	changed := 0
	for _, l := range splitLines(patch) {
		if len(l) > 0 && (l[0] == '+' || l[0] == '-') {
			changed++
		}
	}
	return delta{
		Files:      list(files),
		Patch:      base64.StdEncoding.EncodeToString(patch),
		Structural: len(files) > 3 || bytes.Contains(patch, []byte("GIT binary patch")) || changed > 100,
	}, nil
}

// splitLines splits on \n, \r\n and \r, like bytes.splitlines in Python.
func splitLines(b []byte) [][]byte {
	var out [][]byte
	for len(b) > 0 {
		i := bytes.IndexAny(b, "\r\n")
		if i < 0 {
			return append(out, b)
		}
		out = append(out, b[:i])
		if b[i] == '\r' && i+1 < len(b) && b[i+1] == '\n' {
			i++
		}
		b = b[i+1:]
	}
	return out
}

// apply checks and then applies a base64 patch.
func (g gitRunner) apply(repo, patch, index string, options ...string) error {
	if patch == "" {
		return nil
	}
	raw, err := base64.StdEncoding.Strict().DecodeString(patch)
	if err != nil {
		return errors.New("Patch com codificação inválida.")
	}
	for _, flags := range [][]string{{"--check"}, nil} {
		args := append(append([]string{"apply", "--whitespace=nowarn"}, options...), flags...)
		if _, err := g.run(repo, raw, index, append(args, "-")...); err != nil {
			return err
		}
	}
	return nil
}

func list(s []string) []string {
	if s == nil {
		return []string{}
	}
	return s
}

func sortedDiff(have []string, minus []string) []string {
	skip := map[string]bool{}
	for _, name := range minus {
		skip[cleanRel(name)] = true
	}
	seen := map[string]bool{}
	out := []string{}
	for _, name := range have {
		if !skip[name] && !seen[name] {
			seen[name] = true
			out = append(out, name)
		}
	}
	sort.Strings(out)
	return out
}

// resolve mirrors Path.resolve(strict=False): it follows the symbolic links
// of the existing prefix and keeps the rest.
func resolve(p string) string {
	if abs, err := filepath.Abs(p); err == nil {
		p = abs
	}
	if r, err := filepath.EvalSymlinks(p); err == nil {
		return r
	}
	dir, base := filepath.Dir(p), filepath.Base(p)
	if dir == p {
		return p
	}
	return filepath.Join(resolve(dir), base)
}

package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"time"

	"fleet/internal/fleet"
)

const providerUsage = "fleet doctor provider (anthropic|openai) --live [--client-profile NOME] [--target NOME] [--manifest-sha256 HEX] --json"

var clientProfileName = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,31}$`)
var providerManifestPin = regexp.MustCompile(`^[a-f0-9]{64}$`)

type providerRequest struct {
	name     string
	target   string
	profile  string
	manifest string
}

func providerArgs(args []string) (providerRequest, bool) {
	if len(args) < 5 {
		return providerRequest{}, false
	}
	q := providerRequest{name: args[2]}
	contract, ok := providerContracts[q.name]
	if !ok {
		return providerRequest{}, false
	}
	live, asJSON := false, false
	for i := 3; i < len(args); i++ {
		switch {
		case args[i] == "--live" && !live:
			live = true
		case args[i] == "--json" && !asJSON:
			asJSON = true
		case args[i] == "--target" && q.target == "" && i+1 < len(args) && contract.target.MatchString(args[i+1]):
			i++
			q.target = args[i]
		case args[i] == "--client-profile" && q.profile == "" && i+1 < len(args) && clientProfileName.MatchString(args[i+1]):
			i++
			q.profile = args[i]
		case args[i] == "--manifest-sha256" && q.manifest == "" && i+1 < len(args) && providerManifestPin.MatchString(args[i+1]):
			i++
			q.manifest = args[i]
		default:
			return providerRequest{}, false
		}
	}
	return q, live && asJSON
}

// Use the active package of this very process. A policy or an environment
// override must not choose a program, account profile or remote coordinator.
func installedProvider(home string, q providerRequest) (string, string, bool) {
	var version result
	if _, ok := providerContracts[q.name]; !ok || queryVersion(&version) != 0 {
		return "", "", false
	}
	v := version.Data.(versionInfo)
	if v.Package != "local_match" || !filepath.IsAbs(home) || filepath.Clean(home) != home {
		return "", "", false
	}
	if q.manifest != "" && q.manifest != v.ManifestSHA256 {
		return "", "", false
	}
	exe, err := os.Executable()
	if err != nil {
		return "", "", false
	}
	exe, err = filepath.EvalSymlinks(exe)
	if err != nil {
		return "", "", false
	}
	root := filepath.Dir(filepath.Dir(exe))
	prefix := filepath.Dir(filepath.Dir(root))
	if root != filepath.Join(prefix, "versions", v.Version+"-"+v.OS+"-"+v.Arch) || exe != filepath.Join(root, "bin", "fleet") ||
		!approvedProviderPrefix(home, prefix, q.manifest) {
		return "", "", false
	}
	current, err := filepath.EvalSymlinks(filepath.Join(prefix, "current"))
	if err != nil || current != root {
		return "", "", false
	}
	adapter, ok := checkedProviderDir(root, q.name, v.ManifestSHA256)
	return adapter, v.ManifestSHA256, ok
}

// A custom prefix must be a private installation in the operator's home
// and have an independently supplied manifest. No caller path is executed.
func approvedProviderPrefix(home, prefix, pin string) bool {
	rel, err := filepath.Rel(home, prefix)
	if err != nil || !filepath.IsLocal(rel) || rel == "." ||
		(pin == "" && rel != filepath.Join(".local", "opt", "fleet")) {
		return false
	}
	for path := filepath.Join(prefix, "versions"); ; path = filepath.Dir(path) {
		st, err := os.Lstat(path)
		if err != nil || !st.IsDir() || !trustedProviderFile(st) {
			return false
		}
		if path == home {
			return true
		}
		if path == filepath.Dir(path) {
			return false
		}
	}
}

func trustedProviderFile(st os.FileInfo) bool {
	owner := st.Sys().(*syscall.Stat_t).Uid
	return (owner == 0 || owner == uint32(os.Getuid())) && st.Mode().Perm()&0022 == 0
}

// Account for every importable file, including unexpected packages and
// bytecode. Walk only fixed directories, not paths supplied by the manifest.
func checkedProviderDir(root, name, manifest string) (string, bool) {
	if _, ok := providerContracts[name]; !ok {
		return "", false
	}
	for _, dir := range []string{root, filepath.Join(root, "adapters")} {
		st, err := os.Lstat(dir)
		if err != nil || !st.IsDir() || !trustedProviderFile(st) {
			return "", false
		}
	}
	file, st, ok := openVersionFile(filepath.Join(root, "manifest.json"), 1<<20)
	if !ok {
		return "", false
	}
	defer file.Close()
	data, err := io.ReadAll(io.LimitReader(file, (1<<20)+1))
	digest := sha256.Sum256(data)
	if err != nil || !trustedProviderFile(st) || int64(len(data)) != st.Size() || hex.EncodeToString(digest[:]) != manifest {
		return "", false
	}
	var index struct {
		Files map[string]versionFile `json:"files"`
	}
	if json.Unmarshal(data, &index) != nil {
		return "", false
	}
	base := "adapters/" + name + "/"
	entry := base + "fleet-" + name + "-cli"
	pkg := base + "fleet_" + name
	if _, ok := index.Files[entry]; !ok {
		return "", false
	}
	if _, ok := index.Files[pkg+"/__init__.py"]; !ok {
		return "", false
	}
	err = filepath.WalkDir(filepath.Join(root, base), func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, err := filepath.Rel(root, path)
		if err != nil {
			return err
		}
		info, err := d.Info()
		if err != nil || !trustedProviderFile(info) {
			return os.ErrPermission
		}
		if d.IsDir() {
			if rel == strings.TrimSuffix(base, "/") || rel == pkg {
				return nil
			}
			return os.ErrPermission
		}
		f, ok := index.Files[rel]
		if !ok || f.Exec == nil || !info.Mode().IsRegular() || !f.checkFile(path, *f.Exec, false) ||
			(rel == entry && !*f.Exec) {
			return os.ErrPermission
		}
		delete(index.Files, rel)
		return nil
	})
	if err != nil {
		return "", false
	}
	for path := range index.Files {
		if strings.HasPrefix(path, base) {
			return "", false
		}
	}
	return filepath.Join(root, entry), true
}

type providerOutput struct {
	buffer   bytes.Buffer
	overflow bool
}

func (w *providerOutput) Write(b []byte) (int, error) {
	if len(b) > (16<<10)-w.buffer.Len() {
		w.overflow = true
		return len(b), nil
	}
	return w.buffer.Write(b)
}

// Use fixed system locations, never the caller's PATH.
const providerPath = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

func providerPython() string {
	for _, dir := range filepath.SplitList(providerPath) {
		p := filepath.Join(dir, "python3")
		if st, err := os.Stat(p); err == nil && st.Mode().IsRegular() && st.Mode().Perm()&0111 != 0 && trustedProviderFile(st) {
			return p
		}
	}
	return ""
}

// There is deliberately no command to authorize a turn in this path.
func readProvider(ctx context.Context, home, adapter string, q providerRequest) ([]byte, bool) {
	python := providerPython()
	if python == "" {
		return nil, false
	}
	args := []string{"-IBS", adapter, "eligibility"}
	if q.target != "" {
		args = append(args, q.target)
	}
	cmd := exec.CommandContext(ctx, python, args...)
	cmd.Env = []string{"HOME=" + home, "PATH=" + providerPath, "LANG=C.UTF-8"}
	if q.profile != "" {
		if !clientProfileName.MatchString(q.profile) {
			return nil, false
		}
		cmd.Env = append(cmd.Env, "FLEET_PROVIDER_PROFILE="+q.profile)
	}
	cmd.Dir = "/"
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.WaitDelay = 2 * time.Second
	cmd.Cancel = func() error {
		err := syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
		if errors.Is(err, syscall.ESRCH) {
			return os.ErrProcessDone
		}
		return err
	}
	var stdout, stderr providerOutput
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr
	err := cmd.Run()
	var exit *exec.ExitError
	if ctx.Err() != nil || !errors.As(err, &exit) || exit.ExitCode() != 1 || stdout.overflow || stderr.overflow || stderr.buffer.Len() != 0 {
		return nil, false
	}
	return stdout.buffer.Bytes(), true
}

func liveProviderReport(ctx context.Context, q providerRequest) (*providerReport, string) {
	home, err := os.UserHomeDir()
	if err != nil {
		return nil, "provider_installation_unconfirmed"
	}
	path, pin, ok := installedProvider(home, q)
	if !ok {
		return nil, "provider_installation_unconfirmed"
	}
	raw, ok := readProvider(ctx, home, path, q)
	if !ok {
		return nil, "provider_read_unconfirmed"
	}
	after, digest, ok := installedProvider(home, q)
	if !ok || after != path || digest != pin {
		return nil, "provider_installation_changed"
	}
	r, ok := parseProviderReport(q.name, raw)
	if !ok {
		return nil, "provider_report_unconfirmed"
	}
	return r, ""
}

func providerDoctor(args []string, out, errOut io.Writer) int {
	if len(args) == 3 && (args[2] == "--help" || args[2] == "-h") {
		fmt.Fprintln(out, providerUsage)
		return 0
	}
	r := result{Version: 1, Command: "doctor provider", Source: "installed_adapter"}
	q, valid := providerArgs(args)
	var code int
	if !valid {
		if !slices.Contains(args, "--json") {
			fmt.Fprintln(errOut, providerUsage)
			return 2
		}
		code = r.fail("invalid_arguments", "", 2)
	} else {
		parent, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
		defer stop()
		ctx, cancel := context.WithTimeout(parent, 50*time.Second)
		defer cancel()
		report, reason := liveProviderReport(ctx, q)
		if reason != "" {
			code = r.fail(reason, "", 5)
		} else {
			code = 3
			r.Data = report
			r.Status = "blocked"
			r.Reasons = []fleet.Reason{{Code: "provider_ineligible"}}
		}
	}
	r.At = time.Now().UTC()
	if json.NewEncoder(out).Encode(r) != nil {
		return 4
	}
	return code
}

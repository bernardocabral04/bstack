package main

import (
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
	"path/filepath"
	"regexp"
	"slices"
	"syscall"
	"time"

	"fleet/internal/jsoncheck"
)

const provisionUsage = `fleet provision preflight
fleet provision run|status|close RUN
fleet provision job status|logs ID

RUN tem 10 algarismos hexadecimais minúsculos. ID é rc32-RUN-job1.
RC34_WIRED_POLICY indica o ficheiro privado do operador. O controlador vem desta instalação,
que tem de ser a fixada em package. A resposta é uma linha JSON.`

const (
	provisionPolicy     = "RC34_WIRED_POLICY"
	provisionController = "scripts/rc34_wired.py"
	// The PATH the coordinator gives to every adapter.
	provisionPath = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
)

var (
	provisionRun = regexp.MustCompile(`^[a-f0-9]{10}$`)
	provisionJob = regexp.MustCompile(`^rc32-[a-f0-9]{10}-job1$`)
	provisionSHA = regexp.MustCompile(`^[a-f0-9]{64}$`)
)

func provisionArgs(a []string) bool {
	switch len(a) {
	case 1:
		return a[0] == "preflight"
	case 2:
		return slices.Contains([]string{"run", "status", "close"}, a[0]) && provisionRun.MatchString(a[1])
	case 3:
		return a[0] == "job" && (a[1] == "status" || a[1] == "logs") && provisionJob.MatchString(a[2])
	}
	return false
}

// provisionCommand replaces this process with the controller of its own installation. The policy pins
// that installation, and every packaged file is compared with the manifest before any script runs.
func provisionCommand(args []string, out, errOut io.Writer) int {
	// The same line and exit codes as the controller.
	refuse := func(code int, status, reason string) int {
		if json.NewEncoder(out).Encode(map[string]any{"version": 1, "status": status, "reason": reason}) != nil {
			return 4
		}
		return code
	}
	if len(args) == 1 && (args[0] == "--help" || args[0] == "-h") {
		fmt.Fprintln(out, provisionUsage)
		return 0
	}
	if !provisionArgs(args) {
		fmt.Fprintln(errOut, provisionUsage)
		return refuse(2, "failed", "invalid_arguments")
	}
	self, err := os.Executable()
	if err != nil {
		return refuse(3, "blocked", "package_required")
	}
	policy := os.Getenv(provisionPolicy)
	root, err := provisionPackage(self, policy)
	if err != nil {
		return refuse(3, "blocked", err.Error())
	}
	python := provisionPython()
	if python == "" {
		return refuse(3, "blocked", "python_missing")
	}
	argv := []string{python, "-E", "-s", "-S", "-B", "-X", "pycache_prefix=/dev/null",
		filepath.Join(root, provisionController)}
	// -I would hide the sibling modules. These flags drop everything else it drops, and no cached bytecode,
	// which the manifest does not cover, is ever read. The process is replaced so signals reach the controller,
	// which removes the lent credentials before it ends.
	_ = syscall.Exec(python, append(argv, args...), provisionEnv(policy))
	return refuse(4, "failed", "controller_unavailable")
}

func provisionEnv(policy string) []string {
	env := []string{provisionPolicy + "=" + policy, "PATH=" + provisionPath, "LANG=C.UTF-8"}
	for _, k := range []string{"HOME", "TMPDIR", "T3CODE_THREAD_ID"} {
		if v := os.Getenv(k); v != "" {
			env = append(env, k+"="+v)
		}
	}
	return env
}

// provisionPackage returns the installation that contains this executable, if it is the one the policy pins.
func provisionPackage(self, policy string) (string, error) {
	self, err := filepath.EvalSymlinks(self)
	root := filepath.Dir(filepath.Dir(self))
	if err != nil || self != filepath.Join(root, "bin/fleet") {
		return "", errors.New("package_required")
	}
	if _, err := os.Lstat(filepath.Join(root, "manifest.json")); err != nil {
		return "", errors.New("package_required")
	}
	path, digest, err := provisionPin(policy, root)
	if err != nil {
		return "", err
	}
	if pinned, err := filepath.EvalSymlinks(path); err != nil || pinned != root {
		return "", errors.New("package_not_this_installation")
	}
	return root, provisionVerify(root, digest)
}

// provisionPin reads only `package`. The controller validates the rest of the file.
func provisionPin(policy, root string) (path, digest string, err error) {
	if !filepath.IsAbs(policy) {
		return "", "", errors.New("policy_missing")
	}
	info, err := os.Lstat(policy)
	if err != nil {
		return "", "", errors.New("policy_missing")
	}
	real, err := filepath.EvalSymlinks(policy)
	if err != nil || real != policy || !info.Mode().IsRegular() || !provisionOwned(info) ||
		info.Mode().Perm()&0o077 != 0 || info.Size() > 256<<10 {
		return "", "", errors.New("policy_insecure")
	}
	if rel, err := filepath.Rel(root, real); err != nil || filepath.IsLocal(rel) {
		return "", "", errors.New("policy_insecure")
	}
	raw, err := os.ReadFile(policy)
	var doc, pin map[string]json.RawMessage
	if err != nil || !jsoncheck.Unique(raw) || json.Unmarshal(raw, &doc) != nil {
		return "", "", errors.New("policy_invalid")
	}
	if json.Unmarshal(doc["package"], &pin) != nil || len(pin) != 2 ||
		json.Unmarshal(pin["path"], &path) != nil || json.Unmarshal(pin["manifestSha256"], &digest) != nil ||
		!filepath.IsAbs(path) || !provisionSHA.MatchString(digest) {
		return "", "", errors.New("policy_invalid")
	}
	return path, digest, nil
}

// provisionVerify compares the whole installation with the pinned manifest. An unlisted file could shadow a
// module, so it is refused too. Bytecode caches are ignored here because the controller never reads them.
func provisionVerify(root, digest string) error {
	mismatch := errors.New("package_mismatch")
	raw, err := os.ReadFile(filepath.Join(root, "manifest.json"))
	if sum := sha256.Sum256(raw); err != nil || hex.EncodeToString(sum[:]) != digest {
		return mismatch
	}
	var manifest struct {
		Files map[string]struct {
			SHA256 string `json:"sha256"`
			Exec   bool   `json:"exec"`
		} `json:"files"`
	}
	if json.Unmarshal(raw, &manifest) != nil {
		return mismatch
	}
	if _, ok := manifest.Files["bin/fleet"]; !ok {
		return mismatch
	}
	if _, ok := manifest.Files[provisionController]; !ok {
		return errors.New("controller_not_packaged")
	}
	seen := 0
	err = filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		info, err := d.Info()
		if err != nil || !provisionOwned(info) || info.Mode().Perm()&0o022 != 0 {
			return mismatch
		}
		if d.IsDir() {
			if d.Name() == "__pycache__" {
				return fs.SkipDir
			}
			return nil
		}
		rel, err := filepath.Rel(root, path)
		if err != nil || !info.Mode().IsRegular() {
			return mismatch
		}
		if rel == "manifest.json" {
			return nil
		}
		want, ok := manifest.Files[filepath.ToSlash(rel)]
		if !ok || want.Exec != (info.Mode().Perm()&0o100 != 0) {
			return mismatch
		}
		seen++
		if got, err := provisionHash(path); err != nil || got != want.SHA256 {
			return mismatch
		}
		return nil
	})
	if err != nil || seen != len(manifest.Files) {
		return mismatch
	}
	return nil
}

func provisionHash(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

func provisionOwned(info fs.FileInfo) bool {
	st, ok := info.Sys().(*syscall.Stat_t)
	return ok && st.Uid == uint32(os.Getuid())
}

// provisionPython finds an interpreter with the 3.11 standard library the controller needs. The policy does
// not pin it: it must belong to root or to this user and nobody else may change it.
func provisionPython() string {
	for _, dir := range filepath.SplitList(provisionPath) {
		path := filepath.Join(dir, "python3")
		real, err := filepath.EvalSymlinks(path)
		if err != nil {
			continue
		}
		info, err := os.Stat(real)
		if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0o022 != 0 {
			continue
		}
		if st, ok := info.Sys().(*syscall.Stat_t); !ok || st.Uid != 0 && st.Uid != uint32(os.Getuid()) {
			continue
		}
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		cmd := exec.CommandContext(ctx, path, "-I", "-S", "-c", "import sys; sys.exit(sys.version_info < (3, 11))")
		cmd.Env = []string{"PATH=" + provisionPath}
		err = cmd.Run()
		cancel()
		if err == nil {
			return path
		}
	}
	return ""
}

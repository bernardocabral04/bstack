package executor

import (
	"bytes"
	"context"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"
)

// Apply the same lexical checks before sending a query and before accessing
// the filesystem. Git administrative paths are never project directories.
func validCheckoutDir(relative string) bool {
	if relative == "" || relative == "." || len(relative) > 4096 ||
		!utf8.ValidString(relative) || strings.IndexFunc(relative, unicode.IsControl) >= 0 ||
		badRelative(relative) || filepath.Clean(relative) != relative || strings.Contains(relative, `\`) {
		return false
	}
	for _, part := range strings.Split(relative, "/") {
		if strings.EqualFold(part, ".git") {
			return false
		}
	}
	return true
}

// VerifiedPoolCheckout is a bounded, local observation of a trusted project.
// The caller must authorize the lookup and recheck the project at dispatch.
// Never pass a Git diagnostic, an origin or a local path back in an error.
func (e *Executor) VerifiedPoolCheckout(ctx context.Context, relative string) (PoolCheckout, error) {
	if ctx == nil || ctx.Err() != nil || !validCheckoutDir(relative) {
		return PoolCheckout{}, errPoolCheckout
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	repo, ok := checkoutRepository(e.home, relative)
	if !ok {
		return PoolCheckout{}, errPoolCheckout
	}
	origin, ok := repo.origin(ctx)
	if !ok {
		return PoolCheckout{}, errPoolCheckout
	}
	head, ok := repo.head(ctx, "HEAD")
	if !ok || !repo.supportedIndex(ctx) {
		return PoolCheckout{}, errPoolCheckout
	}
	status, ok := repo.git(ctx, nil, "status", "--porcelain=v1", "-z", "--untracked-files=normal", "--ignore-submodules=none")
	if !ok || len(status) != 0 {
		return PoolCheckout{}, errPoolCheckout
	}
	// A tag pointing to a commit is not itself a commit. Also fail closed
	// if the checkout, its origin or the tip changed during the inspection.
	if current, ok := checkoutRepository(e.home, relative); !ok || current != repo {
		return PoolCheckout{}, errPoolCheckout
	}
	if after, ok := repo.origin(ctx); !ok || after != origin {
		return PoolCheckout{}, errPoolCheckout
	}
	if after, ok := repo.head(ctx, "HEAD^{commit}"); !ok || after != head || ctx.Err() != nil {
		return PoolCheckout{}, errPoolCheckout
	}
	return PoolCheckout{Dir: relative, Origin: origin, Head: head}, nil
}

type checkoutRepo struct {
	root, admin, common string
}

func checkoutOwned(path string, directory bool) bool {
	st, err := os.Lstat(path)
	return err == nil && poolOwned(st) && st.Mode().Perm()&0022 == 0 &&
		(directory && st.IsDir() || !directory && st.Mode().IsRegular())
}

func checkoutLine(path string) string {
	if !checkoutOwned(path, false) {
		return ""
	}
	f, err := os.OpenFile(path, os.O_RDONLY|poolReadFlags, 0)
	if err != nil {
		return ""
	}
	defer f.Close()
	b, err := io.ReadAll(io.LimitReader(f, 4097))
	if err != nil || len(b) > 4096 {
		return ""
	}
	return strings.TrimSuffix(string(b), "\n")
}

// Discover the nearest repository without letting Git search outside HOME.
// A linked worktree must name a private admin directory under the same HOME,
// and the common repository must point back to this precise worktree.
func checkoutRepository(home, relative string) (checkoutRepo, bool) {
	var repo checkoutRepo
	dir := filepath.Join(home, relative)
	if real, err := filepath.EvalSymlinks(dir); err != nil || real != dir || filepath.Clean(home) != home {
		return repo, false
	}
	for root := dir; root != home; root = filepath.Dir(root) {
		if st, err := os.Lstat(root); err != nil || !st.IsDir() {
			return repo, false
		}
		marker := filepath.Join(root, ".git")
		st, err := os.Lstat(marker)
		if os.IsNotExist(err) {
			continue
		}
		if err != nil {
			return repo, false
		}
		repo = checkoutRepo{root: root, admin: marker, common: marker}
		if !st.IsDir() {
			admin, ok := strings.CutPrefix(checkoutLine(marker), "gitdir: ")
			common := filepath.Dir(filepath.Dir(admin))
			rel, err := filepath.Rel(home, common)
			if !ok || err != nil || badRelative(rel) || !filepath.IsAbs(admin) ||
				filepath.Base(common) != ".git" || filepath.Base(filepath.Dir(admin)) != "worktrees" ||
				!checkoutOwned(filepath.Dir(admin), true) {
				return repo, false
			}
			if real, err := filepath.EvalSymlinks(admin); err != nil || real != admin ||
				checkoutLine(filepath.Join(admin, "commondir")) != "../.." ||
				checkoutLine(filepath.Join(admin, "gitdir")) != marker {
				return repo, false
			}
			repo.admin, repo.common = admin, common
		}
		if _, err := os.Lstat(filepath.Join(repo.common, "commondir")); !os.IsNotExist(err) {
			return repo, false
		}
		// Reading a split index can freshen a shared index's timestamp,
		// even without an optional lock on the per-worktree index.
		entries, err := os.ReadDir(repo.admin)
		if err != nil {
			return repo, false
		}
		for _, entry := range entries {
			if strings.HasPrefix(entry.Name(), "sharedindex.") || entry.Name() == "index.lock" {
				return repo, false
			}
		}
		return repo, checkoutOwned(repo.root, true) && checkoutOwned(repo.common, true) && checkoutOwned(repo.admin, true) &&
			checkoutOwned(filepath.Join(repo.common, "config"), false) &&
			checkoutOwned(filepath.Join(repo.admin, "HEAD"), false) && checkoutOwned(filepath.Join(repo.admin, "index"), false)
	}
	return repo, false
}

type checkoutOutput []byte

func (b *checkoutOutput) Write(p []byte) (int, error) {
	if len(p) > 16<<20-len(*b) {
		return 0, errPoolCheckout
	}
	*b = append(*b, p...)
	return len(p), nil
}

func (r checkoutRepo) git(ctx context.Context, input []byte, args ...string) ([]byte, bool) {
	flags := []string{"--no-optional-locks", "--no-replace-objects", "--no-pager",
		"-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.untrackedCache=false",
		"-c", "core.attributesFile=/dev/null", "-c", "core.excludesFile=/dev/null", "-c", "status.submoduleSummary=false",
		"-c", "submodule.recurse=false"}
	// Read the local config by filename before allowing repository discovery.
	if args[0] != "config" {
		flags = append(flags, "--git-dir="+r.admin, "--work-tree="+r.root, "-C", r.root)
	}
	cmd := exec.CommandContext(ctx, "git", append(flags, args...)...)
	cmd.Dir = "/"
	cmd.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C", "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null",
		"GIT_ATTR_NOSYSTEM=1", "GIT_ALLOW_PROTOCOL=", "GIT_TERMINAL_PROMPT=0", "GIT_NO_LAZY_FETCH=1"}
	cmd.WaitDelay = 250 * time.Millisecond
	if input != nil {
		cmd.Stdin = bytes.NewReader(input)
	}
	var out checkoutOutput
	cmd.Stdout = &out
	if err := cmd.Run(); err != nil || ctx.Err() != nil {
		return nil, false
	}
	return out, true
}

func (r checkoutRepo) origin(ctx context.Context) (string, bool) {
	raw, ok := r.git(ctx, nil, "config", "--file", filepath.Join(r.common, "config"), "--no-includes", "--null", "--list")
	if !ok {
		return "", false
	}
	var origin string
	for len(raw) > 0 {
		var line []byte
		line, raw, ok = bytes.Cut(raw, []byte{0})
		if !ok {
			return "", false
		}
		key, value, _ := strings.Cut(string(line), "\n")
		// Git normalizes section and variable names, but remote names
		// (the subsection) are case-sensitive.
		switch {
		case key == "remote.origin.url":
			m := originURL.FindStringSubmatch(value)
			if origin != "" || m == nil || !(value == "https://"+m[1]+"/"+m[2] ||
				value == "ssh://git@"+m[1]+"/"+m[2] || value == "git@"+m[1]+":"+m[2]) {
				return "", false
			}
			project := strings.TrimSuffix(m[2], ".git")
			if project == "." || badRelative(project) || filepath.Clean(project) != project ||
				strings.Trim(m[1], ".-") != m[1] || strings.Contains(m[1], "..") {
				return "", false
			}
			origin = strings.ToLower(m[1]) + "/" + project
		case key == "core.bare" && !strings.EqualFold(value, "false"),
			key == "core.worktree", key == "core.splitindex", key == "core.sparsecheckout",
			key == "extensions.worktreeconfig", key == "extensions.partialclone",
			strings.HasPrefix(key, "include."), strings.HasPrefix(key, "includeif."),
			strings.HasPrefix(key, "filter."), strings.HasPrefix(key, "url."),
			strings.HasPrefix(key, "remote.") && strings.HasSuffix(key, ".promisor"):
			return "", false
		}
	}
	return origin, origin != ""
}

func (r checkoutRepo) head(ctx context.Context, revision string) (string, bool) {
	raw, ok := r.git(ctx, nil, "rev-parse", "--verify", revision)
	head := strings.TrimSuffix(string(raw), "\n")
	return head, ok && ValidCheckoutHead(head)
}

// Reject gitlinks, conflicts and index bits that could conceal local edits.
// Ignore global LFS settings, but refuse paths that actually request a filter.
func (r checkoutRepo) supportedIndex(ctx context.Context) bool {
	raw, ok := r.git(ctx, nil, "ls-files", "-v", "--stage", "-z", "--full-name")
	if !ok {
		return false
	}
	var names []byte
	for len(raw) > 0 {
		var row []byte
		row, raw, ok = bytes.Cut(raw, []byte{0})
		meta, path, tab := bytes.Cut(row, []byte{'\t'})
		if !ok || !tab || len(path) == 0 || !bytes.HasPrefix(meta, []byte("H ")) ||
			bytes.HasPrefix(meta, []byte("H 160000 ")) || !bytes.HasSuffix(meta, []byte(" 0")) {
			return false
		}
		names = append(append(names, path...), 0)
	}
	attrs, ok := r.git(ctx, names, "check-attr", "--stdin", "-z", "filter")
	return ok && bytes.Equal(attrs, bytes.ReplaceAll(names, []byte{0}, []byte("\x00filter\x00unspecified\x00")))
}

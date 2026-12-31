//go:build unix

package executor

import (
	"bytes"
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func verifiedFixture(t *testing.T, format string) (*Executor, string, string) {
	t.Helper()
	home := dir(t)
	env := gitEnv(home)
	repo := filepath.Join(home, "project")
	sh(t, env, home, "init", "-q", "--template=", "-b", "main", "--object-format="+format, repo)
	write(t, filepath.Join(repo, "sub", "name with spaces"), "one\n")
	write(t, filepath.Join(repo, ".gitignore"), "*.log\n")
	sh(t, env, repo, "add", ".")
	sh(t, env, repo, "commit", "-qm", "base")
	sh(t, env, repo, "remote", "add", "origin", origin)
	e, err := New(Config{Home: home, Inventory: inventory("alfa"), Env: env})
	if err != nil {
		t.Fatal(err)
	}
	return e, repo, sh(t, env, repo, "rev-parse", "HEAD")
}

func requireCheckout(t *testing.T, e *Executor, relative, head string) {
	t.Helper()
	got, err := e.VerifiedPoolCheckout(context.Background(), relative)
	if head == "" {
		if got != (PoolCheckout{}) || err != errPoolCheckout {
			t.Errorf("expected a refusal without details, got %+v, %v", got, err)
		}
		return
	}
	want := PoolCheckout{Dir: relative, Origin: "example.invalid/equipa/projeto", Head: head}
	if err != nil || got != want {
		t.Fatalf("got %+v, %v, want %+v", got, err, want)
	}
}

func TestVerifiedPoolCheckoutFormatsAndIndex(t *testing.T) {
	for _, format := range []string{"sha1", "sha256"} {
		t.Run(format, func(t *testing.T) {
			e, repo, head := verifiedFixture(t, format)
			index := filepath.Join(repo, ".git", "index")
			write(t, filepath.Join(repo, "ignored.log"), "ignored")
			// A stale stat entry forces a refresh in a normal git status.
			if err := os.Chtimes(filepath.Join(repo, "sub", "name with spaces"), time.Unix(1, 0), time.Unix(1, 0)); err != nil {
				t.Fatal(err)
			}
			before, err := os.Stat(index)
			if err != nil {
				t.Fatal(err)
			}
			b, err := os.ReadFile(index)
			if err != nil {
				t.Fatal(err)
			}
			for _, url := range []string{origin, "https://EXAMPLE.INVALID/equipa/projeto", "ssh://git@example.invalid/equipa/projeto.git"} {
				sh(t, e.env, repo, "remote", "set-url", "origin", url)
				requireCheckout(t, e, "project", head)
				requireCheckout(t, e, "project/sub", head)
			}
			after, err := os.Stat(index)
			if err != nil || !os.SameFile(before, after) || !before.ModTime().Equal(after.ModTime()) {
				t.Fatalf("index metadata changed: %v", err)
			}
			if a, err := os.ReadFile(index); err != nil || !bytes.Equal(a, b) {
				t.Fatal("index changed")
			}
		})
	}
}

func TestVerifiedPoolCheckoutRefusesPathsAndOrigins(t *testing.T) {
	e, repo, _ := verifiedFixture(t, "sha1")
	if err := os.Symlink(repo, filepath.Join(e.home, "linked")); err != nil {
		t.Fatal(err)
	}
	for _, rel := range []string{"", ".", repo, "./project", "project/", "../project", "project/../project", "project//sub",
		"project/.git", "project/.git/objects", "linked/sub", "project/sub/name with spaces", "absent", "project\x00", "\xff"} {
		requireCheckout(t, e, rel, "")
	}
	for _, url := range []string{"https://user:pass@example.invalid/x", "file:///test", "https://example.invalid/../x",
		"https://example.invalid/to//x", "https://example.invalid/projeto.git?key=private", "git@example.invalid:.git",
		"https://example.invalid:project", "git@example.invalid/project"} {
		sh(t, e.env, repo, "remote", "set-url", "origin", url)
		requireCheckout(t, e, "project", "")
	}
	sh(t, e.env, repo, "remote", "set-url", "origin", origin)
	sh(t, e.env, repo, "remote", "set-url", "--add", "origin", "https://other.invalid/project")
	requireCheckout(t, e, "project", "")
	sh(t, e.env, repo, "remote", "remove", "origin")
	requireCheckout(t, e, "project", "")
	sh(t, e.env, repo, "remote", "add", "Origin", origin)
	requireCheckout(t, e, "project", "")
}

func TestVerifiedPoolCheckoutRefusesChanges(t *testing.T) {
	for _, kind := range []string{"staged", "modified", "untracked", "skip-worktree", "assume-unchanged", "gitlink", "filter", "redirect", "include"} {
		t.Run(kind, func(t *testing.T) {
			e, repo, head := verifiedFixture(t, "sha1")
			git := func(args ...string) { sh(t, e.env, repo, args...) }
			switch kind {
			case "gitlink":
				git("update-index", "--add", "--cacheinfo", "160000,"+head+",nested")
				git("commit", "-qm", "gitlink")
			case "filter":
				write(t, filepath.Join(repo, ".gitattributes"), "* filter=lfs\n")
				git("add", ".gitattributes")
				git("commit", "-qm", "filtered")
			case "redirect":
				git("config", "core.worktree", repo)
			case "include":
				git("config", "include.path", "other")
			case "untracked":
				write(t, filepath.Join(repo, "new"), "untracked")
			default:
				if kind == "skip-worktree" || kind == "assume-unchanged" {
					git("update-index", "--"+kind, ".gitignore")
				}
				write(t, filepath.Join(repo, ".gitignore"), "changed")
				if kind == "staged" {
					git("add", ".gitignore")
				}
			}
			requireCheckout(t, e, "project/sub", "")
		})
	}
}

func TestVerifiedPoolCheckoutWorktree(t *testing.T) {
	e, repo, head := verifiedFixture(t, "sha1")
	linked := filepath.Join(e.home, "trees", "copy")
	sh(t, e.env, repo, "worktree", "add", "--detach", "-q", linked, "HEAD")
	requireCheckout(t, e, "trees/copy/sub", head)
	outside := *e
	outside.home = filepath.Dir(linked)
	requireCheckout(t, &outside, "copy", "")
	write(t, filepath.Join(repo, ".git", "worktrees", "copy", "gitdir"), filepath.Join(e.home, "other/.git")+"\n")
	requireCheckout(t, e, "trees/copy", "")
}

func TestVerifiedPoolCheckoutAdmin(t *testing.T) {
	for _, kind := range []string{"symlink", "bare", "lock", "split", "tag"} {
		t.Run(kind, func(t *testing.T) {
			e, repo, _ := verifiedFixture(t, "sha1")
			admin := filepath.Join(repo, ".git")
			switch kind {
			case "symlink":
				other := filepath.Join(e.home, "config")
				cfg := filepath.Join(admin, "config")
				if err := os.Rename(cfg, other); err != nil {
					t.Fatal(err)
				}
				if err := os.Symlink(other, cfg); err != nil {
					t.Fatal(err)
				}
			case "bare":
				sh(t, e.env, repo, "config", "core.bare", "true")
			case "lock":
				write(t, filepath.Join(admin, "index.lock"), "")
			case "split":
				sh(t, e.env, repo, "update-index", "--split-index")
			case "tag":
				sh(t, e.env, repo, "tag", "-a", "-m", "tag", "test")
				write(t, filepath.Join(admin, "HEAD"), sh(t, e.env, repo, "rev-parse", "refs/tags/test")+"\n")
			}
			requireCheckout(t, e, "project", "")
		})
	}
}

func TestVerifiedPoolCheckoutDetectsOriginChange(t *testing.T) {
	e, repo, _ := verifiedFixture(t, "sha1")
	git, err := exec.LookPath("git")
	if err != nil {
		t.Fatal(err)
	}
	// Simulate an operator changing the remote while status is running.
	wrapper := filepath.Join(e.home, "git")
	write(t, wrapper, "#!/bin/sh\nfor arg do\nif [ \"$arg\" = status ]; then\n"+
		"'"+git+"' -C '"+repo+"' remote set-url origin https://other.invalid/new.git || exit 1\nfi\ndone\nexec '"+git+"' \"$@\"\n")
	if err := os.Chmod(wrapper, 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", e.home)
	requireCheckout(t, e, "project", "")
	if cfg, err := os.ReadFile(filepath.Join(repo, ".git", "config")); err != nil ||
		!bytes.Contains(cfg, []byte("https://other.invalid/new.git")) {
		t.Fatal("origin never changed")
	}
}

func TestVerifiedPoolCheckoutNoGitEffects(t *testing.T) {
	e, repo, head := verifiedFixture(t, "sha1")
	marker := filepath.Join(e.home, "ran")
	writer := filepath.Join(e.home, "effect")
	write(t, writer, "#!/bin/sh\n: > '"+marker+"'\nexit 1\n")
	if err := os.Chmod(writer, 0700); err != nil {
		t.Fatal(err)
	}
	sh(t, e.env, repo, "config", "core.fsmonitor", writer)
	write(t, filepath.Join(e.home, "gitconfig"), "[filter \"lfs\"]\n clean = "+writer+"\n[core]\n worktree = /wrong\n")
	for key, value := range map[string]string{
		"GIT_DIR": "/invalid", "GIT_WORK_TREE": "/", "GIT_INDEX_FILE": "/invalid",
		"GIT_CONFIG_GLOBAL": filepath.Join(e.home, "gitconfig"), "GIT_CONFIG_COUNT": "1",
		"GIT_CONFIG_KEY_0": "core.worktree", "GIT_CONFIG_VALUE_0": "/invalid",
		"GIT_TRACE": marker, "GIT_EXTERNAL_DIFF": writer,
	} {
		t.Setenv(key, value)
		e.env = append(e.env, key+"="+value)
	}
	requireCheckout(t, e, "project", head)
	write(t, filepath.Join(repo, ".git", "info", "attributes"), "* filter=test\n")
	write(t, filepath.Join(repo, ".gitignore"), "modified\n")
	config := filepath.Join(repo, ".git", "config")
	b, err := os.ReadFile(config)
	if err != nil {
		t.Fatal(err)
	}
	write(t, config, string(b)+"\n[filter \"test\"]\n clean = "+writer+"\n process = "+writer+"\n")
	requireCheckout(t, e, "project", "")
	if _, err := os.Lstat(marker); !os.IsNotExist(err) {
		t.Fatal("git launched an external command or wrote a trace")
	}
}

func TestVerifiedPoolCheckoutDeadline(t *testing.T) {
	e, _, _ := verifiedFixture(t, "sha1")
	wrapper := filepath.Join(e.home, "git")
	write(t, wrapper, "#!/bin/sh\nexec /bin/sleep 10\n")
	if err := os.Chmod(wrapper, 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", e.home)
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()
	start := time.Now()
	got, err := e.VerifiedPoolCheckout(ctx, "project")
	if err != errPoolCheckout || got != (PoolCheckout{}) || ctx.Err() == nil || time.Since(start) > 2*time.Second {
		t.Fatalf("deadline not enforced: %v, %v", err, ctx.Err())
	}
	if _, err := e.VerifiedPoolCheckout(ctx, "project"); err != errPoolCheckout {
		t.Fatal("accepted cancelled context")
	}
	for _, n := range []int{39, 41, 52, 63, 65} {
		if ValidCheckoutHead(strings.Repeat("a", n)) {
			t.Errorf("accepted %d hex characters", n)
		}
	}
}

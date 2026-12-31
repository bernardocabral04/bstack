package control

import (
	"os"
	"path/filepath"
	"syscall"
	"testing"
)

func TestOfficialAdapterRefusesUnapprovedNeighbours(t *testing.T) {
	write := func(t *testing.T, path string, mode os.FileMode) {
		t.Helper()
		if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte("# synthetic\n"), mode); err != nil {
			t.Fatal(err)
		}
	}
	// The launcher and its package, in a folder of their own.
	build := func(t *testing.T, launcher, pkg string) (string, string) {
		t.Helper()
		dir, err := filepath.EvalSymlinks(t.TempDir())
		if err != nil {
			t.Fatal(err)
		}
		exe := filepath.Join(dir, launcher)
		write(t, exe, 0700)
		for _, name := range []string{"__init__.py", "protocol.py"} {
			write(t, filepath.Join(dir, pkg, name), 0600)
		}
		return dir, exe
	}
	uv := map[string]bool{"fleet-openai": true, "fleet-anthropic": true}
	for launcher, pkg := range map[string]string{
		"fleet-openai": "fleet_openai", "fleet-openai-cli": "fleet_openai", ardiaLauncher: "fleet_openai",
		"fleet-anthropic": "fleet_anthropic", "fleet-anthropic-cli": "fleet_anthropic",
	} {
		t.Run(launcher, func(t *testing.T) {
			dir, exe := build(t, launcher, pkg)
			clean, err := AdapterDigest(exe)
			if err != nil {
				t.Fatal(err)
			}
			same := func(what string) {
				t.Helper()
				if got, err := AdapterDigest(exe); err != nil || got != clean {
					t.Fatal(what, got, err)
				}
			}
			for _, name := range []string{"README.md", "notes/plan.txt", "other-tool", "other.lock", "uv.lock", "libother.dylib",
				".venv/lib/site.py", ".hidden.py", "tests/test_x.py", "__pycache__/json.cpython-312.pyc",
				pkg + "/__pycache__/protocol.cpython-312.pyc", pkg + "/tests/test_x.py", pkg + "/data/prices.json"} {
				write(t, filepath.Join(dir, name), 0600)
			}
			for _, link := range [][2]string{{"missing", "dangling"}, {"notes", "linked"}} {
				if err := os.Symlink(link[0], filepath.Join(dir, link[1])); err != nil {
					t.Fatal(err)
				}
			}
			same("unrelated files")
			if !uv[launcher] {
				write(t, exe+".lock", 0600)
				same("a lock that nothing reads")
			}

			for _, name := range []string{"extra.py", "extra.pyc", "extra.abi3.so", "extra/__init__.py", "extra/module.py",
				"extra/native.so", "extra/deep/er/module.py", pkg + "/protocol/__init__.py", pkg + "/protocol.abi3.so",
				pkg + "/extra.pyc"} {
				dir, exe := build(t, launcher, pkg)
				write(t, filepath.Join(dir, name), 0600)
				if got, err := AdapterDigest(exe); err == nil {
					t.Error("accepted", name, got)
				}
			}
		})
	}
	for launcher := range uv {
		plants := map[string]func(string) error{
			"file":      func(path string) error { return os.WriteFile(path, nil, 0600) },
			"directory": func(path string) error { return os.Mkdir(path, 0700) },
			"dangling":  func(path string) error { return os.Symlink("missing", path) },
			"fifo":      func(path string) error { return syscall.Mkfifo(path, 0600) },
		}
		for kind, plant := range plants {
			_, exe := build(t, launcher, map[string]string{"fleet-openai": "fleet_openai", "fleet-anthropic": "fleet_anthropic"}[launcher])
			if err := plant(exe + ".lock"); err != nil {
				t.Fatal(err)
			}
			if got, err := AdapterDigest(exe); err == nil {
				t.Error("accepted a lock", launcher, kind, got)
			}
		}
	}
	links := map[string]func(string) error{
		"code elsewhere": func(dir string) error {
			write(t, filepath.Join(filepath.Dir(dir), "elsewhere", "module.py"), 0600)
			return os.Symlink("../elsewhere", filepath.Join(dir, "extra"))
		},
		"loop": func(dir string) error { return os.Symlink("extra", filepath.Join(dir, "extra")) },
	}
	for name, link := range links {
		dir, exe := build(t, "fleet-openai-cli", "fleet_openai")
		if err := link(dir); err != nil {
			t.Fatal(err)
		}
		if got, err := AdapterDigest(exe); err == nil {
			t.Error("accepted a link", name, got)
		}
	}
	// Only the official cloud drivers have this rule.
	dir, exe := build(t, "other-driver", "other_driver")
	before, err := AdapterDigest(exe)
	if err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(dir, "extra.py"), 0600)
	write(t, exe+".lock", 0600)
	if got, err := AdapterDigest(exe); err != nil || got != before {
		t.Fatal("another program changed", got, err)
	}
}

package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"syscall"
)

const continuityUsage = "fleet continuity save|watch|verify|restore|handoff|follow|migrate|serve --policy CAMINHO"

func continuityCommand(args []string, out, errOut io.Writer) int {
	if len(args) == 1 && (args[0] == "--help" || args[0] == "-h") {
		fmt.Fprintln(out, continuityUsage)
		return 0
	}
	if len(args) != 3 || !slices.Contains([]string{"save", "watch", "verify", "restore", "handoff", "follow", "migrate", "serve"}, args[0]) || args[1] != "--policy" || !filepath.IsAbs(args[2]) {
		fmt.Fprintln(errOut, continuityUsage)
		return 2
	}
	blocked := func(reason string) int {
		if json.NewEncoder(out).Encode(map[string]any{"version": 1, "status": "blocked", "reason": reason}) != nil {
			return 4
		}
		return 3
	}
	self, err := os.Executable()
	if err != nil {
		return blocked("package_required")
	}
	root, err := provisionPackage(self, args[2])
	if err != nil {
		return blocked(err.Error())
	}
	script := filepath.Join(root, "scripts/continuity/controller.py")
	if _, err = os.Stat(script); err != nil {
		return blocked("controller_not_packaged")
	}
	python := provisionPython()
	if python == "" {
		return blocked("python_missing")
	}
	argv := []string{python, "-I", "-S", "-B", "-X", "pycache_prefix=/dev/null", script, args[0], args[2]}
	_ = syscall.Exec(python, argv, []string{"HOME=" + os.Getenv("HOME"), "LANG=C.UTF-8", "PATH=" + provisionPath})
	return blocked("controller_unavailable")
}

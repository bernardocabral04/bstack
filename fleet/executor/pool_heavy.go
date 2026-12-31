package executor

import (
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

var playwrightWorkers = regexp.MustCompile(`(?m)^[^/\n]*\bworkers[[:blank:]]*:`)

// Only inspect known executable positions. Never reinterpret filenames,
// shell strings or data belonging to an unrelated program.
func playwrightTestIndex(args []string) int {
	i := 0
	if len(args) > 0 && filepath.Base(args[0]) == "nice" {
		i++
		if len(args) > 2 && args[1] == "-n" {
			if _, err := strconv.Atoi(args[2]); err != nil {
				return -1
			}
			i += 2
		}
		if i < len(args) && args[i] == "--" {
			i++
		}
	}
	if i+1 >= len(args) {
		return -1
	}
	switch filepath.Base(args[i]) {
	case "node":
		i++
		if !strings.HasSuffix(args[i], "/playwright/cli.js") && !strings.HasSuffix(args[i], "/@playwright/test/cli.js") {
			return -1
		}
	case "npx", "bunx":
		i++
		if args[i] != "playwright" {
			return -1
		}
	case "pnpm":
		i++
		if args[i] == "exec" {
			i++
		}
		if i >= len(args) || args[i] != "playwright" {
			return -1
		}
	case "playwright":
	default:
		return -1
	}
	if i+1 < len(args) && args[i+1] == "test" {
		return i + 1
	}
	return -1
}

// The installed heavy launcher normally sees the Playwright CLI and caps its
// default worker count. Our pipe deliberately hides argv from that launcher,
// so preserve its default here without overriding explicit CLI/config values.
func heavyPoolArgs(dir string, args []string) []string {
	idx := playwrightTestIndex(args)
	if idx < 0 {
		return args
	}
	config := ""
	for i := idx + 1; i < len(args); i++ {
		a := args[i]
		switch {
		case strings.HasPrefix(a, "--workers"), strings.HasPrefix(a, "-j"):
			return args
		case (a == "-c" || a == "--config") && i+1 < len(args):
			config = args[i+1]
		case strings.HasPrefix(a, "--config="):
			config = strings.TrimPrefix(a, "--config=")
		}
	}
	if !filepath.IsAbs(config) {
		config = filepath.Join(dir, config)
	}
	if config == "" {
		config = "."
	}
	if st, err := os.Stat(config); err == nil && st.IsDir() {
		for _, ext := range []string{"cjs", "cts", "js", "mjs", "mts", "ts"} {
			path := filepath.Join(config, "playwright.config."+ext)
			if st, err := os.Stat(path); err == nil && st.Mode().IsRegular() {
				config = path
				break
			}
		}
	}
	if st, err := os.Stat(config); err == nil && st.Mode().IsRegular() {
		f, err := os.OpenFile(config, os.O_RDONLY|poolReadFlags, 0)
		if err == nil {
			defer f.Close()
			data, err := io.ReadAll(io.LimitReader(f, 1<<20))
			if err == nil && playwrightWorkers.Match(data) {
				return args
			}
		}
	}
	return slices.Insert(slices.Clone(args), idx+1, "--workers=2")
}

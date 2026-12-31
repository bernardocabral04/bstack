package main

import (
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"syscall"
	"time"

	"fleet/internal/jsoncheck"
)

const patchUsage = `fleet patch check --repo PASTA --revision COMMIT [--path CÓDIGO] [--new CÓDIGO] [--test TESTE] [--new-test TESTE] --out NOVA_PASTA [--json] < proposta.diff
  Indica o commit completo e pelo menos um ficheiro de código. Repete uma opção por ficheiro.
  Usa --path e --test para ficheiros existentes, --new e --new-test para ficheiros novos.
  Grava a proposta conferida fora de repositórios, sem alterar o projeto nem executar o código.
  A resposta é JSON. O código 3 exige revisão humana. O código 2 indica recusa.`

// Ship the same checker that the offline laboratory exercises. A checkout
// or a provider session is never used to find the program to run.
//
//go:embed review_patch.py
var patchChecker string

func patchCommand(args []string, in io.Reader, out io.Writer) int {
	if len(args) == 1 && helpFlag(args[0]) || len(args) == 2 && args[0] == "check" && helpFlag(args[1]) {
		fmt.Fprintln(out, patchUsage)
		return 0
	}
	refuse := func(reason string) int {
		if json.NewEncoder(out).Encode(map[string]any{
			"version": 1, "status": "refused", "reason": reason, "humanReviewRequired": true, "verified": false,
		}) != nil {
			return 4
		}
		return 2
	}
	if len(args) == 0 || args[0] != "check" {
		return refuse("arguments_invalid")
	}
	// Reject duplicate destinations, revisions and repositories before reading
	// stdin. A last-wins parser could check a different base than the one shown.
	seen := map[string]bool{}
	argv := []string{"-IBS", "-X", "utf8", "-c", patchChecker}
	for rest := args[1:]; len(rest) > 0; {
		flag := rest[0]
		if seen[flag] && flag != "--path" && flag != "--test" && flag != "--new" && flag != "--new-test" {
			return refuse("arguments_invalid")
		}
		seen[flag] = true
		switch flag {
		case "--json":
			rest = rest[1:]
		case "--repo", "--revision", "--path", "--test", "--new", "--new-test", "--out":
			if len(rest) < 2 || rest[1] == "" || rest[1][0] == '-' {
				return refuse("arguments_invalid")
			}
			argv = append(argv, rest[0], rest[1])
			rest = rest[2:]
		default:
			return refuse("arguments_invalid")
		}
	}
	if !seen["--repo"] || !seen["--revision"] || !(seen["--path"] || seen["--new"]) || !seen["--out"] {
		return refuse("arguments_invalid")
	}
	python := provisionPython()
	if python == "" {
		return refuse("python_missing")
	}
	parent, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	ctx, cancel := context.WithTimeout(parent, 3*time.Minute)
	defer cancel()
	cmd := exec.CommandContext(ctx, python, argv...)
	cmd.Env = []string{"PATH=/usr/bin:/bin", "TMPDIR=" + os.TempDir(), "LANG=C.UTF-8"}
	cmd.Stdin = in
	// Let Python leave its TemporaryDirectory and close the isolated Git
	// process before CommandContext escalates to killing the checker.
	cmd.Cancel = func() error { return cmd.Process.Signal(os.Interrupt) }
	cmd.WaitDelay = 5 * time.Second
	output, err := cmd.Output()
	var exit *exec.ExitError
	if !errors.As(err, &exit) || ctx.Err() != nil {
		return refuse("check_unconfirmed")
	}
	code := exit.ExitCode()
	if !patchOutcome(code, output) {
		return refuse("check_unconfirmed")
	}
	if n, err := out.Write(output); err != nil || n != len(output) {
		return 4
	}
	return code
}

// Never let an omitted, null or duplicated decision become an implicit false.
func patchOutcome(code int, output []byte) bool {
	var doc map[string]json.RawMessage
	if !jsoncheck.Unique(output) || json.Unmarshal(output, &doc) != nil ||
		string(doc["version"]) != "1" || string(doc["humanReviewRequired"]) != "true" || string(doc["verified"]) != "false" {
		return false
	}
	if code == 2 {
		var reason string
		return len(doc) == 5 && string(doc["status"]) == `"refused"` &&
			json.Unmarshal(doc["reason"], &reason) == nil && reason != ""
	}
	if code != 3 || string(doc["status"]) != `"review_required"` {
		return false
	}
	for _, field := range []string{"providerVerified", "approved", "executed", "canSend"} {
		if string(doc[field]) != "false" {
			return false
		}
	}
	return true
}

func helpFlag(s string) bool { return s == "--help" || s == "-h" }

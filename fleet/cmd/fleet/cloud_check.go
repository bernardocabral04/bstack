package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"syscall"
	"time"
)

const cloudCheckUsage = `fleet cloud-check status | run PROJETO | finish PROJETO [--manifest-sha256 HEX]
  Corre os testes autorizados de um projeto numa sessão isolada da Anthropic, dentro dos limites de ~/.config/fleet/cloud-checks.json.
  Código 0: passou. 1: falhou. 2: recusou ou ainda não há resposta. 3: há uma máquina própria livre. finish nunca envia.`

var cloudCheckProject = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,40}$`)

// Give the adapter time to make the repository writable again after a signal.
const cloudCheckGrace = 2 * time.Minute

func cloudCheckArgs(args []string) ([]string, string, bool) {
	pin := ""
	if n := len(args); n >= 2 && args[n-2] == "--manifest-sha256" {
		if pin = args[n-1]; !providerManifestPin.MatchString(pin) {
			return nil, "", false
		}
		args = args[:n-2]
	}
	ok := len(args) == 1 && args[0] == "status" ||
		len(args) == 2 && (args[0] == "run" || args[0] == "finish") && cloudCheckProject.MatchString(args[1])
	return args, pin, ok
}

// The policy that allows a send is read by the adapter. Here only the program
// is chosen, and it is always the one of this very package.
func cloudCheck(args []string, out, errOut io.Writer) int {
	return packagedCloud("cloud-check", cloudCheckUsage, cloudCheckArgs, args, out, errOut)
}

func packagedCloud(command, usage string, parse func([]string) ([]string, string, bool), args []string, out, errOut io.Writer) int {
	if len(args) == 1 && helpFlag(args[0]) {
		fmt.Fprintln(out, usage)
		return 0
	}
	refuse := func(reason string) int {
		if json.NewEncoder(out).Encode(map[string]string{"status": "blocked", "reason": reason}) != nil {
			return 4
		}
		return 2
	}
	args, pin, ok := parse(args)
	if !ok {
		fmt.Fprintln(errOut, usage)
		return refuse("arguments_invalid")
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return refuse("installation_unconfirmed")
	}
	cli, _, ok := installedProvider(home, providerRequest{name: "anthropic", manifest: pin})
	exe, err := os.Executable()
	if !ok || err != nil {
		return refuse("installation_unconfirmed")
	}
	python := providerPython()
	if python == "" {
		return refuse("python_missing")
	}
	// The entry for browser targets. The manifest check above covered it too.
	entry := filepath.Join(filepath.Dir(cli), "fleet-anthropic")
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
	defer stop()
	cmd := exec.CommandContext(ctx, python, append([]string{"-IBS", entry, command}, args...)...)
	cmd.Env = []string{"HOME=" + home, "PATH=" + providerPath, "LANG=C.UTF-8", "FLEET_CLI=" + exe}
	for _, name := range []string{"USER", "TMPDIR", "T3CODE_THREAD_ID", "FLEET_ANTHROPIC_CONFIG", "SSH_AUTH_SOCK"} {
		if v := os.Getenv(name); v != "" {
			cmd.Env = append(cmd.Env, name+"="+v)
		}
	}
	cmd.Dir = home
	cmd.Stdout, cmd.Stderr = out, errOut
	// Its own group, so that a terminal does not interrupt the adapter twice.
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Cancel = func() error { return cmd.Process.Signal(syscall.SIGTERM) }
	cmd.WaitDelay = cloudCheckGrace
	err = cmd.Run()
	var exit *exec.ExitError
	switch {
	case err == nil:
		return 0
	case cmd.ProcessState != nil && cmd.ProcessState.Exited():
		return cmd.ProcessState.ExitCode()
	case errors.As(err, &exit):
		if command == "cloud-check" {
			fmt.Fprintln(errOut, "cloud-check interrompido. Corre finish antes de voltar a usar run.")
		}
		return 2
	}
	return refuse("adapter_not_started")
}

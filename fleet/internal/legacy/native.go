package legacy

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sync/atomic"

	"fleet/executor"
	"fleet/internal/fleet"
)

// ModeEnv explicitly selects the executor. Active Fleet inventories use Go.
const ModeEnv = "FLEET_EXECUTOR"

// InventoryEnv names a JSON file in the executor inventory contract. The
// native mode reads it when no loader was registered with Configure.
const InventoryEnv = "FLEET_EXECUTOR_INVENTORY"

var loader atomic.Pointer[func() (executor.Inventory, error)]

// Configure registers the inventory loader of the native mode. It takes
// precedence over InventoryEnv. Passing nil removes it.
func Configure(load func() (executor.Inventory, error)) {
	if load == nil {
		loader.Store(nil)
		return
	}
	loader.Store(&load)
}

// Native reports which executor would run with the current configuration.
func Native() (bool, error) {
	native, _, err := selectMode()
	return native, err
}

func selectMode() (bool, *fleet.Inventory, error) {
	switch mode := os.Getenv(ModeEnv); mode {
	case "":
		if loader.Load() != nil || os.Getenv(InventoryEnv) != "" {
			return true, nil, nil
		}
		home, err := os.UserHomeDir()
		if err != nil {
			return false, nil, err
		}
		inv, err := fleet.ActiveInventory(home)
		return inv != nil, inv, err
	case "agent-home":
		return false, nil, nil
	case "native":
		return true, nil, nil
	default:
		return false, nil, fmt.Errorf("%s=%q inválido. Usa agent-home ou native.", ModeEnv, mode)
	}
}

func inventory() (executor.Inventory, error) {
	if load := loader.Load(); load != nil {
		return (*load)()
	}
	path := os.Getenv(InventoryEnv)
	if path == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return executor.Inventory{}, err
		}
		inv, err := fleet.Live(home)
		if err != nil {
			return executor.Inventory{}, err
		}
		return inv.ExecutionInventory()
	}
	if !filepath.IsAbs(path) {
		return executor.Inventory{}, fmt.Errorf("%s tem de ser um caminho absoluto.", InventoryEnv)
	}
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() {
		return executor.Inventory{}, errors.New("o inventário do executor não é um ficheiro regular")
	}
	f, err := os.Open(path)
	if err != nil {
		return executor.Inventory{}, err
	}
	defer f.Close()
	return executor.DecodeInventory(f)
}

func runNative(selected *fleet.Inventory, args []string, in io.Reader, out, errOut io.Writer) int {
	var inv executor.Inventory
	var err error
	if selected != nil {
		inv, err = selected.ExecutionInventory()
	} else {
		inv, err = inventory()
	}
	if err == nil {
		err = inv.Validate()
	}
	var e *executor.Executor
	if err == nil {
		worker, workerErr := fleet.RemoteWorker(false)
		if workerErr != nil {
			fmt.Fprintln(errOut, workerErr)
			return 2
		}
		cfg := executor.Config{Inventory: inv, RemoteWorker: worker}
		e, err = executor.New(cfg)
	}
	if err != nil {
		fmt.Fprintf(errOut, "fleet: %v\n", err)
		return 1
	}
	if len(args) == 1 && args[0] == "worker" {
		return e.Serve(in, out, errOut)
	}
	return e.Main(args, in, out, errOut)
}

// Worker is a one-shot protocol endpoint, with no listener or fallback.
func Worker(in io.Reader, out, errOut io.Writer) int {
	return runNative(nil, []string{"worker"}, in, out, errOut)
}

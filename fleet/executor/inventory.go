package executor

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"regexp"
	"strings"
)

// Limits are the admission limits of one machine. The JSON names match the
// `limits` object of the Agent Home inventory.
type Limits struct {
	ReserveGiB  float64 `json:"reserve_gib"`
	FreeDiskGiB float64 `json:"free_disk_gib"`
	LoadPerCPU  float64 `json:"load_per_cpu"`
	Jobs        int     `json:"jobs"`
}

// Machine is the part of an inventory entry the executor needs.
type Machine struct {
	Environment string `json:"environment,omitempty"`
	// Host is the short host name. The worker reports it in `status`.
	Host string `json:"host"`
	// SSH is the destination given to ssh after `--`.
	SSH string `json:"ssh"`
	// Only the Fleet-owned inventory can select a separate transfer route.
	// The legacy executor JSON contract cannot enable this option.
	TransferSSH string `json:"-"`
	Limits      Limits `json:"limits"`
}

// Inventory is the consumption contract between the inventory import and the
// executor. The importer resolves the local identity, so Local is already
// the name of this machine or empty when it is not registered.
type Inventory struct {
	// Standalone uses private Fleet records. A migrated inventory shares the old records.
	Standalone bool               `json:"-"`
	Machines   map[string]Machine `json:"machines"`
	// Local names this machine. Empty means it is not in the inventory, and
	// every command refuses to run.
	Local string `json:"local,omitempty"`
	// Heavy names the machine whose jobs go through ~/.local/bin/heavy.
	// Empty means no machine uses it.
	Heavy string `json:"heavy,omitempty"`
}

var machineName = regexp.MustCompile(`^[a-z0-9][a-z0-9-]*$`)
var sshAlias = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._-]{0,252}$`)

// ErrInventory reports an inventory that breaks the contract.
var ErrInventory = errors.New("inventário do executor inválido")

// Validate checks the contract. It does not check that the hosts answer.
func (i Inventory) Validate() error {
	if len(i.Machines) == 0 {
		return fmt.Errorf("%w: sem máquinas", ErrInventory)
	}
	hosts := map[string]bool{}
	for name, m := range i.Machines {
		switch {
		case name == "local" || !machineName.MatchString(name):
			return fmt.Errorf("%w: nome %q", ErrInventory, name)
		case m.Host == "" || hosts[m.Host]:
			return fmt.Errorf("%w: host em falta ou repetido em %s", ErrInventory, name)
		case m.SSH == "" || m.SSH[0] == '-':
			return fmt.Errorf("%w: destino SSH inválido em %s", ErrInventory, name)
		case m.TransferSSH != "" && (!i.Standalone || m.Environment == "" ||
			!sshAlias.MatchString(m.SSH) || !sshAlias.MatchString(m.TransferSSH) || strings.EqualFold(m.SSH, m.TransferSSH)):
			return fmt.Errorf("%w: destinos SSH de execução e transferência inválidos em %s", ErrInventory, name)
		case m.Limits.Jobs <= 0 || m.Limits.LoadPerCPU <= 0 || m.Limits.ReserveGiB < 0 || m.Limits.FreeDiskGiB < 0:
			return fmt.Errorf("%w: limites de %s", ErrInventory, name)
		}
		hosts[m.Host] = true
	}
	for _, name := range []string{i.Local, i.Heavy} {
		if _, ok := i.Machines[name]; name != "" && !ok {
			return fmt.Errorf("%w: %q fora das máquinas", ErrInventory, name)
		}
	}
	return nil
}

// DecodeInventory reads one inventory in the contract format and validates it.
// Unknown fields are ignored, so an Agent Home entry can be passed as it is.
func DecodeInventory(r io.Reader) (Inventory, error) {
	var inv Inventory
	dec := json.NewDecoder(io.LimitReader(r, 1<<20))
	if err := dec.Decode(&inv); err != nil {
		return Inventory{}, fmt.Errorf("%w: %v", ErrInventory, err)
	}
	return inv, inv.Validate()
}

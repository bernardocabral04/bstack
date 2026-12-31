package fleet

import "fleet/executor"

// ExecutionInventory projects only execution hosts, never test devices.
func (i Inventory) ExecutionInventory() (executor.Inventory, error) {
	out := executor.Inventory{Standalone: i.Roles != nil, Local: i.Local, Machines: map[string]executor.Machine{}}
	for key, m := range i.Machines {
		machine := executor.Machine{
			Host: m.Host, SSH: m.SSH, Environment: m.Environment,
			Limits: executor.Limits{ReserveGiB: m.Limits.RAM, FreeDiskGiB: m.Limits.Disk, LoadPerCPU: m.Limits.Load, Jobs: m.Limits.Jobs},
		}
		if out.Standalone {
			machine.TransferSSH = m.TransferSSH
		}
		out.Machines[key] = machine
	}
	roles := i.Roles
	if roles == nil {
		roles = defaultRoles
	}
	if name := roles["heavy"]; i.Machines[name].Host != "" {
		out.Heavy = name
	}
	return out, out.Validate()
}

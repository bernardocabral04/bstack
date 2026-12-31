// Package fleet reads executor and test device inventories and recommends a destination.
package fleet

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"regexp"
)

type Limits struct {
	RAM  float64 `json:"reserve_gib"`
	Disk float64 `json:"free_disk_gib"`
	Load float64 `json:"load_per_cpu"`
	Jobs int     `json:"jobs"`
}

type Machine struct {
	Host        string `json:"host"`
	Environment string `json:"environment"`
	System      string `json:"system"`
	Use         string `json:"use"`
	SSH         string `json:"ssh"`
	// Parsed only from a Fleet-owned definition. Legacy records can have
	// arbitrary extensions, and the worker's machine report stays unchanged.
	TransferSSH string `json:"-"`
	T3          struct {
		Host string `json:"host"`
		Port int    `json:"port,omitempty"`
		CLI  string `json:"cli"`
	} `json:"t3"`
	Limits Limits `json:"limits"`
}

type Device struct {
	Model  string `json:"model"`
	Type   string `json:"type"`
	System string `json:"system"`
	Client bool   `json:"t3Client"`
	Test   string `json:"test"`
}

type Inventory struct {
	// Non-nil only for a Fleet-owned inventory. Migration snapshots use the original roles.
	Roles    map[string]string  `json:"roles,omitempty"`
	Local    string             `json:"local,omitempty"`
	Machines map[string]Machine `json:"machines"`
	Devices  map[string]Device  `json:"devices"`
}

var validName = regexp.MustCompile("^[a-z0-9][a-z0-9-]*$")
var errInventory = errors.New("inventário inválido ou incompleto")
var errIdentity = errors.New("identidade da máquina em conflito")

func (i Inventory) validate() error {
	if len(i.Machines) == 0 || i.Devices == nil {
		return errInventory
	}
	hosts, envs := map[string]bool{}, map[string]bool{}
	for name, m := range i.Machines {
		if !validName.MatchString(name) || m.Host == "" || m.Environment == "" || m.Limits.Jobs <= 0 || m.Limits.Load <= 0 || m.Limits.RAM < 0 || m.Limits.Disk < 0 {
			return errInventory
		}
		if hosts[m.Host] || envs[m.Environment] {
			return errIdentity
		}
		hosts[m.Host], envs[m.Environment] = true, true
	}
	for name, d := range i.Devices {
		if _, ok := i.Machines[name]; ok || !validName.MatchString(name) || d.Model == "" {
			return errInventory
		}
	}
	if _, ok := i.Machines[i.Local]; i.Local != "" && !ok {
		return errIdentity
	}
	return nil
}

// Prefer the shared record when a local registration has already been published.
func (i *Inventory) identify(host, alias, env string, local *Machine) error {
	i.Local = ""
	known := false
	for _, m := range i.Machines {
		if m.Host == host {
			known = true
		}
	}
	if !known {
		for _, m := range i.Machines {
			if m.Host == alias && m.Environment == env {
				host = alias
				break
			}
		}
	}
	if local != nil {
		if local.Host != host || local.Environment != env {
			return errIdentity
		}
		found := false
		for _, m := range i.Machines {
			if m.Host == host || m.Environment == env {
				if m.Host != host || m.Environment != env {
					return errIdentity
				}
				found = true
			}
		}
		if !found {
			if _, exists := i.Machines[host]; exists {
				return errIdentity
			}
			i.Machines[host] = *local
		}
	}
	for name, m := range i.Machines {
		if m.Host == host && m.Environment == env {
			i.Local = name
		}
	}
	return i.validate()
}

func readJSON(path string, out any) error {
	b, err := os.ReadFile(path)
	if err != nil || json.Unmarshal(b, out) != nil {
		return errInventory
	}
	return nil
}

func loadInventory(home, host, alias string) (Inventory, error) {
	var inv Inventory
	root := filepath.Join(home, ".agents")
	info, err := os.Lstat(root)
	if err != nil || !info.IsDir() {
		return inv, errInventory
	}
	if err := readJSON(filepath.Join(root, "fleet/machines.json"), &inv.Machines); err != nil || inv.Machines == nil {
		return inv, errInventory
	}
	if err := readJSON(filepath.Join(root, "fleet/devices.json"), &inv.Devices); err != nil {
		return inv, err
	}
	local, err := registration(home)
	if err != nil {
		return inv, err
	}
	err = inv.identify(host, alias, environment(home), local)
	return inv, err
}

// Live reads the Agent Home inventory unless the native copy was activated.
func Live(home string) (Inventory, error) {
	inv, _, err := LiveWithSource(home)
	return inv, err
}

// LiveWithSource also reports which reader answered: SourceAgentHome or
// SourceNative. The source is empty only for an invalid FLEET_INVENTORY.
func LiveWithSource(home string) (Inventory, string, error) {
	host, alias, err := localNames()
	if err != nil {
		return Inventory{}, "", errIdentity
	}
	return loadSource(home, host, alias)
}

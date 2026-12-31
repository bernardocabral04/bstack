package fleet

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"fleet/internal/jsoncheck"
)

// A Fleet-owned inventory has no upstream writer. Keep the migration format
// distinct so imported inventories retain their drift and rollback checks.
const standalone = "fleet"

type definition struct {
	Machines map[string]json.RawMessage `json:"machines"`
	Devices  map[string]json.RawMessage `json:"devices"`
	Roles    map[string]string          `json:"roles"`
}

func (d *nativeDoc) fleetDigest() string {
	raw, _ := encode(definition{d.Machines, d.Devices, d.Roles}, false)
	return fmt.Sprintf("sha256:%x", sha256.Sum256(raw))
}

func (d *nativeDoc) checkStandalone(inv Inventory) (Inventory, error) {
	if len(d.Exclusions) != 0 || d.Source.Digest != d.fleetDigest() {
		return Inventory{}, errNativeCorrupt
	}
	// Do not accept a misspelled resource limit as a zero reservation.
	for name, raw := range d.Machines {
		var m struct {
			Limits map[string]*float64 `json:"limits"`
		}
		if decodeOne(raw, &m, false) != nil || len(m.Limits) != 4 {
			return Inventory{}, errInventory
		}
		for _, key := range []string{"reserve_gib", "free_disk_gib", "load_per_cpu", "jobs"} {
			if m.Limits[key] == nil {
				return Inventory{}, errInventory
			}
		}
		alias, err := transferSSH(raw)
		if err != nil {
			return Inventory{}, errInventory
		}
		machine := inv.Machines[name]
		machine.TransferSSH = alias
		inv.Machines[name] = machine
	}
	for role, name := range d.Roles {
		if _, ok := inv.Machines[name]; !ok || (role != "heavy" && role != "desktop") {
			return Inventory{}, errInventory
		}
	}
	inv.Roles = d.Roles
	if _, err := inv.ExecutionInventory(); err != nil {
		return Inventory{}, errInventory
	}
	return inv, nil
}

// Decode only the exact field names. A null or misspelled declaration must
// not silently route a transfer through the execution entry.
func transferSSH(raw json.RawMessage) (string, error) {
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(raw, &fields); err != nil {
		return "", errInventory
	}
	value, split := fields["transferSsh"]
	for key := range fields {
		if (strings.EqualFold(key, "transferSsh") && key != "transferSsh") ||
			(split && strings.EqualFold(key, "ssh") && key != "ssh") {
			return "", errInventory
		}
	}
	var alias string
	if split && (json.Unmarshal(value, &alias) != nil || alias == "") {
		return "", errInventory
	}
	return alias, nil
}

// Init stages a private definition. No probe, activation or write to the
// source file occurs here. The optional roles are resolved by machine ID.
func initInventory(home, path string, dry bool, now time.Time) (importReport, error) {
	var def definition
	raw, err := readPrivate(path)
	if err != nil {
		return importReport{}, err
	}
	if !jsoncheck.Unique(raw) || decodeOne(raw, &def, true) != nil {
		return importReport{}, errInventory
	}
	if def.Devices == nil {
		def.Devices = map[string]json.RawMessage{}
	}
	if def.Roles == nil {
		def.Roles = rolesFor(def.Machines)
	}
	d := &nativeDoc{Version: nativeVersion, Roles: def.Roles, Exclusions: map[string]json.RawMessage{}, Source: nativeSource{Kind: standalone, Imported: now.UTC()}}
	d.Machines, err = canonValues(def.Machines)
	if err != nil {
		return importReport{}, err
	}
	d.Devices, err = canonValues(def.Devices)
	if err != nil {
		return importReport{}, err
	}
	d.Source.Digest = d.fleetDigest()
	if _, err = d.check(); err != nil {
		return importReport{}, err
	}
	return stageInventory(home, d, dry, now)
}

// ActiveInventory selects and resolves the same document. Never re-open a
// different inventory between automatic executor selection and admission.
func ActiveInventory(home string) (*Inventory, error) {
	forced, err := useLegacyOnly()
	if err != nil || forced {
		return nil, err
	}
	d, err := readNative(realHome(home))
	if err != nil || d == nil || !d.Active {
		return nil, err
	}
	host, alias, err := localNames()
	if err != nil {
		return nil, err
	}
	inv, err := nativeInventory(home, host, alias, d)
	if err != nil {
		return nil, err
	}
	return &inv, nil
}

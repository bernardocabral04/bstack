// Package examples embeds the example files shipped with Fleet.
package examples

import (
	"bytes"
	_ "embed"
)

//go:embed fleet.yaml
var fleetYAML []byte

// FleetYAML returns a copy of the embedded example profile file.
func FleetYAML() []byte { return bytes.Clone(fleetYAML) }

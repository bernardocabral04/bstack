// Command fleet-monitor runs `fleet monitor` from its own executable, against
// the fleet given by --fleet or found in PATH.
package main

import (
	"os"

	"fleet/monitoring"
)

func main() { os.Exit(monitoring.Run(os.Args[1:], os.Stdout, os.Stderr)) }

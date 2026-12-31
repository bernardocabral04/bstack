package control

import (
	"fmt"
	"os"

	"fleet/executor"
)

// errInstalling is a refusal before any reservation or adapter call: the
// installer holds its locks, or this binary is no longer the active one.
var errInstalling = fmt.Errorf("installation_unconfirmed: %w", ErrBusy)

// holdInstallation keeps the installer out while this process reserves a
// workload slot or starts an Ardia operation or step. The installer reserves the state
// database before a switch, but only if the file already exists, so without
// this lock the first reservation on a machine could land between its last
// check and the new policy.
//
// Take the lock before opening the database for writing, in the installer's
// own order. The transaction that follows reads the policy again, and
// LockPoolActivity has by then confirmed the active binary.
//
// Submitting an ID already recorded is only a status query, except when
// binding a pre-19 workload to its original execution mode. Resuming a
// pending call is different: after checking its outcome, the same drive can
// continue a wait, attach the terminal or start the next step.
//
// A recorded workload reservation already requires a format-19 reader.
// Clients older than this file never take the lock. The installer still stops
// them through the database once it exists, and a changed policy refuses them
// after the switch. Only their first reservation in a missing database stays
// unprotected, so no such process may be running during that installation.
func (e *Engine) holdInstallation(id string, submit bool) (func(), error) {
	if e.Simulated || e.ownerPolicy() == "" && !e.livePolicy {
		return func() {}, nil
	}
	s, err := e.Read()
	if err != nil {
		return nil, err
	}
	o := s.Operations[id]
	if submit && o != nil && (terminal(o) || o.Workload != "" || e.reservationMode(o) == "") ||
		!submit && (o == nil || terminal(o) || o.ArdiaPolicy == "" && e.reservationMode(o) == "") {
		return func() {}, nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return nil, errInstalling
	}
	release, err := executor.LockPoolActivity(home)
	if err != nil {
		return nil, errInstalling
	}
	return release, nil
}

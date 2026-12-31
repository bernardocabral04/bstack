package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"reflect"
	"slices"
	"time"

	"fleet/internal/fleet"
)

// Only retry read-only probes. A pool can still wait for another permitted
// member after losing one member's identity or its single unconfirmed retry.
func retryCapacity(m fleet.PoolMember, retried map[string]bool) bool {
	if !m.CanRun || len(m.Blockers) == 0 {
		return false
	}
	if len(m.Blockers) == 1 && m.Blockers[0] == "unconfirmed" && m.ProbeIssue.RetryRead() && !retried[m.Name] {
		retried[m.Name] = true
		return true
	}
	for _, b := range m.Blockers {
		switch b {
		case "RAM", "disco", "carga", "slots":
		default:
			return false
		}
	}
	return true
}

func poolConfigGuard(home string, inv fleet.Inventory, pools fleet.MachinePools) error {
	current, err := fleet.ActiveInventory(home)
	if err != nil || current == nil || !reflect.DeepEqual(inv, *current) {
		return errors.New("Inventário alterado ou indisponível durante a espera.")
	}
	config, err := fleet.LoadMachinePools(home, *current)
	if err != nil || !reflect.DeepEqual(pools, config) {
		return errors.New("Configuração dos pools alterada ou indisponível durante a espera.")
	}
	return nil
}

func waitGuard(ctx context.Context, home string, inv fleet.Inventory, pools fleet.MachinePools) error {
	if ctx.Done() == nil {
		return nil
	}
	if ctx.Err() == nil {
		if err := poolConfigGuard(home, inv, pools); err != nil {
			return fmt.Errorf("%w Comando por enviar.", err)
		}
	}
	if ctx.Err() == context.Canceled {
		return errors.New("Espera interrompida. Comando por enviar.")
	}
	if end, ok := ctx.Deadline(); ctx.Err() != nil || ok && time.Until(end) <= 0 {
		return errors.New("Terminou a espera por capacidade. Comando por enviar.")
	}
	return nil
}

type runRequirements struct {
	dry, receipt, requireHandshake, drainOutput bool
	pins                                        map[string]string
}

// Exclude incompatible recipients before ranking. Don't hide a missing
// measurement or change the remaining candidates' priority.
func (r runRequirements) restrictProtocol(s fleet.Snapshot, p fleet.MachinePool) {
	if !r.receipt {
		return
	}
	now := time.Now()
	for _, name := range p.Members {
		o := s.Observations[name]
		if name == s.Local || s.Check(name, o, now) != "" {
			continue
		}
		var unavailable string
		if o.PoolAdmission != 1 && (o.PoolAdmission != 0 || r.requireHandshake) {
			unavailable = "handshake_unsupported"
		} else if r.pins != nil && o.PoolVerification != 1 {
			unavailable = "receiver_unsupported"
		} else if r.drainOutput && o.PoolOutputDrain != 1 {
			unavailable = "output_drain_unsupported"
		}
		if unavailable != "" && !slices.Contains(o.Blockers, unavailable) {
			o.Blockers = append(o.Blockers, unavailable)
			s.Observations[name] = o
		}
	}
}

// The wait exists only in this client. There is no durable queue and no SSH
// command submission in this loop. In particular there is no retry on exit 255.
func chooseForRun(ctx context.Context, home string, s fleet.Snapshot, c fleet.MachinePools, name, machine, prefer string, requirements runRequirements, stderr io.Writer) (fleet.PoolReport, int) {
	dry := requirements.dry
	p := c.Pools[name]
	var unpinned []string
	if machine != "" {
		p = fleet.MachinePool{Members: []string{machine}}
	} else if requirements.pins != nil {
		// Limit probes without changing the configured ranking or the on-disk
		// round-robin cursor. The full report still explains each exclusion.
		var approved []string
		for _, member := range p.Members {
			if requirements.pins[member] == "" {
				unpinned = append(unpinned, member)
			} else {
				approved = append(approved, member)
			}
		}
		p.Members = approved
	}
	retried := map[string]bool{}
	delay := time.Second
	for {
		if err := waitGuard(ctx, home, s.Inventory, c); err != nil {
			fmt.Fprintln(stderr, err)
			return fleet.PoolReport{}, 3
		}
		s.InspectPoolContext(ctx, home, fleet.SourceNative, p)
		requirements.restrictProtocol(s, p)
		if err := waitGuard(ctx, home, s.Inventory, c); err != nil {
			fmt.Fprintln(stderr, err)
			return fleet.PoolReport{}, 3
		}
		var report fleet.PoolReport
		if machine != "" {
			report = s.DirectRun(c, machine, time.Now())
		} else {
			var err error
			report, err = s.SelectForRun(home, c, name, prefer, dry, unpinned...)
			if err != nil {
				fmt.Fprintln(stderr, err)
				return fleet.PoolReport{}, 4
			}
		}
		if ctx.Done() == nil || report.Target != "" {
			return report, 0
		}
		retry := false
		for _, m := range report.Members {
			// A plan never waits for a slot. With a receipt and an explicit
			// deadline it may repeat one unanswered inspection per member.
			if dry && (len(m.Blockers) != 1 || m.Blockers[0] != "unconfirmed") {
				continue
			}
			if retryCapacity(m, retried) {
				delete(s.Observations, m.Name)
				retry = true
			}
		}
		if !retry {
			return report, 0
		}
		if dry {
			continue
		}
		if delay == time.Second {
			fmt.Fprintln(stderr, "Fleet · à espera de capacidade no cliente · comando por enviar")
		}
		select {
		case <-ctx.Done():
		case <-time.After(delay):
			delay = min(2*delay, 15*time.Second)
		}
	}
}

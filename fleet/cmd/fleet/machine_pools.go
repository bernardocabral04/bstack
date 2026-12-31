package main

import (
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"os"
	"slices"
	"strings"
	"time"

	"fleet/executor"
	"fleet/internal/fleet"
)

func poolRoute(home string, s fleet.Snapshot, o options, r *result) (bool, int) {
	c, err := fleet.LoadMachinePools(home, s.Inventory)
	if err != nil {
		return true, r.fail("invalid_machine_pools", "", 4)
	}
	chain := c.Routes[o.arg]
	if o.pool != "" {
		if _, ok := c.Pools[o.pool]; !ok {
			return true, r.fail("unknown_pool", o.pool, 2)
		}
		chain = []string{o.pool}
	}
	if len(chain) == 0 {
		if o.prefer != "" {
			return true, r.fail("missing_pool", "", 2)
		}
		return false, 0
	}
	if o.arg == "desktop" || o.arg == "ios" {
		if !slices.Equal(c.Pools[o.pool].Members, []string{s.Roles["desktop"]}) {
			return true, r.fail("desktop_required", "", 2)
		}
	}
	if o.prefer != "" && !slices.ContainsFunc(chain, func(p string) bool { return slices.Contains(c.Pools[p].Members, o.prefer) }) {
		return true, r.fail("unknown_member", o.prefer, 2)
	}
	prefer := o.prefer
	if prefer == "" {
		prefer = s.Local
	}
	v := route{Plan: fleet.Plan{Task: o.arg}, Decision: fleet.Decision{Action: "wait"}, Pool: chain[0]}
	for _, name := range chain {
		s.InspectPool(home, r.Source, c.Pools[name])
		report, err := s.ChoosePool(home, c, name, prefer)
		if err != nil {
			return true, r.fail("pool_state", name, 4)
		}
		v.Reports = append(v.Reports, report)
		if len(report.Members) == 0 {
			r.Reasons = append(r.Reasons, fleet.Reason{Machine: name, Code: "empty_pool"})
		}
		for _, m := range report.Members {
			if v.Preferred == "" {
				v.Preferred = m.Name
			}
			for _, code := range m.Blockers {
				r.Reasons = append(r.Reasons, fleet.Reason{Machine: m.Name, Code: code})
			}
		}
		if report.Target != "" {
			v.Pool = name
			v.Target = &report.Target
			v.Preferred = report.Target
			v.Action = "remote"
			if report.Target == s.Local {
				v.Action = "local"
			}
			break
		}
	}
	if v.Target == nil {
		r.Status = "wait"
		r.Next = "refresh"
	}
	r.Data = v
	return true, 0
}

func machinePoolCommand(args []string, in io.Reader, out, errOut io.Writer) int {
	opts, argv, split := splitCommand(args)
	bad := func() int { fmt.Fprintln(errOut, usage); return 2 }
	if slices.Contains(opts, "--help") || slices.Contains(opts, "-h") {
		fmt.Fprintln(out, usage)
		return 0
	}
	if opts[0] != "pool" && os.Getenv("AGENT_HOME_FLEET_BRIDGE") != "" {
		fmt.Fprintln(errOut, "O despacho por pool exige o executor nativo.")
		return 3
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return 4
	}
	inv, err := fleet.ActiveInventory(home)
	if err != nil || inv == nil || inv.Roles == nil || inv.Local == "" {
		fmt.Fprintln(errOut, "É necessário um inventário próprio do Fleet ativo.")
		return 4
	}
	c, err := fleet.LoadMachinePools(home, *inv)
	if err != nil {
		fmt.Fprintln(errOut, "Configuração de machine pools inválida.")
		return 4
	}
	s := fleet.Snapshot{Inventory: *inv, Observations: map[string]fleet.Observation{}}
	if opts[0] == "pool-record-check" {
		return poolRecordCheck(home, s, c, args, out)
	}
	if opts[0] == "pool-receipt" {
		if len(args) != 1 {
			return bad()
		}
		return receivePoolReceipt(s, c, in, out)
	}
	if opts[0] == "pool" && len(opts) > 1 && opts[1] == "receipt" {
		if split {
			return bad()
		}
		return poolReceiptStatus(home, s, c, opts, out, errOut)
	}
	if opts[0] == "pool-exec" {
		if len(args) != 1 {
			return bad()
		}
		return receivePoolRun(home, s, c, in, out, errOut)
	}
	if opts[0] == "pool-admit" {
		if len(args) != 1 {
			return bad()
		}
		return receivePoolAdmission(home, s, c, "", in, out, errOut)
	}
	if opts[0] == "run" {
		if slices.Contains(opts, "--machine") && (slices.Contains(opts, "--pool") || slices.Contains(opts, "--diagnostic")) {
			return bad()
		}
		if slices.Contains(opts, "--diagnostic") {
			cloud, ok := c.Pools["cloud"]
			return diagnosticCommand(home, args, ok && len(cloud.Members) == 0, in, out)
		}
		if !split || len(argv) == 0 || argv[0] == "" {
			return bad()
		}
		if p, ok := c.Pools["cloud"]; ok && len(p.Members) == 0 && slices.Contains(opts, "--pool") {
			i := slices.Index(opts, "--pool")
			if i+1 < len(opts) && opts[i+1] == "cloud" {
				return controlRun(args, out, errOut)
			}
		}
		return submitPoolRun(home, s, c, opts[1:], argv, in, out, errOut)
	}
	if split {
		return bad()
	}
	wantJSON := slices.Contains(opts, "--json")
	opts = slices.DeleteFunc(slices.Clone(opts), func(a string) bool { return a == "--json" })
	r := result{Version: 1, Command: strings.Join(opts[:min(2, len(opts))], " "), Source: "fleet-inventory", Status: "ok", At: time.Now().UTC(), Reasons: []fleet.Reason{}}
	code := 0
	switch {
	case len(opts) == 2 && opts[1] == "list":
		r.Data = c
		if !wantJSON {
			if len(c.Pools) == 0 {
				fmt.Fprintln(out, "Sem pools configurados.")
			}
			for _, n := range slices.Sorted(maps.Keys(c.Pools)) {
				p := c.Pools[n]
				fmt.Fprintf(out, "%s · %s · %d · %s\n", n, p.Strategy, len(p.Members), strings.Join(p.Members, ", "))
			}
		}
	case len(opts) == 3 && opts[1] == "status":
		name := opts[2]
		if _, ok := c.Pools[name]; !ok {
			code = r.fail("unknown_pool", name, 2)
			break
		}
		s.InspectPool(home, r.Source, c.Pools[name])
		report, err := s.ChoosePool(home, c, name, s.Local)
		if err != nil {
			code = r.fail("pool_state", name, 4)
			break
		}
		r.Data = report
		if report.Target == "" {
			r.Status = "wait"
		}
		if !wantJSON {
			fmt.Fprintf(out, "%s · %s · %s %s\n", name, report.Strategy, r.Status, report.Target)
			for _, m := range report.Members {
				mode := "consulta"
				if m.CanRun {
					mode = "execução"
				}
				fmt.Fprintf(out, "  %s · %s · %.4f %s\n", m.Name, mode, m.Score, strings.Join(m.Blockers, ", "))
				if m.ProbeIssue != "" {
					fmt.Fprintln(out, "   ", probeHint(m.ProbeIssue))
				}
			}
		}
	default:
		return bad()
	}
	if wantJSON {
		if json.NewEncoder(out).Encode(r) != nil {
			return 4
		}
	} else if code != 0 {
		fmt.Fprintln(errOut, describe(r.Reasons))
	}
	return code
}

func poolExecutor(s fleet.Snapshot) (*executor.Executor, error) {
	inv, err := s.ExecutionInventory()
	if err != nil {
		return nil, err
	}
	return executor.New(executor.Config{Inventory: inv})
}

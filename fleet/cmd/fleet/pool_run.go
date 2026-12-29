package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"slices"
	"strings"
	"unicode/utf8"

	"fleet/executor"
	"fleet/internal/fleet"
	"fleet/internal/jsoncheck"
)

func submitPoolRun(home string, s fleet.Snapshot, c fleet.MachinePools, opts, argv []string, in io.Reader, out, errOut io.Writer) int {
	var name, prefer string
	var dry, atHome bool
	for i := 0; i < len(opts); i++ {
		switch opts[i] {
		case "--pool", "--prefer":
			f := &name
			if opts[i] == "--prefer" {
				f = &prefer
			}
			i++
			if i >= len(opts) || *f != "" || opts[i] == "" || strings.HasPrefix(opts[i], "-") {
				return 2
			}
			*f = opts[i]
		case "--home":
			atHome = true
		case "--dry-run":
			dry = true
		default:
			fmt.Fprintln(errOut, "Opção inválida para run --pool.")
			return 2
		}
	}
	for _, a := range argv {
		if !utf8.ValidString(a) {
			return 2
		}
	}
	p, ok := c.Pools[name]
	if !ok || prefer != "" && !slices.Contains(p.Members, prefer) {
		fmt.Fprintln(errOut, "Pool ou membro desconhecido.")
		return 2
	}
	if prefer == "" {
		prefer = s.Local
	}
	s.InspectPool(home, fleet.SourceNative, p)
	// Dry runs use the same execution permissions, without advancing rotation.
	report, err := s.SelectForRun(home, c, name, prefer, dry)
	if err != nil {
		fmt.Fprintln(errOut, err)
		return 4
	}
	if dry {
		if json.NewEncoder(out).Encode(report) != nil {
			return 4
		}
		return 0
	}
	if report.Target == "" {
		fmt.Fprintln(errOut, "Sem destino elegível. Consulta fleet pool status", name)
		return 3
	}
	req := executor.PoolRequest{Pool: name, Source: s.Local, Target: report.Target, Environment: s.Machines[report.Target].Environment, Args: argv, Home: atHome}
	e, err := poolExecutor(s)
	if err != nil {
		return 4
	}
	if req.Target == s.Local {
		return e.RunInPool(req, in, out, errOut)
	}
	if !atHome {
		dir, err := os.Getwd()
		if err != nil {
			return 4
		}
		checkout, err := e.PoolCheckout(dir)
		if err != nil {
			fmt.Fprintln(errOut, err)
			return 3
		}
		req.Checkout = &checkout
	}
	fmt.Fprintln(errOut, "Fleet ·", name, "→", req.Target)
	return e.DispatchPool(req, out, errOut)
}

func receivePoolRun(home string, s fleet.Snapshot, c fleet.MachinePools, in io.Reader, out, errOut io.Writer) int {
	var req executor.PoolRequest
	b, err := io.ReadAll(io.LimitReader(in, executor.PoolRequestLimit+1))
	if err != nil || len(b) > executor.PoolRequestLimit || !jsoncheck.Unique(b) {
		return 2
	}
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if d.Decode(&req) != nil || d.Decode(new(any)) != io.EOF || req.Source == s.Local || req.Target != s.Local ||
		req.Environment != s.Machines[s.Local].Environment || !slices.Contains(c.RunFrom[s.Local], req.Source) ||
		!slices.Contains(c.Pools[req.Pool].Members, s.Local) {
		fmt.Fprintln(errOut, "Destino ou origem fora da configuração do pool.")
		return 3
	}
	e, err := poolExecutor(s)
	if err != nil {
		return 4
	}
	return e.RunInPool(req, nil, out, errOut)
}

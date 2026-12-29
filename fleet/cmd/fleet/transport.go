package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"slices"
	"strconv"
	"strings"
	"time"

	"fleet/internal/fleet"
	"fleet/internal/transport"
)

const transportUsage = `fleet transport send --to DESTINO --generation N --grant ID --request-id ID < pedido.json
fleet transport status|revoke|recover|restore|replenish --request-id ID [--refresh]
fleet transport succeed --succession ID
fleet transport list | digest < pedido.json
fleet transport watch [--once] [--json]
fleet transport relay --home DIR
fleet transport spool --queue DIR --role primary|reserve|spare --name DESTINO --generation N [--mirror DIR]`

// transportIn is the payload source; tests replace it.
var transportIn io.Reader = os.Stdin

var transportFlags = map[string]bool{"--to": true, "--generation": true, "--grant": true, "--request-id": true, "--succession": true}

// transportCommand runs `fleet transport ...`. Exit 0 ok, 2 invalid input,
// 3 blocked by policy or home, 5 uncertain or failed. There is no --fault.
func transportCommand(args []string, out, errOut io.Writer) int {
	if len(args) > 0 && args[0] == "watch" {
		once := slices.Contains(args, "--once")
		for _, arg := range args[1:] {
			if arg != "--once" && arg != "--json" {
				return 2
			}
		}
		for {
			code := transportOnce(args, out, errOut)
			if once || code != 0 {
				return code
			}
			time.Sleep(15 * time.Second)
		}
	}
	return transportOnce(args, out, errOut)
}

func transportOnce(args []string, out, errOut io.Writer) int {
	if len(args) > 0 && args[0] == "relay" {
		return transport.RelayMain(args[1:], transportIn, out)
	}
	if len(args) > 0 && args[0] == "spool" {
		return transport.SpoolMain(args[1:], transportIn, out)
	}
	r := result{Version: 1, Command: "transport", Source: "transport", Status: "ok", At: time.Now().UTC(), Reasons: []fleet.Reason{}}
	asJSON := slices.Contains(args, "--json")
	vals, refresh, sub := map[string]string{}, false, ""
	ok := len(args) > 0
	for i := 0; ok && i < len(args); i++ {
		a := args[i]
		switch {
		case a == "--once" && args[0] == "watch":
		case a == "--json":
		case a == "--refresh":
			refresh = true
		case transportFlags[a]:
			if _, dup := vals[a]; dup || i+1 >= len(args) || strings.HasPrefix(args[i+1], "-") {
				ok = false
				break
			}
			vals[a] = args[i+1]
			i++
		case !strings.HasPrefix(a, "-") && sub == "":
			sub = a
		default:
			ok = false
		}
	}
	if ok {
		r.Command = "transport " + sub
	}
	code := 0
	if !ok {
		code = r.fail("invalid_arguments", "", 2)
	} else {
		code = transportRun(sub, vals, refresh, &r)
	}
	if asJSON {
		if json.NewEncoder(out).Encode(r) != nil {
			return 4
		}
		return code
	}
	if code == 2 {
		fmt.Fprintln(errOut, describe(r.Reasons))
		fmt.Fprintln(errOut, transportUsage)
		return code
	}
	reason := ""
	if len(r.Reasons) > 0 {
		reason = r.Reasons[0].Code
	}
	w := out
	if code != 0 {
		w = errOut
	}
	switch d := r.Data.(type) {
	case string:
		fmt.Fprintln(w, d)
	default:
		fmt.Fprintf(w, "%s %s\n", r.Status, reason)
		if b, err := json.MarshalIndent(d, "", "  "); err == nil && d != nil {
			fmt.Fprintln(w, string(b))
		}
	}
	if r.Next != "" {
		fmt.Fprintln(w, "next:", r.Next)
	}
	return code
}

func transportRun(sub string, vals map[string]string, refresh bool, r *result) int {
	allowed := map[string][]string{
		"send":      {"--to", "--generation", "--grant", "--request-id"},
		"status":    {"--request-id"},
		"revoke":    {"--request-id"},
		"recover":   {"--request-id"},
		"restore":   {"--request-id"},
		"replenish": {"--request-id"},
		"succeed":   {"--succession"},
		"list":      {},
		"watch":     {},
		"digest":    {},
	}
	want, known := allowed[sub]
	if !known || len(vals) != len(want) || (refresh && sub != "status") {
		return r.fail("invalid_arguments", "", 2)
	}
	for _, k := range want {
		if vals[k] == "" {
			return r.fail("invalid_arguments", "", 2)
		}
	}
	if sub == "digest" {
		raw, err := io.ReadAll(io.LimitReader(transportIn, transport.MaxPayload+1))
		_, sum, cerr := transport.Canonical(raw)
		if err != nil || cerr != nil {
			return r.fail("invalid_payload", "", 2)
		}
		r.Data = sum
		return 0
	}
	dir, err := transport.DefaultDir()
	if err != nil {
		return r.fail("home_insecure", "", 3)
	}
	h := transport.Home{Dir: dir}
	var res transport.Result
	switch sub {
	case "watch":
		items, top := h.Reconcile()
		code := finishTransport(r, top)
		r.Data = items
		return code
	case "succeed":
		rep, err := h.Succeed(vals["--succession"])
		if err != nil {
			return r.fail("invalid_arguments", "", 2)
		}
		code := finishTransport(r, transport.Result{Status: rep.Status, Reason: rep.Reason, Next: rep.Next})
		r.Reasons[0].Machine = rep.From.Name
		r.Data = rep
		return code
	case "list":
		items, top := h.List()
		if top.Status != "ok" {
			return finishTransport(r, top)
		}
		r.Data = items
		return 0
	case "send":
		gen, parseErr := strconv.Atoi(vals["--generation"])
		if parseErr != nil || gen < 1 {
			return r.fail("invalid_arguments", "", 2)
		}
		raw, readErr := io.ReadAll(io.LimitReader(transportIn, transport.MaxPayload+1))
		if readErr != nil {
			return r.fail("invalid_payload", "", 2)
		}
		res, err = h.Send(vals["--grant"], vals["--request-id"], transport.Identity{Name: vals["--to"], Generation: gen}, raw)
		if err != nil {
			return r.fail("invalid_payload", "", 2)
		}
	case "status":
		res, err = h.Status(vals["--request-id"], refresh)
	case "revoke":
		res, err = h.Revoke(vals["--request-id"])
	case "restore":
		res, err = h.Restore(vals["--request-id"])
	case "recover":
		res, err = h.Recover(vals["--request-id"])
	case "replenish":
		res, err = h.Replenish(vals["--request-id"])
	}
	if err != nil {
		return r.fail("invalid_arguments", "", 2)
	}
	return finishTransport(r, res)
}

func finishTransport(r *result, res transport.Result) int {
	r.Status, r.Next = res.Status, res.Next
	if res.Record != nil {
		r.Data = res.Record
	}
	machine := ""
	if res.Record != nil {
		machine = res.Record.Destination.Name
	}
	r.Reasons = []fleet.Reason{{Machine: machine, Code: res.Reason}}
	switch res.Status {
	case "ok":
		return 0
	case "blocked":
		return 3
	}
	return 5
}

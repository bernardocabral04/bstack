package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"time"

	"fleet/internal/control"
	"fleet/internal/fleet"
)

// The laboratory has one private journal per request. It never writes a
// machine, job or reservation into the operator's regular pool.
func diagnosticCommand(home string, args []string, cloud bool, in io.Reader, out io.Writer) int {
	r := result{Version: 1, Command: "run --pool cloud", Source: "diagnostic", At: time.Now().UTC(), Reasons: []fleet.Reason{}}
	f, err := flagsFor(args)
	v := f.values
	d := control.Diagnostic{
		Provider: v["--diagnostic"], ID: v["--request-id"], SHA: v["--sha256"],
		Confirm: v["--confirm"], Included: v["--included-only"] != "", VerifyOnly: v["--verify-only"] != "",
		Review: v["--dry-run"] != "", Args: f.argv,
	}
	code := 0
	switch {
	case err != nil || len(f.pos) != 1 || f.pos[0] != "run" || v["--pool"] != "cloud" || v["--json"] == "" || v["--simulate"] != "" ||
		!f.allows("--pool", "--request-id", "--diagnostic", "--sha256", "--confirm", "--dry-run", "--included-only", "--verify-only") || !d.Valid():
		code = r.fail("invalid_arguments", "", 2)
	case !cloud:
		r.Status = "blocked"
		r.Reasons = []fleet.Reason{{Code: "cloud_pool_required"}}
		code = 3
	default:
		res := d.Run(context.Background(), home, provisionPython(), in)
		r.Status, r.Data = res.Status, res
		r.Reasons = []fleet.Reason{{Code: res.Reason}}
		switch r.Status {
		case "planned", "succeeded":
		case "blocked":
			code = 3
		default:
			code = 5
			r.Next = fmt.Sprintf("run --pool cloud --diagnostic %s --request-id %s --sha256 %s --json --verify-only", d.Provider, d.ID, d.SHA)
		}
	}
	if json.NewEncoder(out).Encode(r) != nil {
		return 4
	}
	return code
}

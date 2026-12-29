package transport

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func spareQueue(t *testing.T) (string, func(Request) Response) {
	t.Helper()
	root, _ := filepath.EvalSymlinks(t.TempDir())
	q := filepath.Join(root, "spare")
	os.Mkdir(q, 0o700)
	args := []string{"--queue", q, "--role", "spare", "--name", "ryzen", "--generation", "1"}
	return q, func(req Request) Response {
		t.Helper()
		req.Version, req.Role, req.Destination = 1, "spare", Identity{"ryzen", 1}
		b, _ := json.Marshal(req)
		var out bytes.Buffer
		if SpoolMain(args, bytes.NewReader(b), &out) != 0 {
			t.Fatal("spare spool failed")
		}
		var r Response
		if json.Unmarshal(out.Bytes(), &r) != nil {
			t.Fatal(out.String())
		}
		return r
	}
}

func TestSpareIsPassiveAndMonotonic(t *testing.T) {
	q, serve := spareQueue(t)
	op, sum := strings.Repeat("a", 32), strings.Repeat("1", 64)
	copyOf := func(phase string) Request {
		return Request{Action: "replicate", Operation: op, RequestID: "r", Digest: sum, Phase: phase}
	}
	if r := serve(copyOf(PhaseSubmitted)); r.Status != "ok" || r.Phase != PhaseSubmitted || r.Digest != sum {
		t.Fatal(r)
	}
	if r := serve(copyOf(PhaseSubmitted)); r.Status != "ok" { // repeat
		t.Fatal(r)
	}
	if r := serve(copyOf(PhaseActive)); r.Phase != PhaseActive {
		t.Fatal(r)
	}
	for _, p := range []string{PhaseSubmitted, PhaseAbsent} {
		if r := serve(copyOf(p)); r.Phase == p {
			t.Fatal("regressed to", p, r)
		}
	}
	serve(copyOf(PhaseDone))
	if r := serve(copyOf(PhaseFailed)); r.Status != "rejected" || r.Reason != "replica_diverged" {
		t.Fatal(r)
	}
	other := copyOf(PhaseDone)
	other.Digest = strings.Repeat("2", 64)
	if r := serve(other); r.Reason != "operation_conflict" {
		t.Fatal(r)
	}
	twin := copyOf(PhaseSubmitted)
	twin.Operation = strings.Repeat("b", 32)
	if r := serve(twin); r.Reason != "request_conflict" {
		t.Fatal(r)
	}
	var rec spareRecord
	raw, _ := os.ReadFile(filepath.Join(q, op+spareSuffix))
	if json.Unmarshal(raw, &rec) != nil || len(rec.Events) != 3 || rec.Phase != PhaseDone {
		t.Fatalf("events %+v", rec)
	}
	if r := serve(Request{Action: "status", RequestID: "r", Digest: sum}); r.Operation != op || r.Phase != PhaseDone {
		t.Fatal(r)
	}
	if r := serve(Request{Action: "status", RequestID: "r", Digest: strings.Repeat("3", 64)}); r.Phase != PhaseAbsent {
		t.Fatal(r)
	}
	for _, a := range []string{"take", "submit", "cancel", "finish", "acknowledge"} {
		if r := serve(Request{Action: a, Operation: op, Result: ""}); r.Status != "rejected" || r.Reason != "spare_passive" {
			t.Fatal(a, r)
		}
	}
	if r := serve(Request{Action: "status", Operation: op}); r.Phase != PhaseDone {
		t.Fatal("refused actions changed the copy", r)
	}
}

func TestSpareRolesAreFenced(t *testing.T) {
	a := Adapter{Argv: []string{"/bin/true"}}
	for _, req := range []Request{{Action: "replicate", Role: "reserve"}, {Action: "replicate", Role: "primary"},
		{Action: "submit", Role: "spare"}, {Action: "cancel", Role: "spare"}, {Action: "take", Role: "spare"}} {
		if _, err := call(a, req); err != ErrInput {
			t.Fatal(req)
		}
	}
	if SpoolMain([]string{"--queue", "/tmp/a", "--mirror", "/tmp/b", "--role", "spare", "--name", "ryzen", "--generation", "1"}, strings.NewReader("{}"), &bytes.Buffer{}) != 2 {
		t.Fatal("spare accepted a mirror")
	}
	// An executing spool sharing the folder by mistake never sees a copy.
	q, serve := spareQueue(t)
	serve(Request{Action: "replicate", Operation: strings.Repeat("a", 32), RequestID: "r", Digest: strings.Repeat("1", 64), Phase: PhaseSubmitted})
	s := Spool{Queue: q, Role: "reserve", Identity: Identity{"ryzen", 1}}
	if r, err := s.take(); err != nil || r.Phase != PhaseAbsent {
		t.Fatal(r, err)
	}
	// The relay forwards nothing to a spare and carries no phase.
	h := privateHome(t)
	if _, err := h.relay(Request{Version: 1, Role: "primary", Action: "replicate", Destination: Identity{"ryzen", 1}}); err != ErrInput {
		t.Fatal(err)
	}
}

func TestReplenishConfigValidation(t *testing.T) {
	h := privateHome(t)
	put(t, filepath.Join(h.Dir, "recovery.json"), `{"version":1,"requests":["a"]}`, 0o600)
	put(t, filepath.Join(h.Dir, "policy.json"), `{"version":1,"grants":[]}`, 0o600)
	put(t, filepath.Join(h.Dir, "endpoints.json"), `{"version":1,"destinations":[{"name":"ryzen","generation":2,
		"primary":{"argv":["/bin/p"]},"reserve":{"argv":["/bin/r"]}}]}`, 0o600)
	if _, _, why := h.Preflight(); why != "" {
		t.Fatal("missing replenish.json must keep the old behaviour", why)
	}
	path := filepath.Join(h.Dir, "replenish.json")
	entry := `{"name":"ryzen","generation":%s,"spare":{"argv":[%s]}%s}`
	mk := func(gen, argv, extra string) string {
		e := strings.Replace(entry, "%s", gen, 1)
		e = strings.Replace(e, "%s", argv, 1)
		return `{"version":1,"destinations":[` + strings.Replace(e, "%s", extra, 1) + `]}`
	}
	cases := map[string]string{
		mk("2", `"/bin/s"`, ""):                                     "",
		mk("2", `"/bin/r"`, ""):                                     "replenish_invalid", // the reserve itself
		mk("2", `"/bin/p"`, ""):                                     "replenish_invalid", // the primary itself
		mk("3", `"/bin/s"`, ""):                                     "replenish_invalid", // another generation
		mk("2", `"s"`, ""):                                          "replenish_invalid", // relative argv[0]
		mk("2", `"/bin/s"`, `,"take":true`):                         "replenish_invalid",
		`{"version":1}`:                                             "replenish_invalid",
		`{"version":2,"destinations":[]}`:                           "replenish_invalid",
		strings.Replace(mk("2", `"/bin/s"`, ""), "ryzen", "mac", 1): "replenish_invalid",
	}
	for body, want := range cases {
		put(t, path, body, 0o600)
		if _, _, why := h.Preflight(); why != want {
			t.Fatal(body, why)
		}
		if rep, _ := h.RecoverListed(func() error { return nil }); want != "" && (rep.Status != "blocked" || rep.Reason != want) {
			t.Fatal(body, rep)
		}
	}
	put(t, path, mk("2", `"/bin/s"`, ""), 0o644)
	if _, _, why := h.Preflight(); why != "replenish_insecure" {
		t.Fatal(why)
	}
}

package transport

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func queueAt(t *testing.T, role string, gen int, mirror string) (string, func(Request) Response) {
	t.Helper()
	root, _ := filepath.EvalSymlinks(t.TempDir())
	q := filepath.Join(root, role)
	os.Mkdir(q, 0o700)
	args := []string{"--queue", q, "--role", role, "--name", "ryzen", "--generation", string(rune('0' + gen))}
	if mirror != "" {
		args = append(args, "--mirror", mirror)
	}
	return q, func(req Request) Response {
		t.Helper()
		req.Version, req.Role, req.Destination = 1, role, Identity{"ryzen", gen}
		b, _ := json.Marshal(req)
		var out bytes.Buffer
		if SpoolMain(args, bytes.NewReader(b), &out) != 0 {
			t.Fatal("spool failed", req.Action)
		}
		var r Response
		if json.Unmarshal(out.Bytes(), &r) != nil {
			t.Fatal(out.String())
		}
		return r
	}
}

func TestFencedQueueOnlyAnswersReads(t *testing.T) {
	rq, reserve := queueAt(t, "reserve", 2, "")
	_, primary := queueAt(t, "primary", 2, rq)
	body := json.RawMessage(`{"task":"x"}`)
	_, sum, _ := Canonical(body)
	ops := []string{strings.Repeat("a", 32), strings.Repeat("b", 32)}
	for i, op := range ops {
		if r := primary(Request{Action: "submit", Operation: op, RequestID: []string{"r1", "r2"}[i], Digest: sum, Payload: body}); r.Phase != PhaseSubmitted {
			t.Fatal(r)
		}
	}
	if r := reserve(Request{Action: "take"}); r.Operation != ops[0] {
		t.Fatal(r)
	}
	g3, g4 := Identity{"ryzen", 3}, Identity{"ryzen", 4}
	if r := reserve(Request{Action: "handover", Operation: ops[1], Successor: &g3, Succession: "s"}); r.Reason != "not_fenced" {
		t.Fatal(r)
	}
	for _, bad := range []Request{{Action: "fence", Succession: "s"}, {Action: "fence", Successor: &Identity{"ryzen", 2}, Succession: "s"},
		{Action: "fence", Successor: &Identity{"mac", 3}, Succession: "s"}, {Action: "fence", Successor: &g3}} {
		if r := reserve(bad); r.Status != "failed" {
			t.Fatal("accepted", bad, r)
		}
	}
	if r := primary(Request{Action: "fence", Successor: &g3, Succession: "s"}); r.Reason != "unsupported_action" {
		t.Fatal("a primary cannot fence", r)
	}
	if r := reserve(Request{Action: "fence", Successor: &g3, Succession: "s"}); r.Status != "ok" || r.Fence == nil || r.Fence.Successor != g3 {
		t.Fatal(r)
	}
	first, _ := os.ReadFile(filepath.Join(rq, fenceName))
	if r := reserve(Request{Action: "fence", Successor: &g3, Succession: "s-again"}); r.Status != "ok" || r.Fence.Succession != "s" {
		t.Fatal("repeat must keep the first fence", r)
	}
	if r := reserve(Request{Action: "fence", Successor: &g4, Succession: "t"}); r.Reason != "fence_conflict" || r.Fence.Successor != g3 {
		t.Fatal(r)
	}
	if again, _ := os.ReadFile(filepath.Join(rq, fenceName)); !bytes.Equal(first, again) {
		t.Fatal("fence changed")
	}
	for _, a := range []string{"take", "submit", "cancel", "finish", "acknowledge"} {
		req := Request{Action: a, Operation: ops[0], RequestID: "r9", Digest: sum, Payload: body, Result: PhaseDone}
		if a == "take" {
			req = Request{Action: a}
		}
		for name, serve := range map[string]func(Request) Response{"reserve": reserve, "primary": primary} {
			if r := serve(req); r.Status != "rejected" || r.Reason != "fenced" || r.Fence == nil {
				t.Fatal(name, a, r)
			}
		}
	}
	if r := reserve(Request{Action: "hello"}); r.Fence == nil || r.Fence.Successor != g3 {
		t.Fatal(r)
	}
	if r := primary(Request{Action: "status", Operation: ops[1]}); r.Phase != PhaseSubmitted || r.Fence == nil {
		t.Fatal(r)
	}
	if r := reserve(Request{Action: "status", RequestID: "r1", Digest: sum}); r.Phase != PhaseActive || r.Fence == nil {
		t.Fatal(r)
	}
	// The body leaves only for never-taken work and only to the fenced successor.
	if r := reserve(Request{Action: "handover", Operation: ops[0], Successor: &g3}); len(r.Payload) != 0 || r.Phase != PhaseActive {
		t.Fatal(r)
	}
	if r := reserve(Request{Action: "handover", Operation: ops[1], Successor: &g4}); r.Reason != "fence_conflict" || len(r.Payload) != 0 {
		t.Fatal(r)
	}
	r := reserve(Request{Action: "handover", Operation: ops[1], Successor: &g3})
	if _, d, _ := Canonical(r.Payload); d != sum || r.Phase != PhaseSubmitted {
		t.Fatal(r)
	}
	if r := reserve(Request{Action: "status", Operation: ops[1]}); r.Phase != PhaseSubmitted {
		t.Fatal("handover changed the queue", r)
	}
	// A spare is never fenced and never hands over.
	_, spare := queueAt(t, "spare", 2, "")
	for _, a := range []string{"fence", "handover"} {
		if r := spare(Request{Action: a, Successor: &g3}); r.Reason != "spare_passive" {
			t.Fatal(a, r)
		}
	}
	// A corrupt fence fails closed: the queue answers nothing.
	put(t, filepath.Join(rq, fenceName), `{"destination":{"name":"ryzen","generation":2}}`, 0o600)
	var out bytes.Buffer
	b, _ := json.Marshal(Request{Version: 1, Action: "take", Role: "reserve", Destination: Identity{"ryzen", 2}})
	if SpoolMain([]string{"--queue", rq, "--role", "reserve", "--name", "ryzen", "--generation", "2"}, bytes.NewReader(b), &out) == 0 {
		t.Fatal("served with a corrupt fence", out.String())
	}
}

func TestSuccessionRolesAreFenced(t *testing.T) {
	a := Adapter{Argv: []string{"/bin/true"}}
	g3 := Identity{"ryzen", 3}
	for _, req := range []Request{{Action: "fence", Role: "primary"}, {Action: "fence", Role: "spare"},
		{Action: "handover", Role: "primary"}, {Action: "handover", Role: "spare"}} {
		if _, err := call(a, req); err != ErrInput {
			t.Fatal(req)
		}
	}
	h := privateHome(t)
	for _, act := range []string{"fence", "handover"} {
		if _, err := h.relay(Request{Version: 1, Role: "primary", Action: act, Destination: Identity{"ryzen", 2}, Successor: &g3}); err != ErrInput {
			t.Fatal("relay forwarded", act, err)
		}
	}
}

func TestSuccessionConfigValidation(t *testing.T) {
	h := privateHome(t)
	put(t, filepath.Join(h.Dir, "recovery.json"), `{"version":1,"requests":["a"]}`, 0o600)
	put(t, filepath.Join(h.Dir, "endpoints.json"), `{"version":1,"destinations":[{"name":"ryzen","generation":2,
		"primary":{"argv":["/bin/p"]},"reserve":{"argv":["/bin/r"]}}]}`, 0o600)
	pol := func(succ string) string {
		return `{"version":1,"grants":[],"successions":[` + succ + `]}`
	}
	s := func(id string, from, to int, start, end string) string {
		return `{"id":"` + id + `","destination":{"name":"ryzen","generation":` + string(rune('0'+from)) + `},"successor":` +
			string(rune('0'+to)) + `,"issuedAt":"` + start + `","expiresAt":"` + end + `"}`
	}
	ok := s("s", 2, 3, "2026-12-23T10:00:00Z", "2026-12-23T10:30:00Z")
	exec := func(gen, argv string) string {
		return `{"version":1,"executors":[{"name":"ryzen","generation":` + gen + `,"reserve":{"argv":[` + argv + `]}}]}`
	}
	type c struct{ policy, executors, want string }
	cases := []c{
		{`{"version":1,"grants":[]}`, "", ""}, // nothing configured: the RC31 behaviour
		{`{"version":1,"grants":[]}`, exec("3", `"/bin/n"`), ""},
		{pol(ok), exec("3", `"/bin/n"`), ""},
		{pol(ok), "", "executors_missing"},
		{pol(ok), exec("4", `"/bin/n"`), "executor_not_configured"},
		{pol(ok), exec("2", `"/bin/n"`), "executors_invalid"}, // not newer than the endpoint
		{pol(ok), exec("3", `"/bin/r"`), "executors_invalid"}, // the old reserve itself
		{pol(ok), exec("3", `"/bin/p"`), "executors_invalid"},
		{pol(ok), exec("3", `"n"`), "executors_invalid"},
		{pol(ok), `{"version":1,"executors":[],"take":true}`, "executors_invalid"},
		{pol(ok + "," + s("t", 2, 4, "2026-12-23T10:00:00Z", "2026-12-23T10:30:00Z")), exec("3", `"/bin/n"`), "policy_invalid"},
		{pol(s("s", 2, 2, "2026-12-23T10:00:00Z", "2026-12-23T10:30:00Z")), exec("3", `"/bin/n"`), "policy_invalid"},
		{pol(s("s", 2, 3, "2026-12-23T10:00:00Z", "2026-12-23T12:00:00Z")), exec("3", `"/bin/n"`), "policy_invalid"}, // > MaxGrant
		{pol(s("s", 2, 3, "2026-12-23T10:00:00Z", "2026-12-23T09:00:00Z")), exec("3", `"/bin/n"`), "policy_invalid"},
		{strings.Replace(pol(ok), `"successor":3`, `"successor":3,"auto":true`, 1), exec("3", `"/bin/n"`), "policy_invalid"},
	}
	for _, tc := range cases {
		put(t, filepath.Join(h.Dir, "policy.json"), tc.policy, 0o600)
		os.Remove(filepath.Join(h.Dir, "executors.json"))
		if tc.executors != "" {
			put(t, filepath.Join(h.Dir, "executors.json"), tc.executors, 0o600)
		}
		if _, _, why := h.Preflight(); why != tc.want {
			t.Fatal(tc, why)
		}
		if rep, _ := h.RecoverListed(func() error { return nil }); tc.want != "" && (rep.Status != "blocked" || rep.Reason != tc.want) {
			t.Fatal(tc, rep)
		}
	}
	put(t, filepath.Join(h.Dir, "executors.json"), exec("3", `"/bin/n"`), 0o644)
	put(t, filepath.Join(h.Dir, "policy.json"), pol(ok), 0o600)
	if _, _, why := h.Preflight(); why != "executors_insecure" {
		t.Fatal(why)
	}
	// The spare's command cannot double as an executor.
	put(t, filepath.Join(h.Dir, "executors.json"), exec("3", `"/bin/s"`), 0o600)
	put(t, filepath.Join(h.Dir, "replenish.json"), `{"version":1,"destinations":[{"name":"ryzen","generation":2,"spare":{"argv":["/bin/s"]}}]}`, 0o600)
	if _, _, why := h.Preflight(); why != "executors_invalid" {
		t.Fatal(why)
	}
}

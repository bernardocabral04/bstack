package transport

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func privateHome(t *testing.T) Home {
	t.Helper()
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	dir := filepath.Join(root, "home")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	return Home{Dir: dir}
}

func put(t *testing.T, path, body string, mode os.FileMode) {
	t.Helper()
	if err := os.WriteFile(path, []byte(body), mode); err != nil {
		t.Fatal(err)
	}
	os.Chmod(path, mode)
}

func TestPolicyValidation(t *testing.T) {
	h := privateHome(t)
	path := filepath.Join(h.Dir, "policy.json")
	g := `{"id":"g","requestId":"r","destination":{"name":"ryzen","generation":1},"issuedAt":"2026-12-22T10:00:00Z","expiresAt":"%s"%s}`
	cases := map[string]string{
		"long":      strings.Replace(g, "%s", "2026-12-22T11:00:01Z", 1),
		"extra":     strings.Replace(g, "%s", "2026-12-22T10:30:00Z", 1),
		"duplicate": strings.Replace(g, "%s", "2026-12-22T10:30:00Z", 1),
	}
	for name, grant := range cases {
		tail := ""
		if name == "extra" {
			tail = `,"maxRequests":2`
		}
		body := `{"version":1,"grants":[` + strings.Replace(grant, "%s", tail, 1)
		if name == "duplicate" {
			body += "," + strings.Replace(strings.Replace(grant, "%s", "", 1), `"id":"g"`, `"id":"g2"`, 1)
		}
		put(t, path, body+"]}", 0o600)
		if _, err := h.loadPolicy(); err != ErrPolicy {
			t.Fatal(name, err)
		}
	}
	put(t, path, `{"version":1,"grants":[`+strings.Replace(strings.Replace(g, "%s", "2026-12-22T11:00:00Z", 1), "%s", "", 1)+`]}`, 0o600)
	grants, err := h.loadPolicy()
	if err != nil || len(grants) != 1 {
		t.Fatal(err)
	}
	at := time.Date(2026, 12, 22, 10, 59, 0, 0, time.UTC)
	if why := authorise(grants, "g", "r", Identity{"ryzen", 1}, "", at); why != "" {
		t.Fatal(why)
	}
	if why := authorise(grants, "g", "r", Identity{"ryzen", 2}, "", at); why != "grant_destination_mismatch" {
		t.Fatal(why)
	}
	put(t, path, "{}", 0o640)
	if _, err := h.loadPolicy(); err != ErrUnsafe {
		t.Fatal(err)
	}
}

func TestHomeChecks(t *testing.T) {
	h := privateHome(t)
	if h.check() != nil {
		t.Fatal("private home refused")
	}
	os.Chmod(h.Dir, 0o750)
	if h.check() != ErrUnsafe {
		t.Fatal("group-readable home accepted")
	}
	os.Chmod(h.Dir, 0o700)
	link := h.Dir + "-link"
	os.Symlink(h.Dir, link)
	if (Home{Dir: link}).check() != ErrUnsafe {
		t.Fatal("symlinked home accepted")
	}
	os.Mkdir(filepath.Join(h.Dir, ".git"), 0o700)
	if h.check() != ErrUnsafe {
		t.Fatal("home inside git accepted")
	}
}

func TestFleetActionsExcludeDestructive(t *testing.T) {
	for _, a := range []string{"delete", "purge", "loss", "fault", "take", "finish", "acknowledge"} {
		if _, err := call(Adapter{Argv: []string{"/bin/true"}}, Request{Action: a}); err != ErrInput {
			t.Fatal(a)
		}
	}
}

func TestSpoolRefusesBadDigestAndUnknownActions(t *testing.T) {
	root, _ := filepath.EvalSymlinks(t.TempDir())
	q := filepath.Join(root, "q")
	os.Mkdir(q, 0o700)
	args := []string{"--queue", q, "--role", "primary", "--name", "ryzen", "--generation", "1"}
	serve := func(req Request) Response {
		req.Version, req.Role, req.Destination = 1, "primary", Identity{"ryzen", 1}
		b, _ := json.Marshal(req)
		var out bytes.Buffer
		if SpoolMain(args, bytes.NewReader(b), &out) != 0 {
			t.Fatal("spool failed")
		}
		var r Response
		json.Unmarshal(out.Bytes(), &r)
		return r
	}
	op := strings.Repeat("a", 32)
	if r := serve(Request{Action: "submit", Operation: op, RequestID: "r", Digest: strings.Repeat("0", 64), Payload: json.RawMessage(`{"a":1}`)}); r.Status != "rejected" {
		t.Fatal(r)
	}
	for _, a := range []string{"delete", "purge", "loss"} {
		if r := serve(Request{Action: a, Operation: op}); r.Status != "failed" {
			t.Fatal(a, r)
		}
	}
	_, sum, _ := Canonical([]byte(`{"a": 1}`))
	if r := serve(Request{Action: "submit", Operation: op, RequestID: "r", Digest: sum, Payload: json.RawMessage(`{"a":1}`)}); r.Phase != PhaseSubmitted {
		t.Fatal(r)
	}
	if r := serve(Request{Action: "submit", Operation: op, RequestID: "other", Digest: sum, Payload: json.RawMessage(`{"a":1}`)}); r.Status != "rejected" {
		t.Fatal(r)
	}
}

func TestStrictRefusesAmbiguousOrTrailingJSON(t *testing.T) {
	bad := []string{
		`{"version":1,"status":"ok","phase":"done","phase":"absent"}`,
		`{"version":1,"status":"ok","phase":"done","Phase":"absent"}`,
		`{"version":1,"status":"ok","Status":"ok"}`,
		`{"version":1,"status":"ok","destination":{"name":"a","name":"b","generation":1}}`,
		`{"version":1,"status":"ok","payload":{"a":1,"a":2}}`,
		`{"version":1,"status":"ok"}}`,
		`{"version":1,"status":"ok"}]`,
		`{"version":1,"status":"ok"} {"version":1}`,
		`{"version":1,"status":"ok"}x`,
		"{\"version\":1,\"status\":\"o\xffk\"}",
	}
	for _, b := range bad {
		var r Response
		if strict([]byte(b), &r) == nil {
			t.Fatalf("accepted %q", b)
		}
	}
	var r Response
	if err := strict([]byte(" {\"version\":1,\"status\":\"ok\",\"payload\":{\"a\":[1,{\"b\":2}]}}\n"), &r); err != nil || r.Status != "ok" {
		t.Fatal(err, r)
	}
	var e endpointsFile
	if err := strict([]byte(`{"version":1,"destinations":[{"name":"a","generation":1,"primary":{"argv":["/x"]},"reserve":{"argv":["/y"]}}]}`), &e); err != nil {
		t.Fatal("embedded identity refused", err)
	}
	for _, p := range []string{`{"a":1,"a":2}`, `{"a":{"b":1,"b":1}}`, `{"a":[{"b":1,"b":2}]}`, `{"a":1}}`, `{"a":1} {}`, "{\"a\":\"\xff\"}", `[]`, `null`} {
		if _, _, err := Canonical([]byte(p)); err == nil {
			t.Fatalf("payload accepted %q", p)
		}
	}
	if _, _, err := Canonical([]byte(" {\"a\": [1, {\"b\": 2}]}\n")); err != nil {
		t.Fatal(err)
	}
}

func TestApplyNeverRegresses(t *testing.T) {
	now := time.Now()
	for _, c := range []struct{ from, to string }{
		{PhaseDone, PhaseActive}, {PhaseDone, PhaseSubmitted}, {PhaseCancelled, PhaseCancelling},
		{PhaseDone, PhaseCancelled}, {PhaseFailed, PhaseDone}, {PhaseActive, PhaseSubmitted}, {PhaseCancelling, PhaseActive},
	} {
		r := &Record{Remote: c.from, RevokedAt: &now, Cancel: CancelConfirmed}
		if apply(r, c.to) || r.Remote != c.from || r.Cancel != CancelConfirmed {
			t.Fatalf("%s -> %s: %+v", c.from, c.to, r)
		}
	}
	r := &Record{Remote: PhaseActive}
	if !apply(r, PhaseDone) || r.Remote != PhaseDone || !apply(r, PhaseDone) || !apply(r, PhaseAbsent) || r.Remote != PhaseDone {
		t.Fatal(r)
	}
}

func TestSpoolBindsPayloadAndDestinationOnRead(t *testing.T) {
	h := privateHome(t)
	s := Spool{Queue: h.Dir, Identity: Identity{"lab", 1}, Role: "primary"}
	raw := []byte(`{"task": "test && check <file>"}`)
	_, sum, err := Canonical(raw)
	if err != nil {
		t.Fatal(err)
	}
	op := strings.Repeat("c", 32)
	req := Request{Version: 1, Action: "submit", Role: s.Role, Destination: s.Identity, Operation: op, RequestID: "job", Digest: sum, Payload: raw}
	input, _ := json.Marshal(req)
	if r, err := s.Serve(input); err != nil || r.Phase != PhaseSubmitted {
		t.Fatal(r, err)
	}
	other := s
	other.Identity.Generation++
	if _, err := other.take(); err == nil {
		t.Fatal("delivered a different generation")
	}
	path := filepath.Join(h.Dir, op+".json")
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	put(t, path, strings.Replace(string(b), "check", "altered", 1), 0o600)
	if _, err := s.take(); err == nil {
		t.Fatal("delivered tampered payload")
	}
	put(t, path, string(b), 0o600)
	if r, err := s.take(); err != nil || r.Phase != PhaseActive || r.Digest != sum {
		t.Fatal(r, err)
	}
}

func TestSpoolSerializesLogicalRequests(t *testing.T) {
	h := privateHome(t)
	s := Spool{Queue: h.Dir, Identity: Identity{"lab", 1}, Role: "reserve"}
	raw, digest, _ := Canonical([]byte(`{"task":"check"}`))
	req := Request{Version: 1, Role: "reserve", Destination: s.Identity, Action: "submit", RequestID: "task", Digest: digest, Payload: raw}
	sent := make(chan Response, 2)
	for _, ch := range []string{"a", "b"} {
		req.Operation = strings.Repeat(ch, 32)
		input, _ := json.Marshal(req)
		go func() { r, _ := s.Serve(input); sent <- r }()
	}
	a, b := <-sent, <-sent
	if b.Status == "ok" {
		a, b = b, a
	}
	if a.Phase != PhaseSubmitted || b.Reason != "request_conflict" {
		t.Fatal(a, b)
	}
	req.Action, req.Operation, req.Payload = "status", "", nil
	input, _ := json.Marshal(req)
	if r, err := s.Serve(input); err != nil || r.Operation != a.Operation || r.RequestID != req.RequestID {
		t.Fatal(r, err)
	}
	req.Digest = strings.Repeat("0", 64)
	input, _ = json.Marshal(req)
	if r, err := s.Serve(input); err != nil || r.Phase != PhaseAbsent || r.Operation != "" {
		t.Fatal(r, err)
	}
	if r, _ := s.take(); r.Phase != PhaseActive {
		t.Fatal(r)
	}
	if r, _ := s.take(); r.Phase != PhaseAbsent {
		t.Fatal(r)
	}
}

func TestRecoveryListValidation(t *testing.T) {
	h := privateHome(t)
	path := filepath.Join(h.Dir, "recovery.json")
	if _, why := h.RecoveryRequests(); why != "recovery_missing" {
		t.Fatal(why)
	}
	cases := map[string]string{
		`{"version":1,"requests":[]}`:                  "",
		`{"version":1,"requests":["a","b"]}`:           "",
		`{"version":1}`:                                "recovery_invalid",
		`{"version":2,"requests":["a"]}`:               "recovery_invalid",
		`{"version":1,"requests":["a","a"]}`:           "recovery_invalid",
		`{"version":1,"requests":["../a"]}`:            "recovery_invalid",
		`{"version":1,"requests":["a"],"all":1}`:       "recovery_invalid",
		`{"version":1,"requests":["a"]}{}`:             "recovery_invalid",
		`{"version":1,"version":1,"requests":[]}`:      "recovery_invalid",
		`{"version":1,"requests":["a"],"Requests":[]}`: "recovery_invalid",
	}
	for body, want := range cases {
		put(t, path, body, 0o600)
		if _, why := h.RecoveryRequests(); why != want {
			t.Fatal(body, why)
		}
	}
	put(t, path, `{"version":1,"requests":["a"]}`, 0o644)
	if _, why := h.RecoveryRequests(); why != "recovery_insecure" {
		t.Fatal(why)
	}
}

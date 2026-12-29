package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"fleet/internal/transport"
)

// TestMain lets the test binary act as a queue adapter process. The fault
// wrapper exists only here: operational code has no way to inject failures.
func TestMain(m *testing.M) {
	if len(os.Args) > 2 && os.Args[1] == "test-relay" {
		os.Exit(transport.RelayMain(os.Args[2:], os.Stdin, os.Stdout))
	}
	if len(os.Args) > 2 && os.Args[1] == "fleet-transport-cli" {
		os.Exit(transportCommand(os.Args[2:], os.Stdout, os.Stderr))
	}
	if len(os.Args) > 2 && os.Args[1] == "fleet-cli" {
		os.Exit(run(os.Args[2:], os.Stdout, os.Stderr))
	}
	if len(os.Args) > 2 && os.Args[1] == "fleet-transport-fault" {
		os.Exit(faultAdapter(os.Args[2], os.Args[3:]))
	}
	os.Exit(m.Run())
}

func faultAdapter(ctl string, args []string) int {
	in, _ := readAll(os.Stdin)
	var req transport.Request
	json.Unmarshal(in, &req)
	role := ""
	for i := range args {
		if args[i] == "--role" && i+1 < len(args) {
			role = args[i+1]
		}
	}
	id := req.RequestID
	if id == "" {
		id = "-"
	}
	f, err := os.OpenFile(filepath.Join(ctl, "actions.log"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err == nil {
		f.WriteString(role + " " + req.Action + " " + id + "\n")
		f.Close()
	}
	mode, _ := os.ReadFile(filepath.Join(ctl, role+".fault"))
	m := strings.TrimSpace(string(mode))
	if kind, action, ok := strings.Cut(m, ":"); ok && action == req.Action {
		switch kind {
		case "lose-after": // the queue writes, the reply is lost
			transport.SpoolMain(args, bytes.NewReader(in), &bytes.Buffer{})
			return 1
		case "hang-after": // the queue writes, then the caller is killed while waiting
			transport.SpoolMain(args, bytes.NewReader(in), &bytes.Buffer{})
			os.WriteFile(filepath.Join(ctl, "hanging"), nil, 0o600)
			for i := 0; i < 200; i++ {
				if _, err := os.Stat(filepath.Join(ctl, "release")); err == nil {
					break
				}
				time.Sleep(25 * time.Millisecond)
			}
			return 1
		}
	}
	switch m {
	case "down":
		return 1
	case "lose-before":
		if req.Action == "submit" {
			return 1
		}
	case "lose-after":
		if req.Action == "submit" {
			transport.SpoolMain(args, bytes.NewReader(in), &bytes.Buffer{})
			return 1
		}
	}
	return transport.SpoolMain(args, bytes.NewReader(in), os.Stdout)
}

func readAll(f *os.File) ([]byte, error) {
	var b bytes.Buffer
	_, err := b.ReadFrom(f)
	return b.Bytes(), err
}

type lab struct {
	t                        *testing.T
	home, ctl, primary, rsrv string
	effects                  string
}

func private(t *testing.T, dir string) string {
	t.Helper()
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	return dir
}

func writePrivate(t *testing.T, path string, v any) {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, b, 0o600); err != nil {
		t.Fatal(err)
	}
}

func newLab(t *testing.T) *lab {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	l := &lab{t: t, home: private(t, filepath.Join(root, "home")), ctl: private(t, filepath.Join(root, "ctl")),
		primary: private(t, filepath.Join(root, "primary")), rsrv: private(t, filepath.Join(root, "reserve")),
		effects: private(t, filepath.Join(root, "effects"))}
	t.Setenv("FLEET_TRANSPORT_HOME", l.home)
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	id := []string{"--name", "ryzen", "--generation", "2"}
	writePrivate(t, filepath.Join(l.home, "endpoints.json"), map[string]any{"version": 1, "destinations": []any{map[string]any{
		"name": "ryzen", "generation": 2,
		"primary": map[string]any{"argv": append([]string{exe, "fleet-transport-fault", l.ctl, "--queue", l.primary, "--mirror", l.rsrv, "--role", "primary"}, id...), "timeoutSeconds": 10},
		"reserve": map[string]any{"argv": append([]string{exe, "fleet-transport-fault", l.ctl, "--queue", l.rsrv, "--role", "reserve"}, id...), "timeoutSeconds": 10},
	}}})
	now := time.Now().UTC()
	grant := func(id, req, dst string, gen int, from, to time.Duration, sum string) map[string]any {
		g := map[string]any{"id": id, "requestId": req, "destination": map[string]any{"name": dst, "generation": gen},
			"issuedAt": now.Add(from), "expiresAt": now.Add(to)}
		if sum != "" {
			g["payloadSha256"] = sum
		}
		return g
	}
	writePrivate(t, filepath.Join(l.home, "policy.json"), map[string]any{"version": 1, "grants": []any{
		grant("g-ok", "req-ok", "ryzen", 2, -time.Minute, 30*time.Minute, ""),
		grant("g-revoke", "req-revoke", "ryzen", 2, -time.Minute, 30*time.Minute, ""),
		grant("g-after", "req-after", "ryzen", 2, -time.Minute, 30*time.Minute, ""),
		grant("g-before", "req-before", "ryzen", 2, -time.Minute, 30*time.Minute, ""),
		grant("g-down", "req-down", "ryzen", 2, -time.Minute, 30*time.Minute, ""),
		grant("g-old", "req-old", "ryzen", 2, -2*time.Hour, -90*time.Minute, ""),
		grant("g-other", "req-other", "ryzen", 3, -time.Minute, 30*time.Minute, ""),
		grant("g-pinned", "req-pinned", "ryzen", 2, -time.Minute, 30*time.Minute, strings.Repeat("0", 64)),
	}})
	return l
}

func (l *lab) fault(role, mode string) {
	path := filepath.Join(l.ctl, role+".fault")
	if mode == "" {
		os.Remove(path)
		return
	}
	if err := os.WriteFile(path, []byte(mode), 0o600); err != nil {
		l.t.Fatal(err)
	}
}

func (l *lab) log() []string {
	b, _ := os.ReadFile(filepath.Join(l.ctl, "actions.log"))
	return strings.Fields(strings.ReplaceAll(string(b), "\n", " | "))
}

func (l *lab) submits(req string) int {
	b, _ := os.ReadFile(filepath.Join(l.ctl, "actions.log"))
	return strings.Count(string(b), " submit "+req+"\n")
}

func (l *lab) send(code int, grant, req string, extra ...string) result {
	l.t.Helper()
	transportIn = strings.NewReader(`{"task": "write-marker", "request": "` + req + `"}`)
	args := append([]string{"transport", "send", "--to", "ryzen", "--generation", "2", "--grant", grant, "--request-id", req}, extra...)
	return command(l.t, code, args...)
}

func reason(r result) string {
	if len(r.Reasons) == 0 {
		return ""
	}
	return r.Reasons[0].Code
}

func record(t *testing.T, r result) map[string]any {
	t.Helper()
	m, ok := r.Data.(map[string]any)
	if !ok {
		t.Fatalf("no record: %+v", r)
	}
	return m
}

// worker plays the destination: it takes work from one queue, writes a
// single effect file per operation with O_EXCL, and finishes it, unless the
// queue reports a cancellation first.
func (l *lab) worker(role string) (string, bool) {
	l.t.Helper()
	args := []string{"--queue", l.primary, "--mirror", l.rsrv, "--role", "primary", "--name", "ryzen", "--generation", "2"}
	if role == "reserve" {
		args = []string{"--queue", l.rsrv, "--role", "reserve", "--name", "ryzen", "--generation", "2"}
	}
	do := func(req transport.Request) transport.Response {
		req.Version, req.Role, req.Destination = 1, role, transport.Identity{Name: "ryzen", Generation: 2}
		b, _ := json.Marshal(req)
		var out bytes.Buffer
		if transport.SpoolMain(args, bytes.NewReader(b), &out) != 0 {
			l.t.Fatal("worker spool failed")
		}
		var resp transport.Response
		if json.Unmarshal(out.Bytes(), &resp) != nil {
			l.t.Fatal(out.String())
		}
		return resp
	}
	took := do(transport.Request{Action: "take"})
	if took.Phase != transport.PhaseActive {
		return "", false
	}
	op := took.Operation
	if now := do(transport.Request{Action: "status", Operation: op}); now.Phase == transport.PhaseCancelling {
		do(transport.Request{Action: "acknowledge", Operation: op})
		return op, false
	}
	f, err := os.OpenFile(filepath.Join(l.effects, op), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		l.t.Fatal("effect written twice", op)
	}
	f.Close()
	do(transport.Request{Action: "finish", Operation: op, Result: transport.PhaseDone})
	return op, true
}

func (l *lab) effectCount() int {
	e, _ := os.ReadDir(l.effects)
	return len(e)
}

func TestTransportAuthorisationRefusals(t *testing.T) {
	l := newLab(t)
	for grant, want := range map[string]string{"g-missing": "no_grant", "g-ok": "grant_request_mismatch", "g-old": "grant_expired", "g-pinned": "grant_payload_mismatch"} {
		req := strings.Replace(grant, "g-", "req-", 1)
		if grant == "g-ok" {
			req = "req-other-id"
		}
		if r := l.send(3, grant, req); r.Status != "blocked" || reason(r) != want {
			t.Fatalf("%s: %+v", grant, r)
		}
	}
	if r := l.send(3, "g-other", "req-other"); reason(r) != "grant_destination_mismatch" {
		t.Fatal(r)
	}
	command(t, 2, "transport", "send", "--to", "ryzen", "--generation", "2", "--grant", "g-ok", "--request-id", "req-ok", "--fault", "lost-reply")
	command(t, 2, "transport", "purge", "--request-id", "req-ok")
	os.Chmod(filepath.Join(l.home, "policy.json"), 0o644)
	if r := l.send(3, "g-ok", "req-ok"); reason(r) != "policy_insecure" {
		t.Fatal(r)
	}
	if n := len(l.log()); n != 0 {
		t.Fatal("adapter called on refusal", l.log())
	}
	if e, _ := os.ReadDir(filepath.Join(l.home, "ops")); len(e) != 0 {
		t.Fatal("refusal left a claim")
	}
}

func TestTransportSendOnceRevokeAndRecover(t *testing.T) {
	l := newLab(t)

	// Single send: a repeated request never reaches the queue again.
	if r := l.send(0, "g-ok", "req-ok"); reason(r) != "submitted" || record(t, r)["state"] != "sent" {
		t.Fatal(r)
	}
	if r := l.send(0, "g-ok", "req-ok"); reason(r) != "already_claimed" || l.submits("req-ok") != 1 {
		t.Fatal(r, l.log())
	}
	if _, did := l.worker("primary"); !did {
		t.Fatal("no work")
	}
	if r := command(t, 0, "transport", "status", "--request-id", "req-ok", "--refresh"); reason(r) != "done" {
		t.Fatal(r)
	}

	// Revocation while active: the tombstone wins, no effect is written.
	l.send(0, "g-revoke", "req-revoke")
	args := []string{"--queue", l.primary, "--mirror", l.rsrv, "--role", "primary", "--name", "ryzen", "--generation", "2"}
	take, _ := json.Marshal(transport.Request{Version: 1, Action: "take", Role: "primary", Destination: transport.Identity{Name: "ryzen", Generation: 2}})
	var out bytes.Buffer
	if transport.SpoolMain(args, bytes.NewReader(take), &out) != 0 || !strings.Contains(out.String(), `"active"`) {
		t.Fatal(out.String())
	}
	var took transport.Response
	json.Unmarshal(out.Bytes(), &took)
	if r := command(t, 0, "transport", "revoke", "--request-id", "req-revoke"); reason(r) != "cancel_requested" {
		t.Fatal(r)
	}
	ack, _ := json.Marshal(transport.Request{Version: 1, Action: "acknowledge", Role: "primary", Destination: transport.Identity{Name: "ryzen", Generation: 2}, Operation: took.Operation})
	transport.SpoolMain(args, bytes.NewReader(ack), &bytes.Buffer{})
	if r := command(t, 0, "transport", "status", "--request-id", "req-revoke", "--refresh"); reason(r) != "cancelled" {
		t.Fatal(r)
	}

	// Reply lost after the queue accepted: ambiguous, never resent, the
	// reserve proves delivery and becomes the authority.
	l.fault("primary", "lose-after")
	if r := l.send(5, "g-after", "req-after"); r.Status != "uncertain" || reason(r) != "submit_unconfirmed" {
		t.Fatal(r)
	}
	if r := l.send(5, "g-after", "req-after"); reason(r) != "already_claimed" || l.submits("req-after") != 1 {
		t.Fatal(r)
	}
	l.fault("primary", "down")
	r := command(t, 0, "transport", "recover", "--request-id", "req-after")
	if reason(r) != "recovered" || record(t, r)["authority"] != "reserve" || record(t, r)["state"] != "sent" {
		t.Fatal(r)
	}
	if _, did := l.worker("reserve"); !did {
		t.Fatal("reserve had no work")
	}
	if r := command(t, 0, "transport", "status", "--request-id", "req-after", "--refresh"); reason(r) != "done" {
		t.Fatal(r)
	}

	// Lost before the queue wrote anything: the reserve proves absence and
	// the request is quarantined instead of resent.
	l.fault("primary", "lose-before")
	l.send(5, "g-before", "req-before")
	l.fault("primary", "down")
	if r := command(t, 3, "transport", "recover", "--request-id", "req-before"); reason(r) != "lost_no_resend" {
		t.Fatal(r)
	}
	if l.submits("req-before") != 1 {
		t.Fatal(l.log())
	}

	// Revocation with the primary down: pending, then settled on the reserve.
	l.fault("primary", "")
	l.send(0, "g-down", "req-down")
	l.fault("primary", "down")
	if r := command(t, 5, "transport", "revoke", "--request-id", "req-down"); reason(r) != "cancel_pending" {
		t.Fatal(r)
	}
	if r := command(t, 0, "transport", "recover", "--request-id", "req-down"); reason(r) != "recovered" || record(t, r)["cancel"] != "confirmed" {
		t.Fatal(r)
	}
	if op, _ := l.worker("reserve"); op != "" {
		t.Fatal("cancelled work was handed out")
	}

	if n := l.effectCount(); n != 2 {
		t.Fatalf("effects %d", n)
	}
	for i, w := range l.log() {
		if i%4 == 1 && !map[string]bool{"hello": true, "submit": true, "status": true, "cancel": true}[w] {
			t.Fatal("unexpected action", w, l.log())
		}
	}
	t.Log(strings.Join(l.log(), " "))
	list := command(t, 0, "transport", "list")
	if items, _ := list.Data.([]any); len(items) != 5 {
		t.Fatal(list)
	}
}

// A known request ID with another body, grant or destination is a conflict:
// nothing is submitted and the stored claim is left as it was.
func TestTransportRequestIDConflict(t *testing.T) {
	l := newLab(t)
	r := l.send(0, "g-ok", "req-ok")
	if reason(r) != "submitted" {
		t.Fatal(r)
	}
	path := filepath.Join(l.home, "ops", "req-ok.json")
	before, _ := os.ReadFile(path)
	if r := l.send(0, "g-ok", "req-ok"); reason(r) != "already_claimed" {
		t.Fatal(r)
	}
	transportIn = strings.NewReader(`{"task": "other", "request": "req-ok"}`)
	if r := command(t, 3, "transport", "send", "--to", "ryzen", "--generation", "2", "--grant", "g-ok", "--request-id", "req-ok"); reason(r) != "request_conflict" {
		t.Fatal("payload", r)
	}
	if r := l.send(3, "g-revoke", "req-ok"); reason(r) != "request_conflict" {
		t.Fatal("grant", r)
	}
	transportIn = strings.NewReader(`{"task": "write-marker", "request": "req-ok"}`)
	if r := command(t, 3, "transport", "send", "--to", "ryzen", "--generation", "3", "--grant", "g-ok", "--request-id", "req-ok"); reason(r) != "request_conflict" {
		t.Fatal("destination", r)
	}
	// An ambiguous body is refused before any claim or submit.
	h := transport.Home{Dir: l.home}
	for _, body := range []string{`{"task": "a", "task": "b"}`, `{"task": "a"}}`} {
		if _, err := h.Send("g-revoke", "req-revoke", transport.Identity{Name: "ryzen", Generation: 2}, []byte(body)); err != transport.ErrInput {
			t.Fatal(body, err)
		}
	}
	after, _ := os.ReadFile(path)
	if l.submits("req-ok") != 1 || l.submits("req-revoke") != 0 || !bytes.Equal(before, after) {
		t.Fatal(l.log())
	}
}

// After the reserve took or cancelled work on its own, the primary that
// comes back must neither hand it out again nor overwrite the reserve copy.
func TestTransportMirrorNoDoubleDeliveryAfterPrimaryReturns(t *testing.T) {
	l := newLab(t)
	op := func(r result) string { return record(t, r)["operation"].(string) }
	files := func(o string) [2][]byte {
		a, _ := os.ReadFile(filepath.Join(l.primary, o+".json"))
		b, _ := os.ReadFile(filepath.Join(l.rsrv, o+".json"))
		return [2][]byte{a, b}
	}

	done := op(l.send(0, "g-ok", "req-ok"))
	cancelled := op(l.send(0, "g-revoke", "req-revoke"))
	taken := op(l.send(0, "g-down", "req-down"))
	l.fault("primary", "down")
	if r := command(t, 0, "transport", "recover", "--request-id", "req-ok"); reason(r) != "recovered" || record(t, r)["authority"] != "reserve" {
		t.Fatal(r)
	}
	if got, did := l.worker("reserve"); !did || got != done {
		t.Fatal("reserve did not run", got)
	}
	command(t, 5, "transport", "revoke", "--request-id", "req-revoke")
	if r := command(t, 0, "transport", "recover", "--request-id", "req-revoke"); record(t, r)["cancel"] != "confirmed" {
		t.Fatal(r)
	}
	// The reserve worker takes the third request and is still running.
	rargs := []string{"--queue", l.rsrv, "--role", "reserve", "--name", "ryzen", "--generation", "2"}
	take, _ := json.Marshal(transport.Request{Version: 1, Action: "take", Role: "reserve", Destination: transport.Identity{Name: "ryzen", Generation: 2}})
	var out bytes.Buffer
	if transport.SpoolMain(rargs, bytes.NewReader(take), &out) != 0 || !strings.Contains(out.String(), taken) {
		t.Fatal(out.String())
	}

	l.fault("primary", "")
	snap := map[string][2][]byte{}
	for _, o := range []string{done, cancelled, taken} {
		snap[o] = files(o)
		if bytes.Equal(snap[o][0], snap[o][1]) {
			t.Fatal("reserve copy did not move", o)
		}
	}
	if got, did := l.worker("primary"); got != "" || did {
		t.Fatal("primary handed out work the reserve owns", got)
	}
	pargs := []string{"--queue", l.primary, "--mirror", l.rsrv, "--role", "primary", "--name", "ryzen", "--generation", "2"}
	for _, o := range []string{done, cancelled, taken} {
		for _, a := range []string{"status", "cancel"} {
			b, _ := json.Marshal(transport.Request{Version: 1, Action: a, Role: "primary", Destination: transport.Identity{Name: "ryzen", Generation: 2}, Operation: o})
			out.Reset()
			if transport.SpoolMain(pargs, bytes.NewReader(b), &out) != 0 || !strings.Contains(out.String(), "mirror_diverged") {
				t.Fatal(a, out.String())
			}
		}
		if now := files(o); !bytes.Equal(now[0], snap[o][0]) || !bytes.Equal(now[1], snap[o][1]) {
			t.Fatal("divergent copy overwritten", o)
		}
	}
	if r := command(t, 0, "transport", "status", "--request-id", "req-ok", "--refresh"); reason(r) != "done" {
		t.Fatal(r)
	}
	if n := l.effectCount(); n != 1 {
		t.Fatalf("effects %d", n)
	}
}

func TestTransportInvalidPayloadIsUsageError(t *testing.T) {
	l := newLab(t)
	previous := transportIn
	defer func() { transportIn = previous }()
	for _, value := range []string{"[]", `{"a":1,"a":2}`, `{}` + "]"} {
		transportIn = strings.NewReader(value)
		got := command(t, 2, "transport", "send", "--to", "ryzen", "--generation", "2", "--grant", "g-ok", "--request-id", "req-ok")
		if reason(got) != "invalid_payload" || l.submits("req-ok") != 0 {
			t.Fatal(got)
		}
	}
}

func TestTransportWatcherRecoversAndStopsAtTerminal(t *testing.T) {
	l := newLab(t)
	l.fault("primary", "lose-after")
	l.send(5, "g-after", "req-after")
	command(t, 0, "transport", "watch", "--once")
	if _, ok := l.worker("reserve"); !ok {
		t.Fatal("expected one recovered operation")
	}
	command(t, 0, "transport", "watch", "--once")
	n := len(l.log())
	command(t, 0, "transport", "watch", "--once")
	r := record(t, command(t, 0, "transport", "status", "--request-id", "req-after"))
	if r["authority"] != "reserve" || r["remote"] != "done" || len(l.log()) != n || l.submits("req-after") != 1 || l.effectCount() != 1 {
		t.Fatal(r, l.log())
	}
	l.fault("primary", "lose-before")
	l.send(5, "g-before", "req-before")
	command(t, 3, "transport", "watch", "--once")
	command(t, 3, "transport", "watch", "--once")
	if l.submits("req-before") != 1 || l.effectCount() != 1 {
		t.Fatal(l.log())
	}
}

//go:build unix

package executor

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func receiptExecutor(t *testing.T, heavy bool) (*Executor, PoolRequest) {
	t.Helper()
	e := local(t, heavy, idle)
	for k, m := range e.inv.Machines {
		m.Environment = "test-" + k
		e.inv.Machines[k] = m
	}
	return e, PoolRequest{RequestID: "Request-1_x.9", Source: "beta", Target: "alfa", Pool: "own", Environment: "test-alfa", Home: true, Args: []string{"/bin/sh", "-c", "exit 7"}}
}

func TestPoolReceiptValidation(t *testing.T) {
	_, req := receiptExecutor(t, false)
	q := req.ReceiptQuery()
	raw, _ := json.Marshal(req)
	if !q.Valid() || q.IntentSHA256 != fmt.Sprintf("%x", sha256.Sum256(raw)) {
		t.Fatal(q)
	}
	for _, id := range []string{"", "_id", "-bad", "../id", "a/../b", "a\n", "há", "a b", strings.Repeat("x", 97)} {
		if ValidPoolRequestID(id) {
			t.Errorf("accepted id %q", id)
		}
	}
	for _, id := range []string{"7", req.RequestID, strings.Repeat("x", 96)} {
		if !ValidPoolRequestID(id) {
			t.Errorf("refused id %q", id)
		}
	}
	for _, bad := range []func(*PoolReceiptQuery){
		func(q *PoolReceiptQuery) { q.Source = "" }, func(q *PoolReceiptQuery) { q.Target = "/" },
		func(q *PoolReceiptQuery) { q.Environment = "" }, func(q *PoolReceiptQuery) { q.Pool = "" },
		func(q *PoolReceiptQuery) { q.Direct = true }, func(q *PoolReceiptQuery) { q.Pool = "cloud" },
		func(q *PoolReceiptQuery) { q.IntentSHA256 = strings.Repeat("A", 64) },
	} {
		v := q
		bad(&v)
		if v.Valid() {
			t.Error(v)
		}
	}
	now := time.Now().UTC()
	yesterday := now.Add(-time.Hour)
	code, minus, tooLarge := 255, -1, 256
	r := PoolReceipt{Version: 1, PoolReceiptQuery: q, State: "completed", ReservedAt: now, FinishedAt: &now, ExitCode: &code}
	if !r.Valid() {
		t.Fatal(r)
	}
	for _, bad := range []func(*PoolReceipt){
		func(r *PoolReceipt) { r.Version = 2 }, func(r *PoolReceipt) { r.State = "ok" }, func(r *PoolReceipt) { r.ReservedAt = time.Time{} },
		func(r *PoolReceipt) { r.State = "missing" }, func(r *PoolReceipt) { r.State = "uncertain" }, func(r *PoolReceipt) { r.ExitCode = nil },
		func(r *PoolReceipt) { r.ExitCode = &minus }, func(r *PoolReceipt) { r.ExitCode = &tooLarge },
		func(r *PoolReceipt) { r.FinishedAt = nil }, func(r *PoolReceipt) { r.FinishedAt = &yesterday },
	} {
		v := r
		bad(&v)
		if v.Valid() {
			t.Error(v)
		}
	}
}

func TestPoolReceiptSingleReservation(t *testing.T) {
	e, req := receiptExecutor(t, false)
	req.Args = []string{"/bin/sh", "-c", `printf x >>effect; exit 255`}
	q := req.ReceiptQuery()
	r, err := e.ReadPoolReceipt(q)
	if err != nil || !r.Valid() || r.State != "missing" || exists(filepath.Join(e.home, ".local")) {
		t.Fatal(r, err)
	}
	var wg sync.WaitGroup
	var wins atomic.Int32
	for range 24 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			switch code := e.RunInPool(req, nil, io.Discard, io.Discard); code {
			case 255:
				wins.Add(1)
			case 3:
			default:
				t.Errorf("unexpected code %d", code)
			}
		}()
	}
	wg.Wait()
	b, err := os.ReadFile(filepath.Join(e.home, "effect"))
	if wins.Load() != 1 || err != nil || string(b) != "x" {
		t.Fatal(wins.Load(), string(b), err)
	}
	r, err = e.ReadPoolReceipt(q)
	if err != nil || !r.Valid() || r.State != "completed" || *r.ExitCode != 255 || r.PoolReceiptQuery != q {
		t.Fatal(r, err)
	}
	for _, change := range []func(*PoolRequest){
		func(req *PoolRequest) { req.Source = "alfa" }, func(req *PoolRequest) { req.Args = []string{"/bin/echo", "changed"} },
		func(req *PoolRequest) { req.Pool = "elsewhere" }, func(req *PoolRequest) { req.Pool = ""; req.Direct = true },
	} {
		dup := req
		change(&dup)
		if e.RunInPool(dup, nil, io.Discard, io.Discard) != 3 {
			t.Fatal("second intent accepted")
		}
		if _, err := e.ReadPoolReceipt(dup.ReceiptQuery()); err == nil {
			t.Fatal("wrong query")
		}
	}
}

func TestPoolReceiptTracksChild(t *testing.T) {
	for _, tc := range []struct {
		name, cmd, state string
		code             int
	}{
		{"zero", "true", "completed", 0}, {"failure", "exit 7", "completed", 7}, {"signalled", "kill -TERM $$", "completed", 143},
		{"invalid", "exit 0", "refused", 1}, {"pressure", "exit 0", "refused", 1}, {"missing", "exit 0", "refused", 1},
	} {
		t.Run(tc.name, func(t *testing.T) {
			e, req := receiptExecutor(t, false)
			req.Pool = ""
			req.Direct = true
			req.Source = req.Target
			req.Args = []string{"/bin/sh", "-c", `cat; printf "%s|%s" "$PWD" "$1"; echo secret-output >&2; ` + tc.cmd, "test", "secret-argument"}
			switch tc.name {
			case "pressure":
				held, err := e.slot(0, true)
				if err != nil {
					t.Fatal(err)
				}
				defer held.Close()
			case "missing":
				req.Args[0] = filepath.Join(e.home, "missing")
			case "invalid":
				req.Args[1] = "\x00"
			}
			var out, stderr bytes.Buffer
			got := e.RunInPool(req, strings.NewReader("secret-input"), &out, &stderr)
			r, err := e.FetchPoolReceipt(context.Background(), req.ReceiptQuery())
			if got != tc.code || err != nil || !r.Valid() || r.State != tc.state || *r.ExitCode != tc.code {
				t.Fatal(got, r, err, stderr.String())
			}
			if tc.state == "completed" && (out.String() != "secret-input"+e.home+"|secret-argument" || stderr.String() != "secret-output\n") {
				t.Fatal("changed streams")
			}
			if tc.state == "refused" && out.Len() != 0 {
				t.Fatal("unexpected output")
			}
			filepath.Walk(e.home, func(p string, st os.FileInfo, err error) error {
				if err != nil {
					t.Fatal(err)
				}
				if strings.Contains(p, req.RequestID) {
					t.Fatal("ID in file name")
				}
				if st.Mode().IsRegular() {
					b, err := os.ReadFile(p)
					if err != nil || st.Mode().Perm() != 0600 || bytes.Contains(b, []byte("secret-")) || bytes.Contains(b, []byte("/bin/sh")) || bytes.Contains(b, []byte(e.home)) {
						t.Fatal("privacy", p, err)
					}
				}
				return nil
			})
		})
	}
}

func TestPoolReceiptTombstone(t *testing.T) {
	e, req := receiptExecutor(t, false)
	claim, err := e.reservePoolReceipt(req.ReceiptQuery())
	if err != nil || !claim.Valid() || claim.State != "uncertain" {
		t.Fatal(claim, err)
	}
	q := req.ReceiptQuery()
	if r, err := e.ReadPoolReceipt(q); err != nil || !r.Valid() || r.State != "uncertain" {
		t.Fatal(r, err)
	}
	if e.RunInPool(req, nil, io.Discard, io.Discard) != 3 {
		t.Fatal("ambiguous claim allowed a retry")
	}
	if err := e.finishPoolReceipt(claim, "completed", 7); err != nil {
		t.Fatal(err)
	}
	if err := e.finishPoolReceipt(claim, "completed", 0); err == nil {
		t.Fatal("overwrote result")
	}
	if r, err := e.ReadPoolReceipt(q); err != nil || !r.Valid() || *r.ExitCode != 7 {
		t.Fatal(r, err)
	}
}

func TestPoolReceiptCorruption(t *testing.T) {
	for _, bad := range []string{"claim-empty", "claim-absent", "claim-public", "done-owner", "done-unexpected", "done-link", "claim-link", "folder-link", "wrong-date", "done-hardlink", "done-trailing", "done-duplicated", "parent-link"} {
		t.Run(bad, func(t *testing.T) {
			e, req := receiptExecutor(t, false)
			q := req.ReceiptQuery()
			if e.RunInPool(req, nil, io.Discard, io.Discard) != 7 {
				t.Fatal("first run")
			}
			base := filepath.Join(e.home, ".local", "state", "fleet", "pool-receipts")
			d := filepath.Join(base, fmt.Sprintf("%x", sha256.Sum256([]byte(req.RequestID))))
			claim, done := filepath.Join(d, "claim.json"), filepath.Join(d, "done.json")
			b, err := os.ReadFile(done)
			if err != nil {
				t.Fatal(err)
			}
			replaceByLink := func(path string) error {
				if err := os.Rename(path, path+"-old"); err != nil {
					return err
				}
				return os.Symlink(path+"-old", path)
			}
			switch bad {
			case "claim-empty":
				err = os.Truncate(claim, 0)
			case "claim-absent":
				err = os.Remove(claim)
			case "claim-public":
				err = os.Chmod(claim, 0644)
			case "done-owner":
				err = os.Chmod(done, 0400)
			case "done-unexpected":
				err = os.WriteFile(done, bytes.Replace(b, []byte("{"), []byte(`{"payload":1,`), 1), 0600)
			case "done-link":
				err = replaceByLink(done)
			case "claim-link":
				err = replaceByLink(claim)
			case "folder-link":
				err = replaceByLink(d)
			case "parent-link":
				err = replaceByLink(base)
			case "done-hardlink":
				err = os.Link(done, done+".other")
			case "done-trailing":
				err = os.WriteFile(done, append(b, []byte("{}")...), 0600)
			case "done-duplicated":
				err = os.WriteFile(done, bytes.Replace(b, []byte("{"), []byte(`{"Version":1,`), 1), 0600)
			case "wrong-date":
				var r PoolReceipt
				if err = json.Unmarshal(b, &r); err != nil {
					t.Fatal(err)
				}
				r.ReservedAt = r.ReservedAt.Add(-time.Second)
				b, err = json.Marshal(r)
				if err != nil {
					t.Fatal(err)
				}
				err = os.WriteFile(done, b, 0600)
			}
			if err != nil {
				t.Fatal(err)
			}
			if _, err := e.ReadPoolReceipt(q); err == nil {
				t.Fatal("accepted corrupt receipt")
			}
			if code := e.RunInPool(req, nil, io.Discard, io.Discard); code != 3 && code != 4 {
				t.Fatal("retried with corrupt receipt", code)
			}
		})
	}
}

func TestPoolReceiptSSH(t *testing.T) {
	e, req := receiptExecutor(t, false)
	t.Setenv("PATH", e.home)
	req.Source, req.Target, req.Environment = "alfa", "beta", "test-beta"
	q := req.ReceiptQuery()
	reply, _ := json.Marshal(PoolReceipt{Version: 1, State: "missing", PoolReceiptQuery: q})
	script := filepath.Join(e.home, "ssh")
	query, _ := json.Marshal(q)
	testSSH := func(action, response string) {
		t.Helper()
		expected := strings.Join(sshArgs("beta.invalid", `"$HOME/.local/bin/fleet" `+action, true), " ")
		if !strings.Contains(expected, " -oConnectTimeout=12 ") {
			t.Fatal(expected)
		}
		body := `#!/bin/sh
[ "$*" = '` + expected + `' ] || exit 92
/bin/cat > "$HOME/requested"
` + response
		if err := os.WriteFile(script, []byte(body), 0700); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("HOME", e.home)
	testSSH("pool-receipt", `printf '%s' '`+string(reply)+`'`)
	if r, err := e.FetchPoolReceipt(context.Background(), q); err != nil || !r.Valid() || r.State != "missing" {
		t.Fatal(r, err)
	}
	sent, err := os.ReadFile(filepath.Join(e.home, "requested"))
	if err != nil || !bytes.Equal(bytes.TrimSpace(sent), query) {
		t.Fatal("query leaked fields", err)
	}
	for _, failure := range []string{
		`printf '%s' '` + string(reply) + `{}'`,
		`printf '%s' '` + strings.Replace(string(reply), q.Source, "other", 1) + `'`,
		`printf '%s' '` + strings.Replace(string(reply), "{", `{"extra":1,`, 1) + `'`,
		`printf '%s' '` + strings.Replace(string(reply), "{", `{"version":1,`, 1) + `'`,
		`printf '%s' '` + string(reply) + `';printf '%20000s' x`,
		`echo secret >&2;exit 255`,
	} {
		testSSH("pool-receipt", failure)
		if _, err := e.FetchPoolReceipt(context.Background(), q); err == nil || strings.Contains(err.Error(), "secret") {
			t.Fatal("invalid reply", err)
		}
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := e.FetchPoolReceipt(ctx, q); err == nil {
		t.Fatal("cancelled context")
	}
	for _, id := range []string{req.RequestID, ""} {
		req.RequestID = id
		testSSH("pool-exec", "exit 7")
		if n := e.DispatchPool(req, io.Discard, io.Discard); n != 7 {
			t.Fatal(n)
		}
		want, _ := json.Marshal(req)
		b, err := os.ReadFile(filepath.Join(e.home, "requested"))
		if err != nil || !bytes.Equal(b, want) || (id == "" && bytes.Contains(b, []byte("requestId"))) {
			t.Fatal("unexpected protocol", err)
		}
	}
}

func TestPoolReceiptNoProofFromHeavy(t *testing.T) {
	for _, status := range []string{"0", "7", "255"} {
		t.Run(status, func(t *testing.T) {
			e, req := receiptExecutor(t, true)
			req.Args = []string{"/bin/sh", "-c", "echo go > effect", "task", "secret-arg"}
			heavy := filepath.Join(e.home, ".local", "bin", "heavy")
			write(t, heavy, `#!/bin/sh
[ "$#" = 7 ] && [ "$1" = -L ] && [ "$2" = -- ] && [ "$3" = /bin/sh ] && [ "$4" = -c ] && [ "$6" = fleet-receipt ] || exit 98
case "$*" in *secret-arg*) exit 99;; esac
/bin/cat <&3 >/dev/null
echo heavy
exit `+status+"\n")
			if err := os.Chmod(heavy, 0700); err != nil {
				t.Fatal(err)
			}
			var out bytes.Buffer
			if code := e.RunInPool(req, nil, &out, io.Discard); code != 5 || out.String() != "heavy\n" {
				t.Fatal(code, out.String())
			}
			r, err := e.ReadPoolReceipt(req.ReceiptQuery())
			if err != nil || !r.Valid() || r.State != "uncertain" || exists(filepath.Join(e.home, "effect")) {
				t.Fatal(r, err)
			}
			if e.RunInPool(req, nil, io.Discard, io.Discard) != 3 {
				t.Fatal("retried heavy")
			}
		})
	}
}

func TestPoolReceiptInsideHeavy(t *testing.T) {
	e, req := receiptExecutor(t, true)
	req.Args = []string{"/bin/sh", "-c", `cat; printf "%s|%s" "$1" "$2"; echo synthetic-error >&2; exit 7`, "test", "$HOME", ""}
	q := req.ReceiptQuery()
	if _, err := e.reservePoolReceipt(q); err != nil {
		t.Fatal(err)
	}
	key, err := e.queueKey(7462)
	if err != nil {
		t.Fatal(err)
	}
	launch := poolLaunch{Key: key, Ticket: strings.Repeat("a", 64), Request: req}
	path, err := e.poolTicketPath(q, launch.Ticket)
	if err != nil || os.Mkdir(path, 0700) != nil {
		t.Fatal("ticket", err)
	}
	var out, stderr bytes.Buffer
	measure, _ := idle()
	e.resources = func() (Resources, error) { return measure, nil }
	run := func(launch poolLaunch, want int) {
		t.Helper()
		data, err := json.Marshal(launch)
		if err != nil {
			t.Fatal(err)
		}
		if code := e.receivePoolLaunch(data, strings.NewReader("input"), &out, &stderr); code != want {
			t.Fatal(code, want)
		}
	}
	run(launch, 3)
	measure.scope = "heavy-sh-7462.scope"
	measure.Scopes = 1
	measure.FreeRAM = 0
	run(launch, 3)
	measure.FreeRAM = 8 * gib
	for _, change := range []func(*poolLaunch){
		func(l *poolLaunch) { l.Key += "a" }, func(l *poolLaunch) { l.Ticket = strings.Repeat("b", 64) },
		func(l *poolLaunch) { l.Request.Args = []string{"/bin/echo", "other"} },
	} {
		copy := launch
		change(&copy)
		run(copy, 3)
	}
	if !exists(path) || out.Len() != 0 || stderr.Len() != 0 {
		t.Fatal("early launch")
	}
	run(launch, 7)
	run(launch, 3)
	if exists(path) || out.String() != "input$HOME|" || stderr.String() != "synthetic-error\n" {
		t.Fatal("replay or changed streams", out.String(), stderr.String())
	}
	r, err := e.ReadPoolReceipt(q)
	if err != nil || !r.Valid() || r.State != "completed" || *r.ExitCode != 7 {
		t.Fatal(r, err)
	}
}

func TestPoolReceiptClockRegression(t *testing.T) {
	e, req := receiptExecutor(t, false)
	q := req.ReceiptQuery()
	claim, err := e.reservePoolReceipt(q)
	if err != nil {
		t.Fatal(err)
	}
	e.now = func() time.Time { return claim.ReservedAt.Add(-time.Hour) }
	if e.finishPoolReceipt(claim, "completed", 0) == nil {
		t.Fatal("clock regression accepted")
	}
	if r, err := e.ReadPoolReceipt(q); err != nil || !r.Valid() || r.State != "uncertain" {
		t.Fatal(r, err)
	}
}

func TestPoolReceiptHeavyPreservesPlaywrightDefault(t *testing.T) {
	home := dir(t)
	original := []string{"/usr/bin/nice", "-n", "15", "/tools/playwright", "test", "--grep", "a b"}
	if got := strings.Join(heavyPoolArgs(home, original), " "); got != "/usr/bin/nice -n 15 /tools/playwright test --workers=2 --grep a b" {
		t.Fatal(got)
	}
	for _, args := range [][]string{
		{"echo", "test", "value"}, {"playwright", "show-report"},
		{"/bin/echo", "playwright", "test"}, {"cat", "/tmp/playwright", "test"},
		{"nice", "-n", "15", "/bin/echo", "playwright", "test"},
		{"node", "app.js", "/other/playwright/cli.js", "test"},
		{"playwright", "show-report", "test"}, {"npx", "other", "playwright", "test"},
		{"pnpm", "exec"}, {"nice", "-n", "bad", "playwright", "test"},
		{"playwright", "test", "--workers", "3"}, {"playwright", "test", "-j2"},
	} {
		if strings.Join(heavyPoolArgs(home, args), " ") != strings.Join(args, " ") {
			t.Fatal(args)
		}
	}
	for _, args := range [][]string{{"npx", "playwright", "test"}, {"pnpm", "exec", "playwright", "test"}, {"bunx", "playwright", "test"}, {"node", "/tools/@playwright/test/cli.js", "test"}} {
		if got := heavyPoolArgs(home, args); len(got) != len(args)+1 || got[len(args)] != "--workers=2" {
			t.Fatal(got)
		}
	}
	write(t, filepath.Join(home, "playwright.config.ts"), "export default {\n  workers : 1,\n};\n")
	if got := strings.Join(heavyPoolArgs(home, original), " "); got != "/usr/bin/nice -n 15 /tools/playwright test --grep a b" {
		t.Fatal(got)
	}
	write(t, filepath.Join(home, "custom", "playwright.config.mjs"), "workers: 3")
	args := []string{"node", "/tools/@playwright/test/cli.js", "test", "--config=custom"}
	if strings.Join(heavyPoolArgs(home, args), " ") != strings.Join(args, " ") {
		t.Fatal(args)
	}
}

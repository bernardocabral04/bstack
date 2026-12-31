package executor

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"testing"
	"time"
)

func TestSyncPreviewDoesNotContactDestination(t *testing.T) {
	p := newPair(t)
	write(t, filepath.Join(p.srcRepo, "a.txt"), "dois\n")
	got := p.mustCLI(t, p.src, "sync", "beta", p.dstRepo, "--kind", "edit")
	if !slices.Equal(strs(got["files"]), []string{"a.txt"}) || got["origin"] != "example.invalid/equipa/projeto" ||
		got["destination"] != p.dstRepo || len(p.remoteSeen) != 0 {
		t.Fatalf("%v, remoto %v", got, p.remoteSeen)
	}
}

// The full edit cycle: sync, change on the destination, collect, integrate,
// finish and gc once the retention ends.
func TestEditCycleDirect(t *testing.T) {
	p := newPair(t)
	write(t, filepath.Join(p.srcRepo, "a.txt"), "dois\n")
	write(t, filepath.Join(p.srcRepo, "novo.txt"), "novo\n")
	prep := p.mustCLI(t, p.src, "sync", "beta", p.dstRepo, "--kind=edit", "--include", "novo.txt", "--apply")
	id, tree := prep["id"].(string), prep["path"].(string)
	if !token.MatchString(id) || tree != filepath.Join(p.dst.state, "trees", id) {
		t.Fatalf("%v", prep)
	}
	if b, _ := os.ReadFile(filepath.Join(tree, "novo.txt")); string(b) != "novo\n" {
		t.Fatalf("novo.txt %q", b)
	}
	if !slices.Equal(p.remoteSeen, []string{"preflight", "prepare"}) {
		t.Fatal(p.remoteSeen)
	}
	write(t, filepath.Join(tree, "a.txt"), "tres\n")
	write(t, filepath.Join(tree, "extra.txt"), "x\n")
	write(t, filepath.Join(tree, "ruido.log"), "ignorado\n")

	preview := p.mustCLI(t, p.src, "collect", id)
	if preview["mode"] != "direct" || !slices.Equal(strs(preview["omitted"]), []string{"extra.txt"}) {
		t.Fatalf("%v", preview)
	}
	if code, _, errOut := p.cli(t, p.src, "collect", id, "--apply"); code != 1 || !strings.Contains(errOut, "--omit") {
		t.Fatalf("collect sem --omit: %d %q", code, errOut)
	}
	if code, _, errOut := p.cli(t, p.src, "finish", id); code != 1 || !strings.Contains(errOut, "Falta recolher") {
		t.Fatalf("finish antes de integrar: %d %q", code, errOut)
	}
	p.mustCLI(t, p.src, "collect", id, "--omit", "extra.txt", "--apply")
	if b, _ := os.ReadFile(filepath.Join(p.srcRepo, "a.txt")); string(b) != "tres\n" {
		t.Fatalf("a.txt %q", b)
	}
	// Direct apply touches the work tree only. The result still has to be committed.
	if code, _, _ := p.cli(t, p.src, "finish", id); code != 1 {
		t.Fatal("finish sem commit")
	}
	sh(t, p.env, p.srcRepo, "add", "a.txt", "novo.txt")
	sh(t, p.env, p.srcRepo, "commit", "-q", "-m", "resultado")
	done := p.mustCLI(t, p.src, "finish", id)
	want := float64(p.clock.Unix()) + Retention.Seconds()
	if done["expires"] != want {
		t.Fatalf("%v, want expires %v", done, want)
	}
	if _, err := os.Stat(filepath.Join(p.src.state, "outgoing", id+".json")); !os.IsNotExist(err) {
		t.Fatal("registo de origem ficou")
	}
	// Repeating finish on the destination is idempotent.
	meta, _, err := readIncoming(filepath.Join(p.dst.state, "incoming", id+".json"))
	if err != nil || meta.confirmation == nil || len(meta.Include) != 0 {
		t.Fatalf("%+v %v", meta, err)
	}
	if again, err := p.src.Call("beta", "finish", map[string]any{"id": id, "verified": meta.Verified, "include": []string{}}); err != nil ||
		!bytes.Contains(again, []byte(`"confirmed": true`)) {
		t.Fatalf("%s %v", again, err)
	}

	// Before the deadline gc says nothing; extra.txt then blocks it.
	if got := p.mustCLI(t, p.dst, "gc", "local", "--apply"); len(got) != 0 {
		t.Fatalf("%v", got)
	}
	p.clock = p.clock.Add(Retention + time.Second)
	if got := p.mustCLI(t, p.dst, "gc", "local"); !strings.HasPrefix(got[id].(string), "preservada") {
		t.Fatalf("%v", got)
	}
	os.Remove(filepath.Join(tree, "extra.txt"))
	os.Remove(filepath.Join(tree, "ruido.log"))
	if got := p.mustCLI(t, p.dst, "gc", "local"); got[id] != "elegível" {
		t.Fatalf("%v", got)
	}
	if got := p.mustCLI(t, p.dst, "gc", "local", "--apply"); got[id] != "removida" {
		t.Fatalf("%v", got)
	}
	if _, err := os.Stat(tree); !os.IsNotExist(err) {
		t.Fatal("worktree ficou")
	}
	if _, err := os.Stat(filepath.Join(p.dst.state, "finished", id+".json")); err != nil {
		t.Fatal("sem recibo")
	}
	// The receipt answers a late finish.
	if _, err := p.src.Call("beta", "finish", map[string]any{"id": id, "verified": meta.Verified, "include": []string{}}); err != nil {
		t.Fatal(err)
	}
	if _, err := p.src.Call("beta", "finish", map[string]any{"id": id, "verified": "0", "include": []string{}}); err == nil {
		t.Fatal("recibo aceitou outra confirmação")
	}
}

func TestCheckTaskIsRemovedOnFinish(t *testing.T) {
	p := newPair(t)
	prep := p.mustCLI(t, p.src, "sync", "beta", p.dstRepo, "--kind", "check", "--apply")
	id := prep["id"].(string)
	done := p.mustCLI(t, p.src, "finish", id)
	cleanup, _ := done["cleanup"].(map[string]any)
	if cleanup[id] != "removida" {
		t.Fatalf("%v", done)
	}
	if out := sh(t, p.env, p.dstRepo, "worktree", "list"); strings.Contains(out, id) {
		t.Fatal(out)
	}
	if out := sh(t, p.env, p.dstRepo, "for-each-ref", "refs/agent-home/"); out != "" {
		t.Fatal(out)
	}
}

func TestFinishKeepsSourceUntilConfirmed(t *testing.T) {
	for _, step := range []string{"before-delivery", "lost-reply"} {
		t.Run(step, func(t *testing.T) {
			p := newPair(t)
			write(t, filepath.Join(p.srcRepo, "a.txt"), "dois\n")
			prep := p.mustCLI(t, p.src, "sync", "beta", p.dstRepo, "--kind", "check", "--apply")
			id := prep["id"].(string)
			file := filepath.Join(p.src.state, "outgoing", id+".json")
			ref := p.src.taskRefPrefix() + id
			before, err := os.ReadFile(file)
			if err != nil {
				t.Fatal(err)
			}
			send := p.src.transport
			attempts := 0
			p.src.transport = func(name string, m Machine, op string, req []byte) ([]byte, error) {
				attempts++
				if op != "finish" || attempts != 1 {
					t.Fatalf("unexpected request %s on attempt %d", op, attempts)
				}
				if step == "lost-reply" {
					if _, err := send(name, m, op, req); err != nil {
						t.Fatal(err)
					}
				}
				return nil, errorString("connection interrupted")
			}
			if code, _, _ := p.cli(t, p.src, "finish", id); code != 1 || attempts != 1 {
				t.Fatalf("code=%d attempts=%d", code, attempts)
			}
			if after, err := os.ReadFile(file); err != nil || !bytes.Equal(after, before) {
				t.Fatalf("outgoing record changed: %v", err)
			}
			if got := sh(t, p.env, p.srcRepo, "rev-parse", ref); got != prep["initial"] {
				t.Fatalf("source ref changed: %s", got)
			}
			p.src.transport = send
			pending := p.mustCLI(t, p.dst, "gc", "local")
			if step == "before-delivery" {
				if status, _ := pending[id].(string); !strings.HasPrefix(status, "pendente") {
					t.Fatal(pending)
				}
				if result := p.mustCLI(t, p.src, "collect", id); result["final"] != prep["initial"] {
					t.Fatal(result)
				}
			} else if len(pending) != 0 || !exists(filepath.Join(p.dst.state, "finished", id+".json")) {
				t.Fatalf("missing destination receipt: %v", pending)
			}
			done := p.mustCLI(t, p.src, "finish", id)
			if step == "lost-reply" && done["confirmed"] != true {
				t.Fatalf("expected the original confirmation: %v", done)
			}
			if exists(file) || exists(p.dst.worktree(id)) || sh(t, p.env, p.srcRepo, "for-each-ref", ref) != "" {
				t.Fatal("transfer still open")
			}
		})
	}
}

func TestCheckTaskRefusesApplyingChanges(t *testing.T) {
	p := newPair(t)
	id := p.mustCLI(t, p.src, "sync", "beta", p.dstRepo, "--kind", "check", "--apply")["id"].(string)
	write(t, filepath.Join(p.dst.worktree(id), "a.txt"), "mudou\n")
	if code, _, errOut := p.cli(t, p.src, "collect", id, "--apply"); code != 1 || !strings.Contains(errOut, "verificação") {
		t.Fatalf("%d %q", code, errOut)
	}
}

func TestStructuralChangesGoToBranch(t *testing.T) {
	p := newPair(t)
	id := p.mustCLI(t, p.src, "sync", "beta", p.dstRepo, "--kind", "edit", "--apply")["id"].(string)
	tree := p.dst.worktree(id)
	var big strings.Builder
	for i := range 120 {
		big.WriteString(strings.Repeat("x", i%7+1) + "\n")
	}
	write(t, filepath.Join(tree, "a.txt"), big.String())
	got := p.mustCLI(t, p.src, "collect", id, "--apply")
	if got["mode"] != "branch" || got["branch"] != "refs/heads/fleet/"+id {
		t.Fatalf("%v", got)
	}
	if b, _ := os.ReadFile(filepath.Join(p.srcRepo, "a.txt")); string(b) != "um\n" {
		t.Fatal("o modo branch alterou o checkout")
	}
	// Squash the branch with parallel work, then finish.
	write(t, filepath.Join(p.srcRepo, "outro.txt"), "paralelo\n")
	sh(t, p.env, p.srcRepo, "add", "outro.txt")
	sh(t, p.env, p.srcRepo, "commit", "-q", "-m", "paralelo")
	sh(t, p.env, p.srcRepo, "checkout", "-q", "fleet/"+id, "--", "a.txt")
	sh(t, p.env, p.srcRepo, "commit", "-q", "-m", "squash")
	p.mustCLI(t, p.src, "finish", id)
}

func TestTransferExclusions(t *testing.T) {
	p := newPair(t)
	write(t, filepath.Join(p.srcRepo, ".env"), "TOKEN=sintetico\n")
	sh(t, p.env, p.srcRepo, "add", "-f", ".env")
	if code, _, errOut := p.cli(t, p.src, "sync", "beta", p.dstRepo, "--kind", "edit"); code != 1 || !strings.Contains(errOut, "credencial") {
		t.Fatalf("%d %q", code, errOut)
	}
	sh(t, p.env, p.srcRepo, "rm", "-q", "--cached", ".env")
	os.Remove(filepath.Join(p.srcRepo, ".env"))

	// A new file already staged must be listed with --include.
	write(t, filepath.Join(p.srcRepo, "b.txt"), "b\n")
	sh(t, p.env, p.srcRepo, "add", "b.txt")
	if code, _, errOut := p.cli(t, p.src, "sync", "beta", p.dstRepo, "--kind", "edit"); code != 1 || !strings.Contains(errOut, "--include") {
		t.Fatalf("%d %q", code, errOut)
	}
	for _, bad := range []string{"../fora.txt", "/etc/hosts", "nao-existe.txt", "."} {
		if code, _, errOut := p.cli(t, p.src, "sync", "beta", p.dstRepo, "--kind", "edit", "--include", bad); code != 1 || !strings.Contains(errOut, "relativo") {
			t.Fatalf("%s: %d %q", bad, code, errOut)
		}
	}
	sh(t, p.env, p.srcRepo, "rm", "-q", "--cached", "b.txt")

	// A private key inside an innocent name.
	write(t, filepath.Join(p.srcRepo, "a.txt"), "-----BEGIN OPENSSH PRIVATE KEY-----\n")
	if code, _, errOut := p.cli(t, p.src, "sync", "beta", p.dstRepo, "--kind", "edit"); code != 1 || !strings.Contains(errOut, "chave privada") {
		t.Fatalf("%d %q", code, errOut)
	}
}

func TestSensitivePattern(t *testing.T) {
	for _, name := range []string{".env", "app/.env.local", ".ssh/config", "x/.aws/credentials", ".npmrc", "id_rsa.pub",
		"config/credentials.json", "secrets/a", "cert.PEM", "k.key", "x.p12", "a.pem\n"} {
		if !isSensitive(name) {
			t.Error(name)
		}
	}
	for _, name := range []string{"environment.md", "src/key.go", "keys.txt", "secretary.txt", "a.envy"} {
		if isSensitive(name) {
			t.Error(name)
		}
	}
}

func TestDestinationAdmission(t *testing.T) {
	p := newPair(t)
	call := func(machine, op string, data any) (int, string) {
		raw, _ := json.Marshal(data)
		req, _ := json.Marshal(Request{Machine: machine, Op: op, Data: raw})
		var out, errOut bytes.Buffer
		return p.dst.Serve(bytes.NewReader(req), &out, &errOut), errOut.String()
	}
	base := sh(t, p.env, p.srcRepo, "rev-parse", "HEAD")
	ok := map[string]string{"id": strings.Repeat("a", 24), "base": base, "origin": "example.invalid/equipa/projeto", "repo": p.dstRepo}
	if code, msg := call("beta", "preflight", ok); code != 0 {
		t.Fatal(msg)
	}
	cases := map[string]struct {
		machine, op string
		edit        func(map[string]string)
		want        string
	}{
		"outra máquina":   {"alfa", "preflight", nil, "Host diferente"},
		"op desconhecida": {"beta", "apply", nil, "não suportada"},
		"id inválido":     {"beta", "preflight", func(m map[string]string) { m["id"] = "../x" }, "Identificador"},
		"relativo":        {"beta", "preflight", func(m map[string]string) { m["repo"] = "destino" }, "absoluto"},
		"subpasta":        {"beta", "preflight", func(m map[string]string) { m["repo"] = filepath.Join(p.dstRepo, ".git") }, ""},
		"outro origin":    {"beta", "preflight", func(m map[string]string) { m["origin"] = "example.invalid/outro" }, "incompatível"},
		"base curta":      {"beta", "preflight", func(m map[string]string) { m["base"] = base[:12] }, "incompatível"},
		"base ausente":    {"beta", "preflight", func(m map[string]string) { m["base"] = strings.Repeat("b", 40) }, "indisponível"},
		"campo em falta":  {"beta", "preflight", func(m map[string]string) { delete(m, "origin") }, "origin"},
	}
	for name, c := range cases {
		data := map[string]string{}
		for k, v := range ok {
			data[k] = v
		}
		if c.edit != nil {
			c.edit(data)
		}
		code, msg := call(c.machine, c.op, data)
		if code != 1 || !strings.Contains(msg, c.want) {
			t.Errorf("%s: %d %q", name, code, msg)
		}
	}
}

func TestDestinationRefusesTamperedCopy(t *testing.T) {
	p := newPair(t)
	id := p.mustCLI(t, p.src, "sync", "beta", p.dstRepo, "--kind", "edit", "--apply")["id"].(string)
	tree := p.dst.worktree(id)
	sh(t, p.env, tree, "switch", "-q", "-c", "propria")
	if code, _, errOut := p.cli(t, p.src, "collect", id); code != 1 || !strings.Contains(errOut, "branch") {
		t.Fatalf("%d %q", code, errOut)
	}
	sh(t, p.env, tree, "switch", "-q", "--detach", "HEAD")
	sh(t, p.env, p.dstRepo, "update-ref", "refs/agent-home/"+id, sh(t, p.env, p.dstRepo, "rev-parse", "HEAD"))
	if code, _, errOut := p.cli(t, p.src, "collect", id); code != 1 || !strings.Contains(errOut, "Referência inicial") {
		t.Fatalf("%d %q", code, errOut)
	}
}

func TestSourceRefusesOtherCheckout(t *testing.T) {
	p := newPair(t)
	id := p.mustCLI(t, p.src, "sync", "beta", p.dstRepo, "--kind", "edit", "--apply")["id"].(string)
	p.src.dir = p.dstRepo
	if code, _, errOut := p.cli(t, p.src, "collect", id); code != 1 || !strings.Contains(errOut, "checkout de partida") {
		t.Fatalf("%d %q", code, errOut)
	}
	if code, _, errOut := p.cli(t, p.src, "collect", "zz"); code != 1 || !strings.Contains(errOut, "Identificador") {
		t.Fatalf("%d %q", code, errOut)
	}
}

func TestDirectCollectRefusesMovedSource(t *testing.T) {
	p := newPair(t)
	id := p.mustCLI(t, p.src, "sync", "beta", p.dstRepo, "--kind", "edit", "--apply")["id"].(string)
	write(t, filepath.Join(p.dst.worktree(id), "a.txt"), "remoto\n")
	write(t, filepath.Join(p.srcRepo, "a.txt"), "local\n")
	if code, _, errOut := p.cli(t, p.src, "collect", id, "--apply"); code != 1 || !strings.Contains(errOut, "--branch") {
		t.Fatalf("%d %q", code, errOut)
	}
	if got := p.mustCLI(t, p.src, "collect", id, "--apply", "--branch"); got["mode"] != "branch" {
		t.Fatalf("%v", got)
	}
}

func TestGCReportsOrphansAndBadRecords(t *testing.T) {
	p := newPair(t)
	orphan := strings.Repeat("c", 24)
	write(t, filepath.Join(p.dst.state, "trees", orphan, "x"), "x")
	write(t, filepath.Join(p.dst.state, "incoming", "nome.json"), "{}")
	got := p.mustCLI(t, p.dst, "gc", "local")
	if got[orphan] != "preservada: cópia sem registo" || got["nome"] != "rever: falha de validação ou limpeza" {
		t.Fatalf("%v", got)
	}
	// A record whose deadline does not match its kind is never trusted.
	id := p.mustCLI(t, p.src, "sync", "beta", p.dstRepo, "--kind", "edit", "--apply")["id"].(string)
	file := filepath.Join(p.dst.state, "incoming", id+".json")
	meta, _, err := readIncoming(file)
	if err != nil {
		t.Fatal(err)
	}
	if got := p.mustCLI(t, p.dst, "gc", "local"); got[id] != "pendente: sem confirmação da origem" {
		t.Fatalf("%v", got)
	}
	meta.confirmation = &confirmation{Verified: meta.Initial, Include: []string{}, Finished: 10, Expires: 10}
	if err := save(file, meta); err != nil {
		t.Fatal(err)
	}
	if got := p.mustCLI(t, p.dst, "gc", "local", "--apply"); got[id] != "rever: falha de validação ou limpeza" {
		t.Fatalf("%v", got)
	}
	if _, err := os.Stat(p.dst.worktree(id)); err != nil {
		t.Fatal("cópia removida")
	}
}

func TestGCKeepsCopyInUse(t *testing.T) {
	p := newPair(t)
	id := p.mustCLI(t, p.src, "sync", "beta", p.dstRepo, "--kind", "check", "--apply")["id"].(string)
	p.dst.inUse = func(string) bool { return true }
	done := p.mustCLI(t, p.src, "finish", id)
	if c := done["cleanup"].(map[string]any); !strings.Contains(c[id].(string), "abertos") {
		t.Fatalf("%v", done)
	}
	if _, err := os.Stat(p.dst.worktree(id)); err != nil {
		t.Fatal("cópia não voltou ao caminho original")
	}
	p.dst.inUse = func(string) bool { return false }
	if got := p.mustCLI(t, p.dst, "gc", "local", "--apply"); got[id] != "removida" {
		t.Fatalf("%v", got)
	}
}

// Records written by Agent Home use Python floats. The native worker reads
// them and keeps the same equality checks.
func TestReadsAgentHomeRecords(t *testing.T) {
	d := dir(t)
	file := filepath.Join(d, "r.json")
	write(t, file, `{"repo": "/r", "base": "b", "initial": "i", "kind": "edit", "verified": "v", "include": [], "finished": 1800000000.25, "inode": 12, "index": "i", "expires": 1800172800.25}`)
	meta, _, err := readIncoming(file)
	if err != nil || meta.confirmation == nil || meta.Expires != meta.Finished+Retention.Seconds() {
		t.Fatalf("%+v %v", meta, err)
	}
	write(t, file, `{"repo": "/r", "base": "b", "initial": "i", "kind": "edit", "verified": "v"}`)
	if meta, _, err := readIncoming(file); err != nil || meta.confirmation != nil {
		t.Fatalf("sem expires conta como pendente: %+v %v", meta, err)
	}
	write(t, file, `{"repo": "/r", "base": "b", "kind": "edit"}`)
	if _, _, err := readIncoming(file); err == nil {
		t.Fatal("registo incompleto aceite")
	}
}

// fakeSSH puts a synthetic ssh first in PATH. It records its arguments, one
// per line, and its stdin, then answers or fails like the real client.
func fakeSSH(t *testing.T) (env []string, argsFile string) {
	t.Helper()
	if runtime.GOOS == "windows" {
		t.Skip("ssh sintético em sh")
	}
	dir := t.TempDir()
	argsFile = filepath.Join(dir, "args")
	script := `#!/bin/sh
for a in "$@"; do printf '%s\n' "$a"; done >"$FAKE_SSH_ARGS"
/bin/cat >"$FAKE_SSH_ARGS.stdin"
if [ -n "$FAKE_SSH_FAIL" ]; then printf '%s\n' "$FAKE_SSH_FAIL" >&2; exit 255; fi
printf '{"ok":true}'
`
	if err := os.WriteFile(filepath.Join(dir, "ssh"), []byte(script), 0o700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", dir+string(os.PathListSeparator)+os.Getenv("PATH"))
	return append(os.Environ(), "FAKE_SSH_ARGS="+argsFile), argsFile
}

func TestSSHTransportDisablesConnectionSharing(t *testing.T) {
	env, argsFile := fakeSSH(t)
	out, err := sshTransport(`"$HOME/.local/bin/fleet" worker`, env)(
		"beta", Machine{Host: "beta", SSH: "beta.invalid"}, "status", []byte(`{"op":"status"}`))
	if err != nil || string(out) != `{"ok":true}` {
		t.Fatalf("resposta %q, erro %v", out, err)
	}
	raw, err := os.ReadFile(argsFile)
	if err != nil {
		t.Fatal(err)
	}
	got := strings.Split(strings.TrimSuffix(string(raw), "\n"), "\n")
	want := []string{"-oBatchMode=yes", "-oConnectTimeout=4", "-oStrictHostKeyChecking=yes",
		"-oForwardAgent=no", "-oControlMaster=no", "-oControlPath=none", "-oControlPersist=no",
		"--", "beta.invalid", `"$HOME/.local/bin/fleet" worker`}
	if !slices.Equal(got, want) {
		t.Fatalf("argumentos do ssh\n got %q\nwant %q", got, want)
	}
	// The options must precede "--": after it ssh reads destination and command.
	if sep := slices.Index(got, "--"); sep < 0 || slices.Index(got, "-oControlPath=none") > sep {
		t.Fatalf("opções depois de --: %q", got)
	}
	stdin, _ := os.ReadFile(argsFile + ".stdin")
	if string(stdin) != `{"op":"status"}` {
		t.Fatalf("stdin %q", stdin)
	}
}

func TestSSHTransportKeepsErrorMessage(t *testing.T) {
	env, _ := fakeSSH(t)
	env = append(env, "FAKE_SSH_FAIL=Host key verification failed.")
	_, err := sshTransport("worker", env)("beta", Machine{Host: "beta", SSH: "beta.invalid"}, "gc", []byte(`{}`))
	if err == nil || err.Error() != "Host key verification failed." {
		t.Fatalf("erro %v", err)
	}
}

func TestSSHInspectionConnectionBudget(t *testing.T) {
	env, path := fakeSSH(t)
	_, err := sshTransport(NativeWorker, env)("beta", Machine{Host: "beta", SSH: "beta.invalid"}, "inspect", []byte(`{"op":"inspect"}`))
	if err != nil {
		t.Fatal(err)
	}
	body, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	want := []string{"-oBatchMode=yes", "-oConnectTimeout=12", "-oStrictHostKeyChecking=yes", "-oForwardAgent=no", "-oControlMaster=no", "-oControlPath=none", "-oControlPersist=no", "--", "beta.invalid", NativeWorker}
	if got := strings.Split(strings.TrimSuffix(string(body), "\n"), "\n"); !slices.Equal(got, want) {
		t.Fatal(got)
	}
}

func TestSSHTransferConnectionBudget(t *testing.T) {
	env, path := fakeSSH(t)
	send := sshTransport(NativeWorker, env)
	split := Machine{Host: "beta", SSH: "commands.invalid", TransferSSH: "files.invalid"}
	single := Machine{Host: "beta", SSH: "commands.invalid"}
	for _, tc := range []struct {
		machine Machine
		op      string
		alias   string
		budget  string
	}{
		{split, "gc", split.TransferSSH, "12"},
		{split, "preflight", split.TransferSSH, "12"},
		{split, "prepare", split.TransferSSH, "12"},
		{split, "collect", split.TransferSSH, "12"},
		{split, "finish", split.TransferSSH, "12"},
		{split, "inspect", split.SSH, "12"},
		{split, "status", split.SSH, "4"},
		{single, "finish", single.SSH, "4"},
	} {
		t.Run(tc.alias+"/"+tc.op, func(t *testing.T) {
			if _, err := send("beta", tc.machine, tc.op, []byte("{}")); err != nil {
				t.Fatal(err)
			}
			raw, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			got := strings.Split(strings.TrimSuffix(string(raw), "\n"), "\n")
			want := []string{"-oBatchMode=yes", "-oConnectTimeout=" + tc.budget, "-oStrictHostKeyChecking=yes",
				"-oForwardAgent=no", "-oControlMaster=no", "-oControlPath=none", "-oControlPersist=no",
				"--", tc.alias, NativeWorker}
			if !slices.Equal(got, want) {
				t.Fatalf("ssh: %q, want %q", got, want)
			}
		})
	}
}

func TestSSHTransferFailureIsNotRetried(t *testing.T) {
	env, path := fakeSSH(t)
	fake := filepath.Join(filepath.Dir(path), "ssh")
	script := `#!/bin/sh
printf '%s\n' "$@" >>"$FAKE_SSH_ARGS"
/bin/cat >/dev/null
echo 'connection timed out' >&2
exit 255
`
	if err := os.WriteFile(fake, []byte(script), 0o700); err != nil {
		t.Fatal(err)
	}
	m := Machine{Host: "beta", SSH: "commands.invalid", TransferSSH: "files.invalid"}
	_, err := sshTransport(NativeWorker, env)("beta", m, "finish", []byte("{}"))
	if err == nil || err.Error() != "connection timed out" {
		t.Fatalf("unexpected SSH result: %v", err)
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	got := strings.Split(strings.TrimSuffix(string(raw), "\n"), "\n")
	if !slices.Equal(got, sshArgs(m.TransferSSH, NativeWorker, true)) {
		t.Fatalf("expected one attempt through the transfer entry, got %q", got)
	}
}

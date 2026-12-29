package executor

import (
	"bytes"
	"os"
	"path/filepath"
	"testing"
)

func TestFleetOwnedTransfer(t *testing.T) {
	p := newPair(t)
	p.src.inv.Standalone = true
	p.dst.inv.Standalone = true
	write(t, filepath.Join(p.srcRepo, "a.txt"), "edit\n")
	prep := p.mustCLI(t, p.src, "sync", "beta", p.dstRepo, "--kind=edit", "--apply")
	id := prep["id"].(string)
	for _, repo := range []string{p.srcRepo, p.dstRepo} {
		if sh(t, p.env, repo, "rev-parse", "refs/fleet/"+id) == "" || sh(t, p.env, repo, "for-each-ref", "refs/agent-home/") != "" {
			t.Fatal("wrong task reference")
		}
	}
	write(t, filepath.Join(prep["path"].(string), "a.txt"), "done\n")
	p.mustCLI(t, p.src, "collect", id, "--apply")
	sh(t, p.env, p.srcRepo, "commit", "-am", "resultado")
	p.mustCLI(t, p.src, "finish", id)
	if sh(t, p.env, p.srcRepo, "for-each-ref", "refs/fleet/") != "" {
		t.Fatal("left source ref")
	}
}

func TestWorkerInspectChecksEnvironment(t *testing.T) {
	p := newPair(t)
	m := p.dst.inv.Machines["beta"]
	m.Environment = "test"
	p.dst.inv.Machines["beta"] = m
	p.src.inv.Machines["beta"] = m
	path := filepath.Join(p.dst.home, ".t3/userdata/environment-id")
	write(t, path, "test\n")
	got, err := p.src.Call("beta", "inspect", nil)
	if err != nil || !bytes.Contains(got, []byte(`"environment_matches": true`)) {
		t.Fatal(string(got), err)
	}
	if err := os.WriteFile(path, []byte("changed"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err = p.src.Call("beta", "inspect", nil); err == nil {
		t.Fatal("identity mismatch accepted")
	}
	m.Environment = "other"
	p.src.inv.Machines["beta"] = m
	if _, err = p.src.Call("beta", "gc", map[string]bool{"apply": false}); err == nil {
		t.Fatal("wrong target accepted")
	}
}

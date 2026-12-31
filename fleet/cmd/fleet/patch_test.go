package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestPatchNeverSendsOrApproves(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	git := func(args ...string) string {
		t.Helper()
		cmd := exec.Command("/usr/bin/git", args...)
		cmd.Dir = root
		cmd.Env = []string{"PATH=/usr/bin:/bin", "HOME=" + root, "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null"}
		data, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatalf("fixture git %s: %v: %s", args[0], err, data)
		}
		return strings.TrimSpace(string(data))
	}
	repo := filepath.Join(root, "origin")
	git("init", "--quiet", "--template=", "--object-format=sha1", repo)
	write := func(name, data string) {
		t.Helper()
		if err := os.WriteFile(filepath.Join(repo, name), []byte(data), 0600); err != nil {
			t.Fatal(err)
		}
	}
	write("app.py", "value = 1\n")
	write("test_app.py", "assert value == 1\n")
	git("-C", repo, "add", "--", "app.py", "test_app.py")
	git("-C", repo, "-c", "user.name=Lab", "-c", "user.email=lab@example.invalid", "commit", "-qm", "base")
	rev := git("-C", repo, "rev-parse", "HEAD")
	write("app.py", "value = 2\n")
	write("test_app.py", "assert value == 2\n")
	diff := git("-C", repo, "diff", "--full-index") + "\n"
	write("app.py", "uncommitted local work\n")
	git("-C", repo, "add", "app.py")
	prior := git("-C", repo, "diff", "--full-index", "HEAD")
	index := git("-C", repo, "write-tree")

	t.Setenv("FLEET_HOME", filepath.Join(root, "absent"))
	t.Setenv("PATH", "")
	t.Setenv("GIT_DIR", filepath.Join(root, "missing"))
	t.Setenv("PYTHONPATH", repo)
	dst := filepath.Join(root, "review")
	args := []string{"check", "--repo", repo, "--revision", rev, "--path", "app.py", "--out", dst, "--json"}
	var out bytes.Buffer
	if code := patchCommand(args, strings.NewReader(diff), &out); code != 2 || !json.Valid(out.Bytes()) {
		t.Fatalf("unlisted test: %d %q", code, out.String())
	}
	if _, err := os.Stat(dst); !os.IsNotExist(err) {
		t.Fatal("refusal created a destination")
	}
	args = append(args, "--test", "test_app.py")
	out.Reset()
	if code := patchCommand(args, strings.NewReader(diff), &out); code != 3 {
		t.Fatalf("expected review: %d %q", code, out.String())
	}
	var report map[string]any
	if json.Unmarshal(out.Bytes(), &report) != nil || report["status"] != "review_required" ||
		report["revision"] != rev || report["humanReviewRequired"] != true || report["tree"] == report["codeTree"] ||
		strings.Contains(out.String(), root) || strings.Contains(out.String(), "value = 2") {
		t.Fatalf("unexpected report %s", out.String())
	}
	for _, k := range []string{"approved", "verified", "executed", "canSend", "providerVerified"} {
		if report[k] != false {
			t.Fatal("unexpected permission", k)
		}
	}
	read := func(name string) []byte {
		t.Helper()
		raw, err := os.ReadFile(filepath.Join(dst, name))
		if err != nil {
			t.Fatal(err)
		}
		return raw
	}
	for path, key := range map[string]string{"changes.patch": "patchSha256", "code.patch": "codePatchSha256"} {
		raw := read(path)
		if fmt.Sprintf("%x", sha256.Sum256(raw)) != report[key] || !bytes.Contains(raw, []byte("+value = 2")) ||
			bytes.Contains(raw, []byte("test_app.py")) != (path == "changes.patch") {
			t.Fatalf("wrong exported data for %s", path)
		}
	}
	original := read("report.json")
	if !bytes.Equal(original, out.Bytes()) {
		t.Fatal("receipt differs from stdout")
	}
	out.Reset()
	if code := patchCommand(args, strings.NewReader(diff), &out); code != 2 || !bytes.Equal(original, read("report.json")) {
		t.Fatal("replaced a prior review")
	}
	if prior != git("-C", repo, "diff", "--full-index", "HEAD") || index != git("-C", repo, "write-tree") {
		t.Fatal("changed the user's work or index")
	}
	if _, err := os.Stat(os.Getenv("FLEET_HOME")); !os.IsNotExist(err) {
		t.Fatal("opened managed state")
	}

	// A new code file and a new test each need their own explicit permission.
	write("more.py", "answer = 42\n")
	write("test_more.py", "assert answer == 42\n")
	git("-C", repo, "add", "--intent-to-add", "more.py", "test_more.py")
	diff = git("-C", repo, "diff", "--full-index", "--", "more.py", "test_more.py") + "\n"
	dst = filepath.Join(root, "review-new")
	args = []string{"check", "--repo", repo, "--revision", rev, "--new", "more.py", "--out", dst}
	out.Reset()
	if code := patchCommand(args, strings.NewReader(diff), &out); code != 2 || !json.Valid(out.Bytes()) {
		t.Fatal("unlisted new test", code, out.String())
	}
	out.Reset()
	if code := patchCommand(append(args, "--new-test", "test_more.py"), strings.NewReader(diff), &out); code != 3 ||
		!bytes.Contains(read("changes.patch"), []byte("test_more.py")) ||
		bytes.Contains(read("code.patch"), []byte("test_more.py")) || !bytes.Equal(out.Bytes(), read("report.json")) {
		t.Fatal("explicit new files", code, out.String())
	}
	if after := git("-C", repo, "diff", "--full-index", "--", "more.py", "test_more.py") + "\n"; after != diff {
		t.Fatal("changed the local proposed files")
	}
}

func TestPatchUsageAndAmbiguity(t *testing.T) {
	var out, diagnostics bytes.Buffer
	for _, args := range [][]string{{"patch", "--help"}, {"patch", "check", "-h"}, {"--help"}} {
		out.Reset()
		if run(args, &out, &diagnostics) != 0 || !strings.Contains(out.String(), "fleet patch check") {
			t.Fatal(args, out.String())
		}
	}
	for _, more := range [][]string{{"--out", "/sensitive"}, {"--repo", "/sensitive"}, {"--revision", "HEAD"},
		{"--json", "--json"}, {"--send"}, {"--test"}, {"--help"}, {"--approve"}, {"--test", "--path"}} {
		args := []string{"patch", "check", "--repo", "/origin", "--revision", strings.Repeat("a", 40), "--out", "/none", "--path", "a.go"}
		out.Reset()
		if run(append(args, more...), &out, &diagnostics) != 2 || !json.Valid(out.Bytes()) ||
			!strings.Contains(out.String(), "arguments_invalid") || strings.Contains(out.String(), "sensitive") || diagnostics.Len() != 0 {
			t.Fatal(more, out.String(), diagnostics.String())
		}
	}
}

func TestPatchRequiresExplicitReview(t *testing.T) {
	const decision = `{"version":1,"status":"review_required","humanReviewRequired":true,"verified":false,` +
		`"providerVerified":false,"approved":false,"executed":false,"canSend":false}`
	if !patchOutcome(3, []byte(decision)) || patchOutcome(2, []byte(decision)) || patchOutcome(0, []byte(decision)) {
		t.Fatal("wrong review exit")
	}
	for _, field := range []string{"verified", "providerVerified", "approved", "executed", "canSend"} {
		key := `"` + field + `":false`
		for _, substitute := range []string{`"missing":false`, `"` + field + `":null`, `"` + field + `":true`,
			`"` + strings.ToUpper(field) + `":true,` + key} {
			if patchOutcome(3, []byte(strings.Replace(decision, key, substitute, 1))) {
				t.Fatal("ambiguous response", substitute)
			}
		}
	}
}

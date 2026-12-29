package control

import (
	"strings"
	"testing"
)

func TestProjectResultValidation(t *testing.T) {
	digest, git, zero := hash("source"), strings.Repeat("a", 40), 0
	r := ProjectResult{Status: "collected", SHA: hash("manifest"), Source: digest, Patch: hash("patch"), Path: "/lab/out",
		Revision: git, Base: git, Tree: git, Changes: &zero, Artifacts: &zero, Missing: &zero, Omitted: &zero}
	if !r.valid("collect", digest) || r.valid("collect", hash("other")) || r.valid("discard", digest) {
		t.Fatal("invalid source or action")
	}
	for _, bad := range []string{"out", "/lab/../logs", "/tmp/bad\npath"} {
		r.Path = bad
		if r.valid("collect", digest) {
			t.Fatal(bad)
		}
	}
	r = ProjectResult{Status: "discarded", SHA: hash("manifest")}
	if !r.valid("discard", digest) || r.valid("collect", digest) {
		t.Fatal(r)
	}
	r.Path = "/private"
	if r.valid("discard", digest) {
		t.Fatal("unexpected data")
	}
}

func TestProjectReadProtection(t *testing.T) {
	s := State{Jobs: map[string]Job{"build": {ProjectSource: hash("source")}}}
	if s.schemaVersion() != 11 {
		t.Fatal(s.schemaVersion())
	}
	s.Mirror = &mirror{}
	if s.schemaVersion() != 12 {
		t.Fatal(s.schemaVersion())
	}
	e := lab(t)
	args := []string{projectTask, "demo", "sha256:" + hash("source"), "go", "test"}
	for _, supports := range [][]string{{projectTask}, {"receipt-v1"}, {projectTask, "receipt-v1"}} {
		e.Policy.Workloads.Compute.Supports = supports
		source, err := e.projectSource("compute", args)
		if len(supports) < 2 && err != ErrPolicy || len(supports) == 2 && (err != nil || source != hash("source")) {
			t.Fatal(supports, source, err)
		}
	}
}

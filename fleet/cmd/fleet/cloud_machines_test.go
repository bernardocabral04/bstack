package main

import (
	"bytes"
	"strings"
	"testing"
)

func TestCloudMachinesArguments(t *testing.T) {
	pin := strings.Repeat("a", 64)
	for _, good := range [][]string{{"list"}, {"mesh"}, {"keep"}, {"gate"}, {"publish"}, {"deploy"}, {"create", "cloud-1", "work"}, {"wake", "cloud-1"}, {"off", "cloud-1"},
		{"setup", "cloud-1"}, {"setup", "cloud-1", "work"}, {"list", "--manifest-sha256", pin}} {
		if _, _, ok := cloudMachinesArgs(good); !ok {
			t.Fatal(good)
		}
	}
	for _, bad := range [][]string{{}, {"create"}, {"create", "cloud-1"}, {"create", "../x", "work"}, {"create", "Cloud", "work"}, {"wake"}, {"wake", "--all"}, {"list", "x-y"},
		{"off", "cloud-1", "work"}, {"setup"}, {"other"}, {"list", "--manifest-sha256", "x"}} {
		var out, errOut bytes.Buffer
		if code := cloudMachines(bad, &out, &errOut); code != 2 || !strings.Contains(out.String(), "arguments_invalid") {
			t.Fatal(bad, code, out.String())
		}
	}
	var out, errOut bytes.Buffer
	if code := run([]string{"cloud", "--help"}, &out, &errOut); code != 0 || !strings.Contains(out.String(), "fleet cloud create") {
		t.Fatal(code, out.String())
	}
	out.Reset()
	// This test binary is not an installation.
	if code := run([]string{"cloud", "list"}, &out, &errOut); code != 2 || !strings.Contains(out.String(), "installation_unconfirmed") {
		t.Fatal(code, out.String())
	}
}

package main

import (
	"bytes"
	"strings"
	"testing"
)

func TestWarmCLI(t *testing.T) {
	poolHome(t, `{"pools":{"cloud":{"members":[],"strategy":"capacity"}}}`)
	command(t, 3, "warm", "status")
	command(t, 2, "warm", "create", "--simulate")
	command(t, 3, "warm", "status", "--simulate")
	for i := 1; i <= 5; i++ {
		code := 3
		if i == 5 {
			code = 0
		}
		r := command(t, code, "warm", "reconcile", "--simulate")
		if r.Data.(map[string]any)["ready"] != float64(i) {
			t.Fatal(r)
		}
	}
	var out, stderr bytes.Buffer
	code := run([]string{"run", "--simulate", "--pool", "cloud", "--request-id", "ready-test", "--json", "--", "git-roundtrip-v1"}, &out, &stderr)
	if code != 0 || !strings.Contains(out.String(), `"name":"warm-`) {
		t.Fatal(code, out.String(), stderr.String())
	}
	report := command(t, 0, "warm", "status", "--simulate")
	if report.Data.(map[string]any)["occupied"] != float64(5) {
		t.Fatal(report)
	}
}

func TestContinuityCLI(t *testing.T) {
	for _, tc := range []struct {
		args []string
		code int
	}{
		{[]string{"--help"}, 0}, {[]string{"restore", "--policy", "relative"}, 2}, {[]string{"submit", "--policy", "/tmp/x"}, 2}, {[]string{"watch", "--policy", "/absent"}, 3},
	} {
		var out, stderr bytes.Buffer
		if code := run(append([]string{"continuity"}, tc.args...), &out, &stderr); code != tc.code {
			t.Fatal(tc, code, out.String(), stderr.String())
		}
	}
}

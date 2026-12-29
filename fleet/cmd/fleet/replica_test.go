package main

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

// Re-enter the actual CLI in a disposable process without installing a binary.
func TestReplicaCLIPeer(t *testing.T) {
	if os.Getenv("FLEET_TEST_PEER") != "rc11" {
		return
	}
	i := slices.Index(os.Args, "--")
	if i < 0 {
		os.Exit(2)
	}
	os.Exit(run(os.Args[i+1:], os.Stdout, os.Stderr))
}

func TestReplicaSourceLoss(t *testing.T) {
	dir := t.TempDir()
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	wrapper := filepath.Join(dir, "fleet")
	quoted := "'" + strings.ReplaceAll(exe, "'", "'\\''") + "'"
	script := "#!/bin/sh\nexport FLEET_TEST_PEER=rc11 GORACE=atexit_sleep_ms=0 GOMAXPROCS=1\nexec " + quoted + " -test.run '^TestReplicaCLIPeer$' -- \"$@\"\n"
	if err = os.WriteFile(wrapper, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "python3", "-B", "../../scripts/replica.py", "--binary", wrapper)
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("%v %s", err, out)
	}
	t.Logf("%s", out)
}

//go:build unix

package control

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"syscall"
	"testing"
	"time"
)

// tryInstall takes one lock as fleet_install.py does. It reports whether the
// installer could have proceeded, and frees the lock on release.
func tryInstall(t *testing.T, home, name string) (release func(), ok bool) {
	t.Helper()
	dir := filepath.Join(home, ".local", "opt", "fleet")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	f, err := os.OpenFile(filepath.Join(dir, name), os.O_RDWR|os.O_CREATE, 0600)
	if err != nil {
		t.Fatal(err)
	}
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		f.Close()
		if !errors.Is(err, syscall.EWOULDBLOCK) {
			t.Fatal(err)
		}
		return func() {}, false
	}
	return func() { f.Close() }, true
}

func install(t *testing.T, home, name string) func() {
	t.Helper()
	release, ok := tryInstall(t, home, name)
	if !ok {
		t.Fatal("installer lock still held", name)
	}
	return release
}

func absent(t *testing.T, path string) {
	t.Helper()
	if _, err := os.Lstat(path); !os.IsNotExist(err) {
		t.Fatal("unexpected file", path, err)
	}
}

// The approved request of a preview, without submitting it.
func ownerRequest(t *testing.T, e *Engine) Request {
	t.Helper()
	view, err := e.CloudRun(ctx, "proof", turnArgs, true, time.Time{})
	p, ok := view.(Plan)
	if err != nil || !ok || p.ArdiaPolicy == "" || len(p.Obstacles) != 0 {
		t.Fatal(view, err)
	}
	p.Request.Generation = 0 // chosen by the reservation
	return p.Request
}

func TestArdiaInstallBlocksFirstReservation(t *testing.T) {
	if runtime.GOOS != "darwin" {
		t.Skip("macOS controller")
	}
	for _, name := range []string{".rollout.lock", ".lock"} {
		t.Run(name, func(t *testing.T) {
			l := ownerFixture(t)
			release := install(t, l.home, name)
			out, err := turnRun(l.Engine, time.Minute)
			if err != errInstalling || !errors.Is(err, ErrBusy) || out != nil || len(l.actions) != 0 {
				t.Fatal(out, err, l.actions)
			}
			absent(t, l.Path) // the installer may already have seen no database
			release()

			// The other direction: no installer lock while a call is in flight.
			invoke, calls := l.Invoke, 0
			l.Invoke = func(c context.Context, call Call) Reply {
				calls++
				for _, name := range []string{".rollout.lock", ".lock"} {
					if release, ok := tryInstall(t, l.home, name); ok {
						release()
						t.Error("installer could start during", call.Action, name)
					}
				}
				return invoke(c, call)
			}
			out, err = turnRun(l.Engine, time.Minute)
			if r, ok := out.(CloudResult); err != nil || !ok || r.Job.Status != "succeeded" || calls != 5 {
				t.Fatal(out, err, l.actions)
			}
			install(t, l.home, name)()
		})
	}
}

// Workload reservations can be the first format-19 record, including on
// Linux without any Ardia configuration. A status read remains available.
func TestExecutorInstallBlocksFirstReservation(t *testing.T) {
	l := newAdmissionLab(t)
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("HOME", home)
	raw, err := json.Marshal(l.Policy)
	if err != nil {
		t.Fatal(err)
	}
	cfg := filepath.Join(home, ".config", "fleet")
	if err := os.MkdirAll(cfg, 0700); err != nil {
		t.Fatal(err)
	}
	writeOwnerTest(t, filepath.Join(cfg, "policy.json"), raw, 0600)
	e, err := Home(false)
	if err != nil {
		t.Fatal(err)
	}
	e.Invoke = l.Invoke
	req := l.reserveRequest("first", false)
	opts := submission{queue: true, workload: "compute"}
	for _, name := range []string{".lock", ".rollout.lock"} {
		release := install(t, home, name)
		if op, err := e.submitWith(ctx, req, opts); err != errInstalling || op != nil {
			t.Fatal("reserved while switching", op, err)
		}
		absent(t, e.Path)
		release()
	}
	if op, err := e.submitWith(ctx, req, opts); err != nil || op.Status != "queued" {
		t.Fatal(op, err)
	}
	release := install(t, home, ".lock")
	if op, err := e.submitWith(ctx, req, opts); err != nil || op.Status != "queued" {
		t.Fatal("status read blocked", op, err)
	}
	if _, err := e.Resume(ctx, req.ID); err != errInstalling || len(l.creates) != 0 {
		t.Fatal("resumed during switch", err, l.creates)
	}
	release()
	if op, err := e.Resume(ctx, req.ID); err != nil || op.Status != "completed" || len(l.creates) != 1 {
		t.Fatal(op, err, l.creates)
	}
}

func TestArdiaInstallUnlockedReads(t *testing.T) {
	if runtime.GOOS != "darwin" {
		t.Skip("macOS controller")
	}
	l := ownerFixture(t)
	prefix := filepath.Join(l.home, ".local", "opt")
	req := ownerRequest(t, l.Engine)
	if _, err := l.CloudDoctor(l.Policy.CloudPool.File, "openai-task"); err != nil {
		t.Fatal(err)
	}
	absent(t, prefix)
	absent(t, l.Path)

	sim := lab(t)
	sim.Policy = l.Policy
	if _, err := turnRun(sim, time.Minute); err != nil {
		t.Fatal(err)
	}
	absent(t, prefix)

	// A repeated submission can still read the ID. Resume can advance the
	// operation and must wait for the installer, even with a pending call.
	l.fault = "lost"
	out, err := turnRun(l.Engine, 0)
	op, ok := out.(*Operation)
	if err != nil || !ok || op.Status != "uncertain" || op.Pending == nil {
		t.Fatal(out, err)
	}
	release := install(t, l.home, ".lock")
	if got, err := l.Submit(ctx, req, false); err != nil || got.ID != op.ID || len(l.actions) != 2 {
		t.Fatal(got, err, l.actions)
	}
	l.fault = "refuse"
	before := hash(state(t, l.Engine))
	if _, err := l.Resume(ctx, op.ID); err != errInstalling || len(l.actions) != 2 || hash(state(t, l.Engine)) != before {
		t.Fatal(err, l.actions)
	}
	release()
	if _, err := l.Resume(ctx, op.ID); err != nil || !slices.Equal(l.actions, []string{"preflight", "create", "lookup"}) {
		t.Fatal(err, l.actions)
	}
}

func TestArdiaInstallBlocksQueuedStep(t *testing.T) {
	if runtime.GOOS != "darwin" {
		t.Skip("macOS controller")
	}
	l := ownerFixture(t)
	req := ownerRequest(t, l.Engine)
	op, err := l.Submit(ctx, req, true)
	if err != nil || op.Status != "queued" {
		t.Fatal(op, err)
	}
	before := hash(state(t, l.Engine))
	release := install(t, l.home, ".lock")
	if _, err := l.Resume(ctx, op.ID); err != errInstalling {
		t.Fatal(err)
	}
	// The daemon leaves it for its next cycle instead of stopping.
	if got, err := l.drive(ctx, op.ID, false); err != nil || got.Status != "queued" {
		t.Fatal(got, err)
	}
	if hash(state(t, l.Engine)) != before || len(l.actions) != 0 {
		t.Fatal("refused step changed the operation", l.actions)
	}
	release()
	if got, err := l.Resume(ctx, op.ID); err != nil || got.Status != "completed" {
		t.Fatal(got, err, l.actions)
	}
	install(t, l.home, ".lock")()
}

// The engine was loaded before a switch that finished before it got the lock.
func TestArdiaInstallRereadsPolicy(t *testing.T) {
	if runtime.GOOS != "darwin" {
		t.Skip("macOS controller")
	}
	l := ownerFixture(t)
	path := filepath.Join(l.home, ".config", "fleet", "policy.json")
	save := func() {
		t.Helper()
		raw, err := json.Marshal(l.Policy)
		if err != nil {
			t.Fatal(err)
		}
		writeOwnerTest(t, path, raw, 0600)
	}
	save()
	e, err := Home(false)
	if err != nil {
		t.Fatal(err)
	}
	e.Invoke = l.Invoke
	req := ownerRequest(t, e)
	d := l.Policy.Providers["openai"]
	d.Path = filepath.Join(l.home, "versions", "v2", ardiaLauncher)
	l.Policy.Providers["openai"] = d
	save()
	if op, err := e.Submit(ctx, req, false); !errors.Is(err, ErrPolicy) || op != nil {
		t.Fatal(op, err)
	}
	if s := state(t, e); len(s.Operations) != 0 || len(s.Machines) != 0 || len(l.actions) != 0 {
		t.Fatal("reserved under a withdrawn policy", l.actions)
	}
}

const installHelper = "FLEET_TEST_ARDIA_INSTALL"

// Runs from versions/v1 of a temporary HOME, as an installed client does.
func TestArdiaInstallHelper(t *testing.T) {
	home := os.Getenv(installHelper)
	if home == "" {
		t.Skip("subprocess only")
	}
	e := lab(t)
	e.Simulated = false
	e.Policy = Policy{Version: 1, Providers: map[string]Driver{"openai": {Path: filepath.Join(home, ardiaLauncher)}}}
	_, err := e.Submit(ctx, Request{ID: "proof", Action: "destroy", Name: "cloud-x", ArdiaPolicy: e.ownerPolicy()}, false)
	switch {
	case err == errInstalling:
		absent(t, e.Path)
		os.Exit(9)
	case err != ErrMissing: // past the lock, with no such machine to destroy
		t.Fatal(err)
	}
}

func TestArdiaInstallRequiresActiveBinary(t *testing.T) {
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(self)
	if err != nil {
		t.Fatal(err)
	}
	prefix := filepath.Join(home, ".local", "opt", "fleet")
	for _, version := range []string{"v1", "v2"} {
		bin := filepath.Join(prefix, "versions", version, "bin")
		if err := os.MkdirAll(bin, 0700); err != nil {
			t.Fatal(err)
		}
		writeOwnerTest(t, filepath.Join(bin, "fleet"), raw, 0700)
	}
	for version, want := range map[string]int{"v1": 0, "v2": 9} {
		current := filepath.Join(prefix, "current")
		if err := os.Symlink(filepath.Join("versions", version), current); err != nil {
			t.Fatal(err)
		}
		cmd := exec.Command(filepath.Join(prefix, "versions", "v1", "bin", "fleet"), "-test.run=^TestArdiaInstallHelper$")
		cmd.Env = append(os.Environ(), "HOME="+home, installHelper+"="+home)
		out, _ := cmd.CombinedOutput()
		if got := cmd.ProcessState.ExitCode(); got != want {
			t.Fatalf("active %s: exit %d, want %d\n%s", version, got, want, out)
		}
		if err := os.Remove(current); err != nil {
			t.Fatal(err)
		}
	}
}

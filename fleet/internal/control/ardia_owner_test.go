package control

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"
)

type ownerLab struct {
	*Engine
	home, config, pin, account, project string
	actions                             []string
	createID                            string
	row                                 map[string]any
	fault                               string
}

func ownerFixture(t *testing.T) *ownerLab {
	t.Helper()
	e, home := turnLab(t)
	l := &ownerLab{Engine: e, home: home, config: filepath.Join(home, ".config", "fleet", "openai-ardia.json"),
		account: "acct-" + strings.Repeat("a", 24), project: "proj-" + strings.Repeat("d", 24)}
	exe := filepath.Join(home, ardiaLauncher)
	modules := filepath.Join(home, "fleet_openai")
	if err := os.Mkdir(modules, 0700); err != nil {
		t.Fatal(err)
	}
	writeOwnerTest(t, filepath.Join(modules, "__init__.py"), []byte("# synthetic\n"), 0600)
	writeOwnerTest(t, exe, []byte("#!/bin/sh\nexit 77\n"), 0700)
	sha, err := AdapterDigest(exe)
	if err != nil {
		t.Fatal(err)
	}
	raw, err := json.Marshal(map[string]any{
		"version": 1, "profile": "private-operator", "groupId": "group-42", "anchorTabId": "tab-7",
		"groupTitle": "Fleet", "browserSha256": strings.Repeat("e", 64), "modelLabel": "GPT-6 Luna Light",
		"accountRef": l.account, "projectRef": l.project,
		"target": map[string]any{"environment": "Fleet RC97 T3 Lab", "firstTask": firstTask,
			"t3Version": "0.1.16", "t3Path": "/workspace/.fleet-t3-0.1.16/t3", "archiveTask": true, "sampleHTTP": true},
	})
	if err != nil {
		t.Fatal(err)
	}
	writeOwnerTest(t, l.config, raw, 0600)
	l.pin = fmt.Sprintf("%x", sha256.Sum256(raw))
	zero := 0
	e.Policy.Budget = 0
	e.Policy.Providers["openai"] = Driver{Path: exe, SHA: sha, Mode: "automatic", Cost: &zero, Limit: 1,
		Supports: []string{"tool:git", "t3", firstTask, ardiaCapability, ardiaArchiveCapability, ardiaOwner,
			ardiaConfigPin + l.pin, "account:" + l.account, "project:" + l.project}}
	if e.Policy.Profiles["openai-task"] != ardiaProfilePin || e.ownerConfig() != l.pin {
		t.Fatal("fixture approval drift", e.Policy.Profiles)
	}
	e.Invoke = func(_ context.Context, c Call) Reply { return l.invoke(t, c) }
	return l
}

func writeOwnerTest(t *testing.T, path string, b []byte, mode os.FileMode) {
	t.Helper()
	if err := os.WriteFile(path, b, mode); err != nil {
		t.Fatal(err)
	}
}

func TestArdiaRefusalIsOnlyADiagnostic(t *testing.T) {
	if runtime.GOOS != "darwin" {
		t.Skip("macOS controller")
	}
	l := ownerFixture(t)
	l.fault = "refuse-lost"
	raw, err := json.Marshal(l.Policy)
	if err != nil {
		t.Fatal(err)
	}
	policy := filepath.Join(l.home, ".config", "fleet", "policy.json")
	writeOwnerTest(t, policy, raw, 0600)
	out, err := turnRun(l.Engine, time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	pending := out.(*Operation)
	if pending.Status != "uncertain" || len(state(t, l.Engine).Machines) != 1 {
		t.Fatal("lost create response did not hold the reservation")
	}
	nonce := l.row["nonce"].(string)
	dir := filepath.Join(l.home, ".local", "state", "fleet", "openai", "owner", "requests")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, l.createID+".json")
	write := func(key string, value any) {
		t.Helper()
		row := map[string]any{"requestId": l.createID, "nonce": nonce, "config": l.pin, "policy": attachmentDigest(raw),
			"stage": "closed", "label": "fleet-oai-" + hash([]string{l.createID, nonce})[:24], "refusal": "browser_unavailable"}
		if key != "" {
			row[key] = value
		}
		if key != "proof" {
			row["proof"] = hash(row)
		}
		data, err := json.Marshal(row)
		if err != nil {
			t.Fatal(err)
		}
		writeOwnerTest(t, path, data, 0600)
	}
	write("", nil)
	if l.ArdiaRefusal(pending) != "" || l.ArdiaRefusal(nil) != "" {
		t.Fatal("owner alone cannot explain a non-terminal operation")
	}
	op, err := l.Resume(ctx, pending.ID)
	if err != nil || op.Status != "failed" || op.Reason != "not_created" || op.Pending != nil ||
		len(state(t, l.Engine).Machines) != 0 || !slices.Equal(l.actions, []string{"preflight", "create", "lookup"}) {
		t.Fatal("expected a sealed refusal and a free reservation", err, l.actions)
	}
	before := hash(state(t, l.Engine))
	check := func(want string) {
		t.Helper()
		if got := l.ArdiaRefusal(op); got != want {
			t.Errorf("detail %q, want %q", got, want)
		}
	}
	check("browser_unavailable")
	replay, err := l.Get(op.ID)
	if err != nil || l.ArdiaRefusal(replay) != "browser_unavailable" {
		t.Fatal("read after reconciliation", err)
	}
	for _, field := range []string{"nonce", "requestId", "config", "policy", "stage", "label", "proof", "refusal"} {
		write(field, "different")
		check("")
	}
	write("refusal", []string{"quota_unconfirmed"})
	check("")
	write("proof", map[string]string{"private": "skip"})
	check("")
	write("refusal", "identity_unconfirmed")
	check("identity_unconfirmed")
	writeOwnerTest(t, policy, append(raw, '\n'), 0600)
	check("")
	writeOwnerTest(t, policy, raw, 0600)
	saved := l.row["refusalProof"]
	l.row["refusalProof"] = strings.Repeat("0", 64)
	l.journal(t)
	check("")
	l.row["refusalProof"] = saved
	l.journal(t)
	check("identity_unconfirmed")
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	check("")
	if hash(state(t, l.Engine)) != before || len(l.actions) != 3 {
		t.Fatal("reading diagnostic changed the operation or contacted the provider")
	}
}

func (l *ownerLab) journal(t *testing.T) {
	t.Helper()
	dir := filepath.Join(l.home, ".local", "state", "fleet", "openai", "requests")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	b, err := json.Marshal(l.row)
	if err != nil {
		t.Fatal(err)
	}
	writeOwnerTest(t, filepath.Join(dir, l.createID+".json"), b, 0600)
}

func (l *ownerLab) invoke(t *testing.T, c Call) Reply {
	t.Helper()
	l.actions = append(l.actions, c.Action)
	const ext = "12345678-0000-0000-0000-123456789abc"
	const env = "env-12345"
	boot := strings.Repeat("c", 64)
	nonce := strings.Repeat("a", 32)
	switch c.Action {
	case "preflight":
		return problem("ok", "ready")
	case "create":
		l.createID = c.ID
		l.row = map[string]any{"requestId": c.ID, "phase": "created", "externalId": ext, "name": c.Name, "generation": c.Generation,
			"nonce": nonce, "firstTask": firstTask, "transport": ardiaOwner, "accountRef": l.account, "projectRef": l.project,
			"ardiaConfigSha256": l.pin, "args": map[string]int{"port": c.Port}}
		if l.fault == "missing" {
			return problem("failed", "not_created")
		}
		if strings.HasPrefix(l.fault, "refuse") {
			delete(l.row, "externalId")
			l.row["phase"] = "refused"
			l.row["beforeSend"] = "closed"
			plain := strings.Join([]string{"ardia-refused-v1", c.ID, c.Name, strconv.Itoa(c.Generation), strconv.Itoa(c.Port),
				nonce, l.pin, l.account, l.project, firstTask, "closed"}, "\x00")
			l.row["refusalProof"] = fmt.Sprintf("%x", sha256.Sum256([]byte(plain)))
			if l.fault == "refuse-bad" {
				l.row["refusalProof"] = strings.Repeat("d", 64)
			}
			l.journal(t)
			if l.fault == "refuse-lost" {
				return problem("uncertain", "invalid_receipt")
			}
			return problem("failed", "not_created")
		}
		l.journal(t)
		if l.fault == "lost" {
			return problem("uncertain", "invalid_receipt")
		}
		return Reply{Version: 1, Status: "ok", Reason: "created", ExternalID: ext}
	case "lookup":
		if c.ID != l.createID {
			t.Fatal("different lookup")
		}
		if strings.HasPrefix(l.fault, "refuse") || l.fault == "missing" {
			return problem("failed", "not_created")
		}
		return Reply{Version: 1, Status: "ok", Reason: "created", ExternalID: ext}
	case "bootstrap", "check_bootstrap":
		r := turnRecord{Name: c.Name, Nonce: nonce, Generation: c.Generation}
		l.row["prep"] = map[string]any{"environmentId": env, "bootId": boot, "uid": 1000, "t3": true, "tools": map[string]bool{"git": true},
			"window": []int{1, 10001}, "firstTask": map[string]string{"id": firstTask, "blob": r.blob()}}
		l.journal(t)
		reply := Reply{Version: 1, Status: "ok", Reason: "prepared", ExternalID: ext, EnvironmentID: env, BootID: boot}
		if c.Action == "check_bootstrap" {
			reply.ProbeID = c.ID
		} else if l.fault == "cut" {
			return problem("uncertain", "invalid_receipt")
		}
		return reply
	case "verify":
		return Reply{Version: 1, Status: "ok", Reason: "verified", ExternalID: ext, EnvironmentID: env, BootID: boot, Verified: true}
	case "destroy", "check_archive":
		l.row["archive"] = "done"
		l.row["archiveProof"] = strings.Repeat("a", 64)
		l.journal(t)
		if c.Action == "destroy" && l.fault == "cut" {
			return problem("uncertain", "invalid_receipt")
		}
		return Reply{Version: 1, Status: "ok", Reason: "archived", ExternalID: ext}
	default:
		t.Fatal(c.Action)
	}
	return Reply{}
}

func TestArdiaOwnerScoped(t *testing.T) {
	l := ownerFixture(t)
	for _, provider := range []string{"auto", "openai"} {
		req := Request{Action: "create", Name: "cloud-direct", ID: "direct", Provider: provider, Profile: "openai-task", File: l.Policy.CloudPool.File}
		p, err := l.ProvisionPreview(req)
		if err != nil || len(p.Obstacles) == 0 {
			t.Fatal(p, err)
		}
		if provider == "openai" {
			if _, err := l.Submit(ctx, req, false); !errors.Is(err, ErrPolicy) {
				t.Fatal(err)
			}
		}
	}
	reply := l.call(ctx, Call{Action: "create", Endpoint: &Endpoint{Provider: "openai"}})
	if reply.Reason != "ardia_pool_required" || len(l.actions) != 0 {
		t.Fatal(reply, l.actions)
	}
	view, err := l.CloudRun(ctx, "proof", turnArgs, true, time.Time{})
	p, ok := view.(Plan)
	if !ok || err != nil || p.ArdiaPolicy == "" {
		t.Fatal(view, err)
	}
	if runtime.GOOS != "darwin" {
		if !slices.Contains(p.Obstacles, "platform_unsupported") {
			t.Fatal(p)
		}
		if _, err := turnRun(l.Engine, 0); err != nil || len(l.actions) != 0 {
			t.Fatal(err, l.actions)
		}
	} else if len(p.Obstacles) != 0 {
		t.Fatal(p.Obstacles)
	}
}

func TestArdiaOwnerStopsBeforeReservation(t *testing.T) {
	for _, variant := range []string{"missing-config", "mode", "hardlink", "config-pin", "module", "budget", "limit", "policy", "extra-capability", "duplicate", "other-account", "profile", "launcher"} {
		t.Run(variant, func(t *testing.T) {
			l := ownerFixture(t)
			d := l.Policy.Providers["openai"]
			switch variant {
			case "missing-config":
				if err := os.Remove(l.config); err != nil {
					t.Fatal(err)
				}
			case "mode":
				if err := os.Chmod(l.config, 0644); err != nil {
					t.Fatal(err)
				}
			case "hardlink":
				if err := os.Link(l.config, l.config+".other"); err != nil {
					t.Fatal(err)
				}
			case "config-pin":
				writeOwnerTest(t, l.config, []byte("{}"), 0600)
			case "module":
				writeOwnerTest(t, filepath.Join(l.home, "fleet_openai", "f.py"), []byte("# changed\n"), 0600)
			case "budget":
				l.Policy.Budget = 1
			case "limit":
				d.Limit = 2
			case "policy":
				l.Policy.Trusted = map[string]string{"x": "1:y"}
			case "extra-capability":
				d.Supports = append(d.Supports, "other")
			case "duplicate":
				d.Supports[0] = d.Supports[1]
			case "other-account":
				d.Supports[7] = "account:acct-" + strings.Repeat("c", 24)
			case "profile":
				l.Policy.Profiles["openai-task"] = "sha256:" + strings.Repeat("a", 64)
			case "launcher":
				d.Path = filepath.Join(l.home, "provider")
			}
			l.Policy.Providers["openai"] = d
			out, err := turnRun(l.Engine, 0)
			p, ok := out.(Plan)
			if err != nil || !ok || len(p.Obstacles) == 0 || len(l.actions) != 0 || len(state(t, l.Engine).Machines) != 0 {
				t.Fatal(out, err, l.actions)
			}
		})
	}
}

func TestArdiaOwnerOneTurn(t *testing.T) {
	if runtime.GOOS != "darwin" {
		t.Skip("macOS controller")
	}
	for _, fault := range []string{"normal", "cut", "lost", "refuse", "refuse-lost", "refuse-bad", "missing"} {
		t.Run(fault, func(t *testing.T) {
			l := ownerFixture(t)
			l.fault = fault
			out, err := turnRun(l.Engine, time.Minute)
			if err != nil {
				t.Fatal(err)
			}
			switch fault {
			case "lost", "refuse-lost", "refuse-bad", "missing":
				op, ok := out.(*Operation)
				if !ok || op.Status != "uncertain" || len(state(t, l.Engine).Machines) != 1 {
					t.Fatal(out, l.actions)
				}
				out, err = l.Resume(ctx, op.ID)
				if err != nil {
					t.Fatal(err)
				}
				if fault == "refuse-bad" || fault == "missing" {
					if out.(*Operation).Status != "uncertain" || len(state(t, l.Engine).Machines) != 1 {
						t.Fatal(out)
					}
					return
				}
				if fault == "lost" {
					out, err = turnRun(l.Engine, time.Minute)
					if err != nil {
						t.Fatal(err)
					}
				}
			}
			if fault == "refuse" || fault == "refuse-lost" {
				op, ok := out.(*Operation)
				if !ok || op.Status != "failed" || op.Reason != "not_created" || len(state(t, l.Engine).Machines) != 0 {
					t.Fatal(out, l.actions)
				}
				return
			}
			r, ok := out.(CloudResult)
			if !ok || r.Job.Status != "succeeded" || r.Job.Reason != "task_verified" || r.Cleanup == nil || r.Cleanup.Reason != "archived" {
				t.Fatal(out, l.actions)
			}
			n := len(l.actions)
			if _, err := turnRun(l.Engine, time.Minute); err != nil || len(l.actions) != n {
				t.Fatal(err, l.actions)
			}
			want := []string{"preflight", "create", "bootstrap", "verify", "destroy"}
			if fault == "cut" {
				want = []string{"preflight", "create", "bootstrap", "check_bootstrap", "verify", "destroy", "check_archive"}
			}
			if fault == "lost" {
				want = []string{"preflight", "create", "lookup", "bootstrap", "verify", "destroy"}
			}
			if !slices.Equal(l.actions, want) {
				t.Fatal(l.actions)
			}
		})
	}
}

func TestArdiaOwnerWithdrawn(t *testing.T) {
	if runtime.GOOS != "darwin" {
		t.Skip("macOS controller")
	}
	l := ownerFixture(t)
	l.fault = "lost"
	out, err := turnRun(l.Engine, 0)
	op, ok := out.(*Operation)
	if err != nil || !ok || op.Status != "uncertain" {
		t.Fatal(out, err)
	}
	before := len(l.actions)
	l.Policy.Budget = 1
	if _, err = l.Resume(ctx, op.ID); err != nil {
		t.Fatal(err)
	}
	if len(l.actions) != before || len(state(t, l.Engine).Machines) != 1 {
		t.Fatal(l.actions)
	}
	l.Policy.Budget = 0
	d := l.Policy.Providers["openai"]
	d.Path = filepath.Join(l.home, "provider")
	d.Supports = []string{"t3", "tool:git", firstTask}
	l.Policy.Providers["openai"] = d
	if _, err = l.Resume(ctx, op.ID); err != nil {
		t.Fatal(err)
	}
	if len(l.actions) != before {
		t.Fatal("unexpected fallback", l.actions)
	}
	p, err := l.Preview(Request{ID: "other", Action: "health", Name: op.Name})
	if err != nil || !slices.Contains(p.Obstacles, "ardia_policy_changed") {
		t.Fatal("historical owner operation accepted a different adapter", p, err)
	}
}

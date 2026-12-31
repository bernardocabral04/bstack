package control

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"testing"
	"time"
)

// Simulate only the browser observations. The journal files, on-disk
// operation transitions, approvals and response validation remain real.
func attachLab(t *testing.T, fault string) *ownerLab {
	t.Helper()
	if runtime.GOOS != "darwin" {
		t.Skip("installed owner is macOS only")
	}
	l := ownerFixture(t)
	d := l.Policy.Providers["openai"]
	if fault != "disabled" {
		d.Supports = append(d.Supports, ardiaAttachmentCapability)
		l.Policy.Providers["openai"] = d
	}
	policy, _ := json.Marshal(l.Policy)
	writeOwnerTest(t, filepath.Join(l.home, ".config", "fleet", "policy.json"), policy, 0600)
	root := filepath.Join(l.home, ".local", "state", "fleet", "openai")
	for _, dir := range []string{"owner", "ardia"} {
		if err := os.MkdirAll(filepath.Join(root, dir, "requests"), 0700); err != nil {
			t.Fatal(err)
		}
	}
	write := func(dir string, row map[string]any) {
		b, err := json.Marshal(row)
		if err != nil {
			t.Fatal(err)
		}
		writeOwnerTest(t, filepath.Join(root, dir, "requests", l.createID+".json"), b, 0600)
	}
	var claim []byte
	var intent Call
	var observed map[string]any
	var nonce string
	checks, starts := 0, 0
	l.Invoke = func(_ context.Context, c Call) Reply {
		switch c.Action {
		case "bootstrap":
			if intent.ID != "" {
				t.Fatal("second attachment")
			}
			intent = c
			nonce = l.row["nonce"].(string)
			claim = attachmentClaim(c)
			if fault == "claim" {
				claim = append(claim, '\n')
			}
			writeOwnerTest(t, filepath.Join(root, "ardia", nonce+".attach"), claim, 0600)
			observed = map[string]any{"task": "https://chatgpt.com/local/" + c.ExternalID, "nonce": nonce, "model": "GPT-6 Luna Light",
				"environment": "Fleet RC97 T3 Lab", "finished": true, "ready": true, "control": false, "videos": 0, "desktop": true}
			owner := map[string]any{"requestId": l.createID, "stage": "attached", "policy": attachmentDigest(policy), "config": l.pin,
				"nonce": nonce, "label": "fleet-oai-" + hash([]string{l.createID, nonce})[:24], "tab": "tab-2", "window": "window-1",
				"operator": "Synthetic", "observed": observed}
			if fault == "submitting" {
				owner["stage"] = "submitting"
			}
			if fault == "wrong-tab" {
				observed["task"] = "https://chatgpt.com/local/other"
			}
			owner["proof"] = hash(owner)
			if fault == "owner-seal" {
				owner["proof"] = strings.Repeat("0", 64)
			}
			write("owner", owner)
			l.actions = append(l.actions, c.Action)
			return problem("uncertain", "invalid_receipt")
		case "check_bootstrap", inspectAttachment, startAttached:
			original := c
			original.Action = "bootstrap"
			if hash(intent) != hash(original) {
				t.Fatal("action does not match pending intent")
			}
			reply := Reply{Version: 1, Status: "uncertain", Reason: "attachment_unconfirmed", ExternalID: c.ExternalID, ProbeID: c.ID}
			if c.Action == "check_bootstrap" {
				if starts != 0 && fault == "lost-program" {
					return l.invoke(t, c)
				}
				l.actions = append(l.actions, c.Action)
				if fault == "missing-probe" {
					reply.ProbeID = ""
				}
				if fault == "extra-boot" {
					reply.BootID = strings.Repeat("b", 64)
				}
				return reply
			}
			if c.Action == inspectAttachment {
				checks++
				l.actions = append(l.actions, c.Action)
				var req map[string]any
				if err := json.Unmarshal(claim, &req); err != nil {
					t.Fatal(err)
				}
				binding := map[string]any{"task": observed["task"], "nonce": nonce, "model": observed["model"],
					"environment": observed["environment"], "profile": "Synthetic\nPro", "maxTurns": 1, "maxExtraCents": 0}
				digest := attachmentDigest([]byte(strings.Join([]string{"ardia-attachment-v1", l.createID, c.ID, c.ExternalID, nonce, l.pin, attachmentDigest(claim)}, "\x00")))
				row := map[string]any{"requestId": l.createID, "phase": "armed", "binding": binding, "observed": observed,
					"bootstrap": req, "attachmentProof": digest}
				if fault == "seal" {
					row["attachmentProof"] = strings.Repeat("b", 64)
				}
				if fault == "same-name" {
					req["requestId"] = "other"
				}
				if fault == "new-model" {
					binding["model"] = "different"
				}
				if fault == "sent" {
					row["phase"] = "sending"
				}
				if fault != "no-armed-row" {
					write("ardia", row)
				}
				if fault == "lost-check" && checks == 1 {
					return problem("uncertain", "invalid_receipt")
				}
				reply.Status = "ok"
				reply.Reason = "terminal_armed"
				if fault == "wrong-probe" {
					reply.ProbeID = "another"
				}
				return reply
			}
			starts++
			if starts > 1 {
				t.Fatal("repeated program")
			}
			if fault == "ambiguous" {
				l.actions = append(l.actions, c.Action)
				// No evidence of execution reached the journal. Further
				// attachment hints must not grant a new launch.
				return problem("uncertain", "invalid_receipt")
			}
			c.Action = "check_bootstrap"
			r := l.invoke(t, c)
			l.actions[len(l.actions)-1] = startAttached
			if fault == "lost-program" {
				return problem("uncertain", "invalid_receipt")
			}
			return r
		default:
			return l.invoke(t, c)
		}
	}
	return l
}

func TestArdiaOwnerAttachmentRecovery(t *testing.T) {
	for _, fault := range []string{"normal", "lost-check", "lost-program", "resume"} {
		t.Run(fault, func(t *testing.T) {
			l := attachLab(t, fault)
			if fault == "resume" {
				v, err := turnRun(l.Engine, 0)
				o, ok := v.(*Operation)
				if err != nil || !ok || !ardiaWaiting(o) {
					t.Fatal(v, err)
				}
				got, err := l.Resume(ctx, o.ID)
				if err != nil || got.Status != "completed" {
					t.Fatal(got.Status, err, l.actions)
				}
			}
			v, err := turnRun(l.Engine, time.Minute)
			r, ok := v.(CloudResult)
			if err != nil || !ok || r.Job.Status != "succeeded" || r.Job.Reason != "task_verified" || r.Cleanup == nil || r.Cleanup.Reason != "archived" {
				t.Fatal(fault, err, v, l.actions)
			}
			want := []string{"preflight", "create", "bootstrap", "check_bootstrap", inspectAttachment}
			if fault == "lost-check" {
				want = append(want, "check_bootstrap", inspectAttachment)
			}
			want = append(want, startAttached)
			if fault == "lost-program" {
				want = append(want, "check_bootstrap")
			}
			want = append(want, "verify", "destroy")
			if !slices.Equal(l.actions, want) {
				t.Fatal(l.actions)
			}
			if _, err := turnRun(l.Engine, time.Minute); err != nil || !slices.Equal(l.actions, want) {
				t.Fatal(l.actions, err)
			}
		})
	}
}

func TestArdiaOwnerAttachmentRejectsChangedEvidence(t *testing.T) {
	for _, fault := range []string{"claim", "submitting", "wrong-tab", "owner-seal", "disabled", "missing-probe", "extra-boot",
		"seal", "same-name", "new-model", "sent", "no-armed-row", "wrong-probe", "ambiguous"} {
		t.Run(fault, func(t *testing.T) {
			l := attachLab(t, fault)
			v, err := turnRun(l.Engine, time.Minute)
			o, ok := v.(*Operation)
			if err != nil || !ok || o.Status != "uncertain" || o.Pending == nil || o.Pending.Action != "bootstrap" || ardiaWaiting(o) {
				t.Fatal(fault, err, v, l.actions)
			}
			if _, err := l.Resume(ctx, o.ID); err != nil {
				t.Fatal(err)
			}
			starts, attachments := 0, 0
			for _, a := range l.actions {
				switch a {
				case startAttached:
					starts++
				case "bootstrap":
					attachments++
				case "verify", "destroy":
					t.Fatal(l.actions)
				}
			}
			if attachments != 1 || starts != 0 && fault != "ambiguous" || fault == "ambiguous" && starts != 1 {
				t.Fatal(l.actions)
			}
		})
	}
}

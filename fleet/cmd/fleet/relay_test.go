package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"fleet/internal/transport"
)

func relayLab(t *testing.T) *lab {
	l := newLab(t)
	private(t, filepath.Join(l.home, "relay"))
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	var ep struct {
		Version      int                  `json:"version"`
		Destinations []transport.Endpoint `json:"destinations"`
	}
	file := filepath.Join(l.home, "endpoints.json")
	raw, _ := os.ReadFile(file)
	if json.Unmarshal(raw, &ep) != nil {
		t.Fatal("endpoints")
	}
	ep.Destinations[0].Primary = transport.Adapter{Argv: []string{exe, "test-relay", "--home", l.home}}
	writePrivate(t, file, ep)
	_, sum, _ := transport.Canonical([]byte(`{"task":"write-marker","request":"req-ok"}`))
	now := time.Now()
	writePrivate(t, filepath.Join(l.home, "policy.json"), map[string]any{"version": 1, "grants": []transport.Grant{
		{ID: "g-ok", RequestID: "req-ok", IssuedAt: now.Add(-time.Minute), ExpiresAt: now.Add(time.Minute * 30), Destination: ep.Destinations[0].Identity, PayloadSHA256: sum},
	}})
	return l
}

func TestTransportRelayRestore(t *testing.T) {
	for _, mode := range []string{"", "lose-after", "lose-before"} {
		t.Run(mode, func(t *testing.T) {
			l := relayLab(t)
			l.fault("reserve", mode)
			code := 0
			if mode != "" {
				code = 5
			}
			before := record(t, l.send(code, "g-ok", "req-ok"))
			op := before["operation"].(string)
			if mode == "" {
				if before["remote"] != "submitted" {
					t.Fatal(before)
				}
				r := command(t, 0, "transport", "status", "--request-id", "req-ok", "--refresh")
				if record(t, r)["remote"] != "submitted" {
					t.Fatal(r)
				}
			}
			l.fault("reserve", "")
			if err := os.RemoveAll(filepath.Join(l.home, "relay")); err != nil {
				t.Fatal(err)
			}
			if err := os.RemoveAll(filepath.Join(l.home, "ops")); err != nil {
				t.Fatal(err)
			}
			if mode == "lose-before" {
				private(t, filepath.Join(l.home, "relay"))
				defer func() {
					if reason(l.send(3, "g-ok", "req-ok")) != "restore_pending" {
						t.Fatal("restore did not prevent a new submit")
					}
				}()
				if r := command(t, 5, "transport", "restore", "--request-id", "req-ok"); reason(r) != "restore_unconfirmed" {
					t.Fatal(r)
				}
			} else {
				l.worker("reserve")
				r := command(t, 0, "transport", "restore", "--request-id", "req-ok")
				after := record(t, r)
				if after["operation"] != op || after["authority"] != "reserve" || after["remote"] != "done" {
					t.Fatal(after)
				}
				if reason(l.send(0, "g-ok", "req-ok")) != "already_claimed" {
					t.Fatal("claim lost")
				}
			}
			if l.submits("req-ok") != 1 {
				t.Fatal(l.log())
			}
		})
	}
}

func TestTransportRelayRevoke(t *testing.T) {
	l := relayLab(t)
	l.send(0, "g-ok", "req-ok")
	r := command(t, 0, "transport", "revoke", "--request-id", "req-ok")
	if record(t, r)["cancel"] != "confirmed" {
		t.Fatal(r)
	}
	os.Remove(filepath.Join(l.home, "ops", "req-ok.json"))
	r = command(t, 0, "transport", "restore", "--request-id", "req-ok")
	if record(t, r)["cancel"] != "confirmed" {
		t.Fatal(r)
	}
	if reason(command(t, 3, "transport", "restore", "--request-id", "unknown")) != "restore_requires_pinned_grant" {
		t.Fatal("unapproved restore")
	}
}

func TestTransportRelayRefusesWorkerAndCorruptInput(t *testing.T) {
	l := relayLab(t)
	for _, action := range []string{"take", "finish", "acknowledge", "delete", "submit"} {
		req := transport.Request{Version: 1, Action: action, Role: "primary", Destination: transport.Identity{Name: "ryzen", Generation: 2}, Operation: strings.Repeat("a", 32), RequestID: "req-ok", Digest: strings.Repeat("0", 64), Payload: json.RawMessage("{}")}
		raw, _ := json.Marshal(req)
		if transport.RelayMain([]string{"--home", l.home}, bytes.NewReader(raw), &bytes.Buffer{}) == 0 {
			t.Fatal(action)
		}
	}
	if len(l.log()) != 0 {
		t.Fatal(l.log())
	}
}

func TestTransportRestoreRetryAfterOutage(t *testing.T) {
	l := relayLab(t)
	first := record(t, l.send(0, "g-ok", "req-ok"))
	if err := os.RemoveAll(filepath.Join(l.home, "ops")); err != nil {
		t.Fatal(err)
	}
	l.fault("reserve", "down")
	if reason(command(t, 5, "transport", "restore", "--request-id", "req-ok")) != "restore_unconfirmed" {
		t.Fatal("outage")
	}
	if reason(l.send(3, "g-ok", "req-ok")) != "restore_pending" {
		t.Fatal("duplicate")
	}
	l.fault("reserve", "")
	restored := record(t, command(t, 0, "transport", "restore", "--request-id", "req-ok"))
	if restored["operation"] != first["operation"] || restored["remote"] != "submitted" || l.submits("req-ok") != 1 {
		t.Fatal(restored)
	}
}

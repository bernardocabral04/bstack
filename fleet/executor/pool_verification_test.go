//go:build unix

package executor

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestVerifiedAdmissionFormat(t *testing.T) {
	_, req := receiptExecutor(t, false)
	c := PoolCheckout{Dir: "a/b", Head: strings.Repeat("a", 40), Origin: "example.invalid/team/project"}
	req.Home, req.Checkout = false, &c
	q := req.ReceiptQuery()
	v := PoolVerification{Verify: 1, Query: q, Dir: c.Dir, CheckoutSHA256: c.Digest()}
	want := PoolReceiver{FleetSHA256: strings.Repeat("b", 64), Head: c.Head, CheckoutSHA256: c.Digest()}
	if !v.Valid() || !v.Matches(&c) || v.Matches(nil) || !ValidCheckoutHead(strings.Repeat("0", 64)) {
		t.Fatal(v)
	}
	for _, bad := range []string{"", "git", strings.Repeat("A", 40), strings.Repeat("f", 41), strings.Repeat("z", 64)} {
		if ValidCheckoutHead(bad) || ValidReceiverDigest(bad) {
			t.Fatal("invalid pin", bad)
		}
	}
	for _, dir := range []string{"", ".", "/abs", "a//b", "../b", "a/../b", "a\nb", "a/.",
		`a\b`, ".git", "a/.Git/config", "a/\xff", strings.Repeat("x", 4097)} {
		bad := v
		bad.Dir = dir
		if bad.Valid() {
			t.Fatal("invalid directory", dir)
		}
	}
	for _, changed := range []PoolCheckout{
		{Dir: "b", Origin: c.Origin, Head: c.Head},
		{Dir: c.Dir, Origin: "elsewhere", Head: c.Head},
		{Dir: c.Dir, Origin: c.Origin, Head: strings.Repeat("d", 40)},
	} {
		if v.Matches(&changed) {
			t.Fatal("accepted different project")
		}
	}
	probe, _ := json.Marshal(v)
	for _, secret := range []string{c.Origin, c.Head, want.FleetSHA256, req.Args[0], "args", "checkout\""} {
		if bytes.Contains(probe, []byte(secret)) {
			t.Fatal("unexpected data in probe", string(probe))
		}
	}
	r := PoolReceipt{Version: 1, PoolReceiptQuery: q, State: "missing"}
	good, _ := json.Marshal(PoolVerifiedReply{Receipt: r, Receiver: want})
	if receipt, err := decodeVerifiedReply(good, q, want); err != nil || receipt != r {
		t.Fatal(receipt, err)
	}
	raw, _ := json.Marshal(r)
	for _, bad := range [][]byte{
		raw, good[:len(good)-2], append(bytes.Clone(good), '\n'),
		append([]byte(`{"receiver":null,`), good[1:]...),
		bytes.Replace(good, []byte("receipt"), []byte("Receipt"), 1),
		bytes.Replace(good, []byte(q.IntentSHA256), bytes.Repeat([]byte("d"), 64), 1),
	} {
		if _, err := decodeVerifiedReply(bad, q, want); err == nil {
			t.Fatal("accepted invalid framing")
		}
	}
	for _, pin := range []string{c.Head, want.CheckoutSHA256, want.FleetSHA256} {
		if _, err := decodeVerifiedReply(bytes.Replace(good, []byte(pin), []byte("wrong"), 1), q, want); !errors.Is(err, ErrPoolReceiverMismatch) {
			t.Fatal(err)
		}
	}
}

func TestVerifiedAdmissionRechecksAfterDelivery(t *testing.T) {
	for _, heavy := range []bool{false, true} {
		e, req := receiptExecutor(t, heavy)
		home := e.home
		env := gitEnv(home)
		repo := filepath.Join(home, "fixture")
		sh(t, env, home, "init", "-q", "-b", "main", repo)
		write(t, filepath.Join(repo, "input"), "23\n")
		sh(t, env, repo, "add", "input")
		sh(t, env, repo, "commit", "-qm", "fixture")
		sh(t, env, repo, "remote", "add", "origin", origin)
		c, err := e.VerifiedPoolCheckout(context.Background(), "fixture")
		if err != nil {
			t.Fatal(err)
		}
		req.Home, req.Checkout, req.Args = false, &c, []string{"/bin/sh", "-c", "echo go >effect"}
		q := req.ReceiptQuery()
		req.verifyCheckout = true
		if q != req.ReceiptQuery() {
			t.Fatal("wire digest changed")
		}
		// Metadata still names exactly the same commit, but this repository
		// now requires an external driver. A verified admission must refuse it.
		sh(t, env, repo, "config", "filter.fixture.clean", "false")
		if !heavy {
			if code := e.RunVerifiedInPool(req, nil, io.Discard, io.Discard); code != 3 {
				t.Fatal(code)
			}
		} else {
			if _, err := e.reservePoolReceipt(q); err != nil {
				t.Fatal(err)
			}
			key, err := e.queueKey(7462)
			if err != nil {
				t.Fatal(err)
			}
			launch := poolLaunch{Key: key, Ticket: strings.Repeat("a", 64), Request: req, VerifyCheckout: true}
			path, err := e.poolTicketPath(q, launch.Ticket)
			if err != nil || os.Mkdir(path, 0700) != nil {
				t.Fatal(err)
			}
			measure, _ := idle()
			measure.scope, measure.Scopes = "heavy-sh-7462.scope", 1
			e.resources = func() (Resources, error) { return measure, nil }
			data, _ := json.Marshal(launch)
			if code := e.receivePoolLaunch(data, nil, io.Discard, io.Discard); code != 3 || exists(path) {
				t.Fatal("queued work ignored verified checkout", code)
			}
		}
		r, err := e.ReadPoolReceipt(q)
		if err != nil || r.State != "refused" || exists(filepath.Join(repo, "effect")) {
			t.Fatal("incorrect receipt after checkout changed", r, err)
		}
	}
}

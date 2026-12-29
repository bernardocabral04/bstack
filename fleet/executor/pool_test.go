//go:build unix

package executor

import (
	"bytes"
	"io"
	"path/filepath"
	"strings"
	"testing"
)

func TestPoolCheckoutRefusesDrift(t *testing.T) {
	p := newPair(t)
	e := p.dst
	e.home = filepath.Dir(p.dstRepo)
	checkout, err := e.PoolCheckout(p.dstRepo)
	if err != nil {
		t.Fatal(err)
	}
	req := PoolRequest{Source: "alfa", Target: "beta", Checkout: &checkout, Args: []string{"/bin/echo", "ran"}}
	var out bytes.Buffer
	refuse := func() {
		t.Helper()
		if got := e.RunInPool(req, nil, &out, io.Discard); got == 0 || out.Len() != 0 {
			t.Fatal("ran with changed checkout", got)
		}
	}
	orig := checkout.Head
	checkout.Head = strings.Repeat("f", 40)
	refuse()
	checkout.Head = orig
	checkout.Dir = "../destino"
	refuse()
	checkout.Dir = "destino"
	write(t, filepath.Join(p.dstRepo, "new.txt"), "untracked")
	refuse()
}
func TestPoolAdmissionSharesNativeSlot(t *testing.T) {
	e := local(t, false, idle)
	req := PoolRequest{Source: "alfa", Target: "alfa", Args: []string{"/bin/echo", "run"}}
	lock, err := e.slot(0, true)
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	if code := e.RunInPool(req, nil, &out, io.Discard); code == 0 || out.Len() != 0 {
		t.Fatal("occupied slot")
	}
	lock.Close()
	if code := e.RunInPool(req, nil, &out, io.Discard); code != 0 || out.String() != "run\n" {
		t.Fatal(code, out.String())
	}
}

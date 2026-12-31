//go:build unix

package executor

import (
	"io"
	"os"
	"path/filepath"
	"testing"
)

func TestPoolRecordCheckUsingReader(t *testing.T) {
	e, req := receiptExecutor(t, false)
	e.transport = func(string, Machine, string, []byte) ([]byte, error) { t.Fatal("unexpected contact"); return nil, nil }
	allow := func(q PoolReceiptQuery) bool { return q == req.ReceiptQuery() }
	check := func(want PoolRecordCounts) {
		t.Helper()
		counts, err := e.CheckPoolRecords(allow, allow)
		if err != nil || counts != want {
			t.Fatal(counts, err)
		}
	}
	check(PoolRecordCounts{})
	if _, err := os.Lstat(filepath.Join(e.home, ".local")); !os.IsNotExist(err) {
		t.Fatal("check wrote state")
	}
	claim, err := e.reservePoolReceipt(req.ReceiptQuery())
	if err != nil {
		t.Fatal(err)
	}
	check(PoolRecordCounts{Receivers: 1, Uncertain: 1})
	if err = e.finishPoolReceipt(claim, "completed", 255); err != nil {
		t.Fatal(err)
	}
	check(PoolRecordCounts{Receivers: 1, Completed: 1})
	if _, err = e.CheckPoolRecords(allow, func(PoolReceiptQuery) bool { return false }); err == nil {
		t.Fatal("membership ignored")
	}
	receipt, err := e.ReadPoolReceipt(req.ReceiptQuery())
	if err != nil || receipt.State != "completed" || *receipt.ExitCode != 255 {
		t.Fatal(receipt, err)
	}
	dir, err := e.receiptDir("unfinished-before-claim", true)
	if err != nil {
		t.Fatal(err)
	}
	check(PoolRecordCounts{Receivers: 2, Completed: 1, EmptyReceivers: 1})
	if err = os.WriteFile(filepath.Join(dir, "claim.json"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	if got, err := e.CheckPoolRecords(allow, allow); err == nil || got != (PoolRecordCounts{}) {
		t.Fatal("partial result", got, err)
	}
}

func TestPoolRecordCheckRejectsUnknownOrUnreadable(t *testing.T) {
	for _, kind := range []string{"redirect", "extra", "misnamed", "claim", "done", "permit", "file", "local-no-origin", "parent", "outside-home"} {
		t.Run(kind, func(t *testing.T) {
			e, req := receiptExecutor(t, false)
			if kind == "local-no-origin" {
				req.Source = req.Target
			}
			if status := e.RunInPool(req, nil, io.Discard, io.Discard); status != 7 {
				t.Fatal(status)
			}
			dir, err := e.receiptDir(req.RequestID, false)
			if err != nil {
				t.Fatal(err)
			}
			claim, done := filepath.Join(dir, "claim.json"), filepath.Join(dir, "done.json")
			switch kind {
			case "redirect":
				err = os.Symlink(dir, filepath.Join(filepath.Dir(dir), poolRecordKey("other")))
			case "extra":
				err = os.WriteFile(filepath.Join(dir, "extra.json"), nil, 0600)
			case "misnamed":
				err = os.Rename(dir, filepath.Join(filepath.Dir(dir), poolRecordKey("other")))
			case "claim":
				err = os.Remove(claim)
			case "done":
				err = os.WriteFile(done, []byte("{\"version\":1}"), 0600)
			case "permit":
				err = os.Mkdir(filepath.Join(dir, "permit-"+poolRecordKey("permit")), 0700)
			case "file":
				err = os.Link(claim, filepath.Join(e.home, "copy"))
			case "parent":
				err = os.Chmod(filepath.Dir(dir), 0755)
			case "outside-home":
				link := filepath.Join(t.TempDir(), "link")
				err = os.Symlink(e.home, link)
				e.home = link
			}
			if err != nil {
				t.Fatal(err)
			}
			allow := func(PoolReceiptQuery) bool { return true }
			if _, err := e.CheckPoolRecords(allow, allow); err == nil {
				t.Fatal("unreadable reservation accepted")
			}
		})
	}
}

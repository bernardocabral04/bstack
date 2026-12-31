package executor

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
)

// PoolRecordCounts is the complete public result of a local integrity check.
// It deliberately contains no request IDs, path names, routes or timestamps.
type PoolRecordCounts struct {
	Sends          int `json:"sends"`
	Receivers      int `json:"receivers"`
	EmptySends     int `json:"emptySends"`
	EmptyReceivers int `json:"emptyReceivers"`
	Uncertain      int `json:"uncertain"`
	Completed      int `json:"completed"`
	Refused        int `json:"refused"`
}

// CheckPoolRecords walks only this user's durable records. The installer holds
// the publication lock when applying a change. Probing a remote target here
// would depend on its network availability and could leak a local intent.
func (e *Executor) CheckPoolRecords(validSend, allowed func(PoolReceiptQuery) bool) (PoolRecordCounts, error) {
	var counts PoolRecordCounts
	fail := func() (PoolRecordCounts, error) { return PoolRecordCounts{}, errPoolReceipt }
	if validSend == nil || allowed == nil || !filepath.IsAbs(e.home) {
		return fail()
	}
	if real, err := filepath.EvalSymlinks(e.home); err != nil || real != e.home {
		return fail()
	}
	root := e.home
	for _, name := range []string{"", ".local", "state", "fleet"} {
		root = filepath.Join(root, name)
		info, err := os.Lstat(root)
		if os.IsNotExist(err) && name != "" {
			return counts, nil
		}
		if err != nil || !info.IsDir() || !poolOwned(info) || info.Mode().Perm()&0022 != 0 {
			return fail()
		}
	}
	local := make(map[string]PoolReceiptQuery)
	for _, group := range []string{"pool-sends", "pool-receipts"} {
		folder := filepath.Join(root, group)
		entries, err := poolRecordDirectory(folder)
		if os.IsNotExist(err) {
			continue
		}
		if err != nil {
			return fail()
		}
		for _, entry := range entries {
			path := filepath.Join(folder, entry.Name())
			if group == "pool-sends" {
				digest, ok := strings.CutSuffix(entry.Name(), ".json")
				if !ok || !poolIntent.MatchString(digest) {
					return fail()
				}
				data, err := poolRecordHeader(path)
				if err != nil {
					return fail()
				}
				counts.Sends++
				if len(data) == 0 {
					counts.EmptySends++
					continue
				}
				// Identify the record, then let the ordinary sender reader
				// validate the full schema, original route and membership.
				var record struct{ Query PoolReceiptQuery }
				if json.Unmarshal(data, &record) != nil || !record.Query.Valid() ||
					digest != poolRecordKey(record.Query.RequestID) || record.Query.Source != e.inv.Local ||
					!allowed(record.Query) || !validSend(record.Query) {
					return fail()
				}
				if record.Query.Target == e.inv.Local {
					local[digest] = record.Query
				}
				continue
			}
			if !poolIntent.MatchString(entry.Name()) {
				return fail()
			}
			contents, err := poolRecordDirectory(path)
			if err != nil {
				return fail()
			}
			counts.Receivers++
			if len(contents) == 0 {
				// Publication stopped before claim.json. Keep the reservation.
				counts.EmptyReceivers++
				continue
			}
			// ReadDir sorts by filename. Do not ignore a pending launch permit.
			if len(contents) > 2 || contents[0].Name() != "claim.json" || len(contents) == 2 && contents[1].Name() != "done.json" {
				return fail()
			}
			raw, err := poolRecordHeader(filepath.Join(path, "claim.json"))
			var q PoolReceiptQuery
			if err != nil || json.Unmarshal(raw, &q) != nil || !q.Valid() ||
				entry.Name() != poolRecordKey(q.RequestID) || !allowed(q) {
				return fail()
			}
			if sender, ok := local[entry.Name()]; (ok || q.Source == e.inv.Local) && sender != q {
				return fail()
			}
			r, err := e.ReadPoolReceipt(q)
			if err != nil || (len(contents) == 1) != (r.State == "uncertain") {
				return fail()
			}
			switch r.State {
			case "completed":
				counts.Completed++
			case "refused":
				counts.Refused++
			case "uncertain":
				counts.Uncertain++
			default:
				return fail()
			}
		}
	}
	return counts, nil
}

func poolRecordKey(id string) string {
	return fmt.Sprintf("%x", sha256.Sum256([]byte(id)))
}

func poolRecordDirectory(path string) ([]os.DirEntry, error) {
	st, err := os.Lstat(path)
	if err != nil {
		return nil, err
	}
	if !st.IsDir() || !poolOwned(st) || st.Mode().Perm() != 0700 {
		return nil, errPoolReceipt
	}
	f, err := os.OpenFile(path, os.O_RDONLY|poolReadFlags, 0)
	if err != nil {
		return nil, errPoolReceipt
	}
	defer f.Close()
	if current, err := f.Stat(); err != nil || !os.SameFile(st, current) || !poolOwned(current) || st.Mode() != current.Mode() {
		return nil, errPoolReceipt
	}
	entries, err := f.ReadDir(-1)
	if err != nil {
		return nil, errPoolReceipt
	}
	slices.SortFunc(entries, func(a, b os.DirEntry) int { return strings.Compare(a.Name(), b.Name()) })
	return entries, nil
}

func poolRecordHeader(path string) ([]byte, error) {
	st, err := os.Lstat(path)
	if err != nil || !st.Mode().IsRegular() || !poolOwned(st) || st.Mode().Perm() != 0600 || st.Size() > poolReceiptLimit {
		return nil, errPoolReceipt
	}
	f, err := os.OpenFile(path, os.O_RDONLY|poolReadFlags, 0)
	if err != nil {
		return nil, errPoolReceipt
	}
	defer f.Close()
	if current, err := f.Stat(); err != nil || !os.SameFile(st, current) || !poolOwned(current) || st.Mode() != current.Mode() {
		return nil, errPoolReceipt
	}
	raw, err := io.ReadAll(io.LimitReader(f, poolReceiptLimit+1))
	if err != nil || int64(len(raw)) != st.Size() {
		return nil, errPoolReceipt
	}
	return raw, nil
}

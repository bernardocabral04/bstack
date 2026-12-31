package monitoring

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"

	"fleet/internal/jsoncheck"
)

const (
	stateActive     = "active"
	stateUnverified = "unverified" // was active; this run could not check it
	stateResolved   = "resolved"

	maxState     = 4 << 20
	keepResolved = 7 * 24 * time.Hour
)

var (
	errState = errors.New("monitor_state_invalid")
	errBusy  = errors.New("busy")
)

type sourceMemory struct {
	LastOK   time.Time `json:"lastOkAt"`
	Failures int       `json:"consecutiveFailures"`
	// Highest count seen. The CLI's own journals only grow.
	Records int `json:"records"`
}

type state struct {
	Version int                     `json:"version"`
	Sources map[string]sourceMemory `json:"sources"`
	Alerts  map[string]Alert        `json:"alerts"`
}

func newState() state {
	return state{Version: 1, Sources: map[string]sourceMemory{}, Alerts: map[string]Alert{}}
}

func (s state) open(source string) bool {
	for _, a := range s.Alerts {
		if a.Source == source && a.State != stateResolved && a.Code != "source_unavailable" {
			return true
		}
	}
	return false
}

func private(info os.FileInfo) bool {
	st, ok := info.Sys().(*syscall.Stat_t)
	return ok && st.Uid == uint32(os.Getuid()) && info.Mode().Perm()&0o077 == 0
}

// lockState keeps one run at a time per state file, so that two agents cannot
// both report the same change as new.
func lockState(path string, wait time.Duration) (func(), error) {
	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, errState
	}
	if info, err := os.Lstat(dir); err != nil || !info.IsDir() || !private(info) {
		return nil, errState
	}
	f, err := os.OpenFile(path+".lock", os.O_CREATE|os.O_RDWR|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return nil, errState
	}
	for deadline := time.Now().Add(wait); ; time.Sleep(50 * time.Millisecond) {
		err = syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
		if err == nil {
			return func() { f.Close() }, nil
		}
		if !errors.Is(err, syscall.EWOULDBLOCK) && !errors.Is(err, syscall.EINTR) {
			f.Close()
			return nil, errState
		}
		if time.Now().After(deadline) {
			f.Close()
			return nil, errBusy
		}
	}
}

func loadState(path string) (state, error) {
	st := newState()
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW, 0)
	if errors.Is(err, os.ErrNotExist) {
		return st, nil
	}
	if err != nil {
		return st, errState
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() || !private(info) || info.Size() > maxState {
		return st, errState
	}
	b, err := io.ReadAll(io.LimitReader(f, maxState+1))
	if err != nil {
		return st, errState
	}
	return decodeState(b)
}

func decodeState(b []byte) (state, error) {
	st := newState()
	if len(b) > maxState || !json.Valid(b) || !jsoncheck.Unique(b) {
		return st, errState
	}
	var kept state // an emptied file must not read as "no alerts"
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.DisallowUnknownFields()
	if dec.Decode(&kept) != nil || kept.Version != 1 || kept.Sources == nil || kept.Alerts == nil {
		return st, errState
	}
	for id, a := range kept.Alerts {
		if id != a.ID || id != alertID(a.Code, a.Subject) || a.Severity.rank() < 0 {
			return st, errState
		}
	}
	return kept, nil
}

func saveState(path string, st state) error {
	b, err := json.Marshal(st)
	if err != nil || len(b) > maxState {
		return errState
	}
	f, err := os.CreateTemp(filepath.Dir(path), ".monitor-*")
	if err != nil {
		return errState
	}
	defer os.Remove(f.Name())
	if _, err = f.Write(append(b, '\n')); err == nil {
		err = f.Sync()
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err == nil {
		err = os.Rename(f.Name(), path)
	}
	if err != nil {
		return errState
	}
	return nil
}

func alertID(code string, s Subject) string {
	sum := sha256.Sum256([]byte(strings.Join([]string{"fleet.monitor/v1", code, s.Kind, s.ID}, "\x00")))
	return fmt.Sprintf("%x", sum[:8])
}

// remember updates the health of each source before the alerts are evaluated.
func (st state) remember(r *readings) {
	for _, name := range r.order {
		s, m := r.sources[name], st.Sources[name]
		switch s.Status {
		case sourceSkipped:
			s.LastOK = m.LastOK
			continue
		case sourceFailed:
			m.Failures++
		case sourceOK:
			m.LastOK, m.Failures, m.Records = s.Observed, 0, max(m.Records, s.records)
		default:
			m.Failures = 0
		}
		s.LastOK, s.Failures = m.LastOK, m.Failures
		st.Sources[name] = m
	}
}

// merge compares this run with the last one. An alert closes only when its own
// source was read and no longer shows the condition. Silence, a skipped source
// or a vanished record leave it open as unverified.
func (st state) merge(now time.Time, found []Alert, r *readings) (open, closed []Alert) {
	seen := map[string]bool{}
	for _, a := range found {
		old, known := st.Alerts[a.ID]
		seen[a.ID] = true
		a.State, a.FirstSeen, a.LastSeen, a.Changed, a.Occurrences = stateActive, now, now, now, 1
		switch {
		case !known:
			a.Change = "opened"
		case old.State == stateResolved:
			a.Change, a.Occurrences = "reopened", old.Occurrences+1
		default:
			a.FirstSeen, a.Changed, a.Occurrences, a.Change = old.FirstSeen, old.Changed, old.Occurrences, "unchanged"
			if d := a.Severity.rank() - old.Severity.rank(); d != 0 {
				a.Changed, a.Change = now, "escalated"
				if d < 0 {
					a.Change = "deescalated"
				}
			}
		}
		a.Notify = a.Severity != Info && slices.Contains([]string{"opened", "reopened", "escalated"}, a.Change)
		a.Announced = a.Notify || known && old.State != stateResolved && old.Announced
		open = append(open, a)
	}
	for id, a := range st.Alerts {
		if seen[id] {
			continue
		}
		if a.State == stateResolved {
			if now.Sub(a.Changed) > keepResolved {
				delete(st.Alerts, id)
			}
			continue
		}
		a.Notify, a.Change = false, "unchanged"
		if why := r.unverified(a); why != "" {
			a.State, a.Unverified = stateUnverified, why
			open = append(open, a)
			continue
		}
		a.State, a.Unverified, a.Change, a.Changed = stateResolved, "", "resolved", now
		a.Resolution = r.resolution(a)
		a.Notify = a.Announced // whoever heard of it must hear that it ended
		closed = append(closed, a)
	}
	order := func(a, b Alert) int {
		if n := b.Severity.rank() - a.Severity.rank(); n != 0 {
			return n
		}
		if n := strings.Compare(a.Code, b.Code); n != 0 {
			return n
		}
		return strings.Compare(a.Subject.ID, b.Subject.ID)
	}
	slices.SortFunc(open, order)
	slices.SortFunc(closed, order)
	for _, a := range append(slices.Clone(open), closed...) {
		a.Notify = false // a decision of this run, not of the next
		st.Alerts[a.ID] = a
	}
	return open, closed
}

// unverified explains why the absence of a condition proves nothing now.
func (r *readings) unverified(a Alert) string {
	s := r.sources[a.Source]
	switch {
	case a.Source == "collector", a.Code == "source_unavailable" && s != nil && s.Status == sourceSkipped:
		return ""
	case s == nil || s.Status == sourceSkipped:
		return "source_not_requested"
	case s.Status == sourceFailed:
		return "source_unavailable"
	case s.Status == sourceNotConfigured || s.Status == sourceUnsupported:
		return ""
	case a.Evidence.Operation != "" && r.missing[a.Evidence.Operation]:
		return "record_missing"
	case a.Subject.Kind == "job" && r.status != nil:
		if _, ok := r.status.Jobs[a.Subject.ID]; !ok {
			return "record_missing"
		}
	case a.Subject.Kind == "transport":
		if !slices.ContainsFunc(r.transport, func(t transportItem) bool { return t.Record.ID == a.Subject.ID }) {
			return "record_missing"
		}
	}
	return ""
}

func (r *readings) resolution(a Alert) string {
	if s := r.sources[a.Source]; s != nil && s.Status != sourceOK {
		return "source_" + s.Status
	}
	if op, ok := r.operations[a.Evidence.Operation]; ok {
		return "operation_" + code(op.Status)
	}
	return "condition_cleared"
}

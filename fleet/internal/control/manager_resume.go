package control

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"syscall"
	"time"
)

// ManagerResumeEnv opts a supervised manager into recovery after its own
// loss. Its value is the absolute path of a private report, kept for the
// supervisor. Unset leaves `daemon start` and `daemon watch` exactly as
// before: start refuses an inventory that still names a dead owner, and
// watch never claims one without an owner.
const ManagerResumeEnv = "FLEET_DAEMON_RESUME"

// resumption never steals a grant. Every takeover goes through the same
// observation and compare-and-swap as a standby.
type resumption struct {
	path string
	last managerReport
}

// managerReport holds no inventory data. Epoch is only set by this process.
type managerReport struct {
	Version int       `json:"version"`
	PID     int       `json:"pid"`
	Manager string    `json:"manager"`
	State   string    `json:"state"` // waiting, holding or stopped
	Epoch   uint64    `json:"epoch,omitempty"`
	Reason  string    `json:"reason,omitempty"`
	At      time.Time `json:"at"`
}

func daemonResume(m *Manager) (*resumption, error) {
	path, ok := os.LookupEnv(ManagerResumeEnv)
	if !ok {
		return nil, nil
	}
	bad := fmt.Errorf("%w: %s", ErrPolicy, "resume_report_insecure")
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return nil, bad
	}
	dir := filepath.Dir(path)
	st, err := os.Lstat(dir)
	if err != nil || !st.IsDir() || st.Mode().Perm()&0o077 != 0 || st.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) {
		return nil, bad
	}
	if real, err := filepath.EvalSymlinks(dir); err != nil || real != dir {
		return nil, bad
	}
	if st, err := os.Lstat(path); err == nil && !st.Mode().IsRegular() || err != nil && !os.IsNotExist(err) {
		return nil, bad
	}
	r := &resumption{path: path, last: managerReport{Version: 1, PID: os.Getpid(), Manager: m.ID}}
	if r.save("waiting", 0, "") != nil {
		return nil, bad
	}
	return r, nil
}

// save is best effort once the manager runs. The inventory decides who holds
// the grant. A reader must confirm the epoch there.
func (r *resumption) save(state string, epoch uint64, reason string) error {
	if r == nil {
		return nil
	}
	r.last.State, r.last.Epoch, r.last.Reason, r.last.At = state, epoch, reason, time.Now().UTC()
	b, err := json.Marshal(r.last)
	if err != nil {
		return err
	}
	f, err := os.CreateTemp(filepath.Dir(r.path), ".manager-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	_, err = f.Write(append(b, '\n'))
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		return err
	}
	return os.Rename(f.Name(), r.path)
}

func (r *resumption) stopped(err error) {
	reason := ""
	if err != nil {
		reason = err.Error()
	}
	_ = r.save("stopped", r.epoch(), reason)
}

func (r *resumption) epoch() uint64 {
	if r == nil {
		return 0
	}
	return r.last.Epoch
}

// claimable reports whether an inventory without an owner may be claimed.
// A clean stop releases it, including the one before a reboot. A plain
// watcher waits for its primary, except once its replica is promoted: the
// old source is fenced for good, so nobody else can ever return.
func (r *resumption) claimable(e *Engine, s *State, watch bool) bool {
	if r == nil {
		return false
	}
	return !watch || s.Mirror != nil && s.Mirror.Promoted && !e.source()
}

// refuseReplica keeps `daemon start` from promoting a passive replica, which
// only `daemon watch` may do.
func (e *Engine) refuseReplica(ctx context.Context) error {
	s, err := e.readManager(ctx)
	if err != nil {
		return err
	}
	if s.Mirror != nil && !s.Mirror.Promoted && !e.source() {
		return ErrBusy
	}
	return nil
}

// acquireRemote waits while the authority reports another owner. The
// authority alone elects a successor. This client never forces one.
func (e *Engine) acquireRemote(ctx context.Context, writer string) (grant, error) {
	ttl := time.Duration(e.Policy.Manager.FailoverSeconds) * time.Second
	for {
		res, err := e.exchangeManager(ctx, "acquire", grant{Writer: writer})
		if !errors.Is(err, ErrBusy) {
			return grant{writer, res.Epoch}, err
		}
		select {
		case <-ctx.Done():
			return grant{}, ctx.Err()
		case <-time.After(ttl / 3):
		}
	}
}

// waitForGrant is the only entry point of a resuming manager.
func (e *Engine) waitForGrant(ctx context.Context, writer string, watch bool, r *resumption) (grant, error) {
	switch {
	case watch:
	case r == nil:
		res, err := e.exchangeManager(ctx, "acquire", grant{Writer: writer})
		return grant{writer, res.Epoch}, err
	case e.remoteManager():
		return e.acquireRemote(ctx, writer)
	default:
		if err := e.refuseReplica(ctx); err != nil {
			return grant{}, err
		}
	}
	return e.observeElection(ctx, writer, watch, r)
}
